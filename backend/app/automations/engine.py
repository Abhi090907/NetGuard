"""The automation engine: policy CRUD, trigger evaluation, approval workflow
and the execution lifecycle.

Everything in this module operates on a session whose transaction is owned by
the caller (the API route or the trigger hook). The module never commits; it
flushes so that within one operation the new rows are visible to the rest of
the pipeline.

The safety guarantees live here:

* **Disabled by default.** Every mutating entry point refuses with
  `AutomationEngineDisabledError` while `AUTOMATION_ENGINE_ENABLED` is false.
  Trigger evaluation is a no-op that returns no runs.
* **No automatic execution.** `evaluate_triggers()` only ever creates runs in
  `PENDING_APPROVAL`. Moving to `EXECUTING` requires an explicit
  `execute_run()` call against an `APPROVED` run — two separate API requests,
  two separate audit records.
* **Lifecycle enforcement.** `RUN_TRANSITIONS` is the only map of allowed
  moves; every operation re-checks it on the freshly loaded row, so a
  duplicate approval, an execution of an expired request, or a cancel of an
  already-finished run is a 409, not a state corruption.
* **Duplicate suppression.** A run is not created while an active run already
  exists for the same (policy, trigger reference) pair; the unique
  `idempotency_key` makes a double write impossible even at the database
  level.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.automations.actions import ACTIONS, ActionContext, get_action
from app.automations.audit import record
from app.automations.errors import (
    ApprovalExpiredError,
    AutomationActionError,
    AutomationEngineDisabledError,
    AutomationValidationError,
    RunNotFoundError,
    RunTransitionError,
)
from app.automations.notifications import notify
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.timeutil import as_aware_utc, as_naive_utc, utcnow
from app.models import (
    INCIDENT_SEVERITY_RANK,
    MONITORING_EVENT_TYPES,
    RISK_NOTIFICATION_SEVERITY,
    RUN_ACTIVE_STATUSES,
    AuditOutcome,
    AutomationPolicy,
    AutomationRun,
    Device,
    Event,
    Incident,
    IncidentGroup,
    IncidentSeverity,
    NotificationCategory,
    RiskLevel,
    RunStatus,
    Severity,
    TriggerKind,
)

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _reject_unknown_keys(config: dict[str, Any], allowed: set[str], context: str) -> None:
    unknown = set(config) - allowed
    if unknown:
        raise AutomationValidationError(
            f"{context} does not accept key(s): {', '.join(sorted(unknown))}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )


def validate_trigger_config(
    trigger_kind: TriggerKind, trigger_config: dict[str, Any] | None
) -> None:
    """Validate (and normalise nothing) a policy's trigger parameters."""
    config = trigger_config or {}
    if not isinstance(config, dict):
        raise AutomationValidationError("trigger_config must be an object")

    if trigger_kind is TriggerKind.INCIDENT_OPENED:
        _reject_unknown_keys(config, {"group_classes", "min_severity"}, "incident_opened trigger")
        group_classes = config.get("group_classes")
        if group_classes is not None:
            if not isinstance(group_classes, list) or not group_classes:
                raise AutomationValidationError("group_classes must be a non-empty list")
            valid = {group.value for group in IncidentGroup}
            for value in group_classes:
                if value not in valid:
                    raise AutomationValidationError(
                        f"{value!r} is not an incident group class; valid: {sorted(valid)}"
                    )
        min_severity = config.get("min_severity")
        if min_severity is not None:
            valid = {severity.value for severity in IncidentSeverity}
            if min_severity not in valid:
                raise AutomationValidationError(
                    f"{min_severity!r} is not an incident severity; valid: {sorted(valid)}"
                )
    elif trigger_kind is TriggerKind.MONITORING_EVENT:
        _reject_unknown_keys(config, {"event_types"}, "monitoring_event trigger")
        event_types = config.get("event_types")
        if not isinstance(event_types, list) or not event_types:
            raise AutomationValidationError("event_types must be a non-empty list")
        valid = {event_type.value for event_type in MONITORING_EVENT_TYPES}
        for value in event_types:
            if value not in valid:
                raise AutomationValidationError(
                    f"{value!r} is not a monitoring event type; "
                    f"the trigger only matches monitoring events"
                )
    else:  # pragma: no cover - the enum is closed
        raise AutomationValidationError(f"unknown trigger kind: {trigger_kind!r}")


def validate_policy_fields(
    *,
    name: str,
    trigger_kind: TriggerKind,
    trigger_config: dict[str, Any] | None,
    action_type: str,
    action_config: dict[str, Any] | None,
    risk_level: RiskLevel,
) -> None:
    """Shared create/update validation. Raises -> 422 at the API layer."""
    clean_name = (name or "").strip()
    if not 2 <= len(clean_name) <= 128:
        raise AutomationValidationError("policy name must be 2-128 characters")

    registration = get_action(action_type)  # raises UnknownActionError -> 422
    if risk_level not in registration.allowed_risks:
        allowed = ", ".join(risk.value for risk in registration.allowed_risks)
        raise AutomationValidationError(
            f"action '{action_type}' allows risk levels [{allowed}], not '{risk_level.value}'"
        )
    registration.validate_config(action_config)
    validate_trigger_config(trigger_kind, trigger_config)


# ---------------------------------------------------------------------------
# Policy CRUD
# ---------------------------------------------------------------------------


def create_policy(
    session: Session,
    settings: Settings,
    *,
    name: str,
    description: str = "",
    trigger_kind: TriggerKind,
    trigger_config: dict[str, Any] | None = None,
    action_type: str,
    action_config: dict[str, Any] | None = None,
    risk_level: RiskLevel = RiskLevel.LOW,
    enabled: bool = False,
    actor: str = "operator",
    correlation_id: str | None = None,
) -> AutomationPolicy:
    if not settings.automation_engine_enabled:
        raise AutomationEngineDisabledError(settings.automation_blocker or "engine disabled")

    clean_name = name.strip()
    existing = session.scalar(
        select(AutomationPolicy).where(func.lower(AutomationPolicy.name) == clean_name.lower())
    )
    if existing is not None:
        raise AutomationValidationError(f"policy named '{clean_name}' already exists")

    registration = get_action(action_type)
    validate_policy_fields(
        name=clean_name,
        trigger_kind=trigger_kind,
        trigger_config=trigger_config,
        action_type=action_type,
        action_config=action_config,
        risk_level=risk_level,
    )
    validated_config = registration.validate_config(action_config)

    policy = AutomationPolicy(
        name=clean_name,
        description=description or "",
        enabled=enabled,
        trigger_kind=trigger_kind,
        trigger_config=dict(trigger_config or {}),
        action_type=action_type,
        action_config=validated_config.model_dump(),
        risk_level=risk_level,
        requires_approval=True,
    )
    session.add(policy)
    session.flush()

    record(
        session,
        event_type="policy.created",
        action="create",
        entity_type="automation_policy",
        entity_id=policy.id,
        actor=actor,
        outcome=AuditOutcome.OK,
        details={
            "name": policy.name,
            "action_type": action_type,
            "trigger_kind": trigger_kind.value,
            "risk_level": risk_level.value,
            "enabled": policy.enabled,
        },
        correlation_id=correlation_id,
    )
    return policy


def update_policy(
    session: Session,
    settings: Settings,
    policy: AutomationPolicy,
    *,
    name: str,
    description: str = "",
    trigger_kind: TriggerKind,
    trigger_config: dict[str, Any] | None = None,
    action_type: str,
    action_config: dict[str, Any] | None = None,
    risk_level: RiskLevel = RiskLevel.LOW,
    actor: str = "operator",
    correlation_id: str | None = None,
) -> AutomationPolicy:
    if not settings.automation_engine_enabled:
        raise AutomationEngineDisabledError(settings.automation_blocker or "engine disabled")

    clean_name = name.strip()
    existing = session.scalar(
        select(AutomationPolicy)
        .where(func.lower(AutomationPolicy.name) == clean_name.lower())
        .where(AutomationPolicy.id != policy.id)
    )
    if existing is not None:
        raise AutomationValidationError(f"policy named '{clean_name}' already exists")

    validate_policy_fields(
        name=clean_name,
        trigger_kind=trigger_kind,
        trigger_config=trigger_config,
        action_type=action_type,
        action_config=action_config,
        risk_level=risk_level,
    )
    registration = get_action(action_type)
    validated_config = registration.validate_config(action_config)

    policy.name = clean_name
    policy.description = description or ""
    policy.trigger_kind = trigger_kind
    policy.trigger_config = dict(trigger_config or {})
    policy.action_type = action_type
    policy.action_config = validated_config.model_dump()
    policy.risk_level = risk_level
    session.flush()

    record(
        session,
        event_type="policy.updated",
        action="update",
        entity_type="automation_policy",
        entity_id=policy.id,
        actor=actor,
        outcome=AuditOutcome.OK,
        details={
            "name": policy.name,
            "action_type": action_type,
            "trigger_kind": trigger_kind.value,
            "risk_level": risk_level.value,
        },
        correlation_id=correlation_id,
    )
    return policy


def set_policy_enabled(
    session: Session,
    settings: Settings,
    policy: AutomationPolicy,
    *,
    enabled: bool,
    actor: str = "operator",
    correlation_id: str | None = None,
) -> AutomationPolicy:
    if not settings.automation_engine_enabled:
        raise AutomationEngineDisabledError(settings.automation_blocker or "engine disabled")
    if policy.enabled == enabled:
        return policy
    policy.enabled = enabled
    session.flush()
    record(
        session,
        event_type="policy.enabled" if enabled else "policy.disabled",
        action="enable" if enabled else "disable",
        entity_type="automation_policy",
        entity_id=policy.id,
        actor=actor,
        outcome=AuditOutcome.OK,
        details={"name": policy.name, "enabled": enabled},
        correlation_id=correlation_id,
    )
    return policy


def list_policies(
    session: Session,
    *,
    enabled: bool | None = None,
    limit: int,
    offset: int,
) -> tuple[list[AutomationPolicy], int]:
    query = select(AutomationPolicy)
    if enabled is not None:
        query = query.where(AutomationPolicy.enabled.is_(enabled))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(AutomationPolicy.name).limit(limit).offset(offset)
    ).all()
    return list(rows), int(total)


def get_policy_or_none(session: Session, policy_id: uuid.UUID) -> AutomationPolicy | None:
    return session.get(AutomationPolicy, policy_id)


# ---------------------------------------------------------------------------
# Trigger evaluation
# ---------------------------------------------------------------------------


def _matches_incident(incident: Incident, config: dict[str, Any]) -> bool:
    group_classes = config.get("group_classes")
    if group_classes is not None and incident.group_class.value not in group_classes:
        return False
    min_severity = config.get("min_severity")
    if min_severity is not None:
        if (
            INCIDENT_SEVERITY_RANK[incident.severity]
            < INCIDENT_SEVERITY_RANK[IncidentSeverity(min_severity)]
        ):
            return False
    return True


def _matches_event(event: Event, config: dict[str, Any]) -> bool:
    return event.event_type.value in config.get("event_types", [])


def _has_active_run(session: Session, policy_id: uuid.UUID, trigger_ref: str) -> bool:
    count = session.scalar(
        select(func.count())
        .select_from(AutomationRun)
        .where(
            AutomationRun.policy_id == policy_id,
            AutomationRun.trigger_ref == trigger_ref,
            AutomationRun.status.in_(list(RUN_ACTIVE_STATUSES)),
        )
    )
    return int(count or 0) > 0


def _attempt_number(session: Session, policy_id: uuid.UUID, trigger_ref: str) -> int:
    """How many runs (of any status) already exist for this trigger pair."""
    count = session.scalar(
        select(func.count())
        .select_from(AutomationRun)
        .where(AutomationRun.policy_id == policy_id, AutomationRun.trigger_ref == trigger_ref)
    )
    return int(count or 0) + 1


def _create_run(
    session: Session,
    settings: Settings,
    policy: AutomationPolicy,
    *,
    trigger_ref: str,
    trigger_summary: str,
    reason: str,
    device_id: uuid.UUID | None = None,
    incident_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> AutomationRun:
    registration = get_action(policy.action_type)
    attempt = _attempt_number(session, policy.id, trigger_ref)
    now = utcnow()

    run = AutomationRun(
        policy_id=policy.id,
        policy_name=policy.name,
        status=RunStatus.PENDING_APPROVAL,
        trigger_kind=policy.trigger_kind,
        trigger_ref=trigger_ref,
        trigger_summary=trigger_summary,
        trigger_config=dict(policy.trigger_config or {}),
        action_type=policy.action_type,
        action_config=dict(policy.action_config or {}),
        risk_level=policy.risk_level,
        reason=reason,
        expected_effect=registration.expected_effect,
        idempotency_key=f"{policy.id}:{trigger_ref}:a{attempt}",
        requested_at=now,
        expires_at=now + timedelta(seconds=settings.automation_approval_ttl_seconds),
        device_id=device_id,
        incident_id=incident_id,
        event_id=event_id,
    )
    session.add(run)
    session.flush()

    record(
        session,
        event_type="approval.requested",
        action="create",
        entity_type="automation_run",
        entity_id=run.id,
        actor="system",
        outcome=AuditOutcome.OK,
        details={
            "policy": policy.name,
            "policy_id": str(policy.id),
            "action_type": policy.action_type,
            "risk_level": policy.risk_level.value,
            "trigger_ref": trigger_ref,
            "expires_at": run.expires_at.isoformat(),
        },
        correlation_id=correlation_id,
    )

    device = session.get(Device, device_id) if device_id is not None else None
    incident = session.get(Incident, incident_id) if incident_id is not None else None
    notify(
        session,
        severity=RISK_NOTIFICATION_SEVERITY[policy.risk_level],
        category=NotificationCategory.APPROVAL,
        title=f"Approval requested: {policy.name}",
        body=f"{registration.label} — {trigger_summary}",
        device=device,
        incident=incident,
        event_id=event_id,
        automation_run_id=run.id,
        dedupe_key=f"approval_requested:{run.id}",
        details={
            "run_id": str(run.id),
            "policy_id": str(policy.id),
            "action_type": policy.action_type,
            "risk_level": policy.risk_level.value,
            "expires_at": run.expires_at.isoformat(),
        },
    )
    return run


def evaluate_triggers(
    session: Session,
    settings: Settings,
    *,
    incident_opened: Incident | None = None,
    monitoring_events: list[Event] | None = None,
) -> list[AutomationRun]:
    """Match newly opened incidents / monitoring events against enabled policies.

    Returns the runs created (each in `PENDING_APPROVAL`). Never raises: the
    automation subsystem must not be able to break the pipeline that feeds it,
    and the caller's transaction must not roll back because of it.
    """
    created: list[AutomationRun] = []
    if not settings.automation_engine_enabled:
        return created

    try:
        policies = session.scalars(
            select(AutomationPolicy).where(AutomationPolicy.enabled.is_(True))
        ).all()
        if not policies:
            return created

        if incident_opened is not None:
            for policy in policies:
                if policy.trigger_kind is not TriggerKind.INCIDENT_OPENED:
                    continue
                if not _matches_incident(incident_opened, policy.trigger_config):
                    continue
                trigger_ref = f"incident:{incident_opened.id}"
                if _has_active_run(session, policy.id, trigger_ref):
                    continue
                summary = (
                    f"Incident '{incident_opened.title}' opened "
                    f"({incident_opened.severity.value}, {incident_opened.status.value})"
                )
                created.append(
                    _create_run(
                        session,
                        settings,
                        policy,
                        trigger_ref=trigger_ref,
                        trigger_summary=summary,
                        reason=f"Policy matched an incident that just opened: {summary}",
                        device_id=incident_opened.device_id,
                        incident_id=incident_opened.id,
                    )
                )

        for event in monitoring_events or []:
            for policy in policies:
                if policy.trigger_kind is not TriggerKind.MONITORING_EVENT:
                    continue
                if not _matches_event(event, policy.trigger_config):
                    continue
                trigger_ref = f"{event.device_id or 'network'}:{event.event_type.value}"
                if _has_active_run(session, policy.id, trigger_ref):
                    continue
                created.append(
                    _create_run(
                        session,
                        settings,
                        policy,
                        trigger_ref=trigger_ref,
                        trigger_summary=event.message[:500],
                        reason=f"Policy matched a monitoring event: {event.message[:300]}",
                        device_id=event.device_id,
                        event_id=event.id,
                    )
                )
    except Exception:  # noqa: BLE001 - automation must never break the feeding pipeline
        logger.exception("automation trigger evaluation failed; continuing without it")
        return created

    if created:
        logger.info(
            "automation triggers created pending approvals",
            extra={"runs": len(created), "policies": len(policies)},
        )
    return created


def trigger_manual(
    session: Session,
    settings: Settings,
    *,
    policy: AutomationPolicy,
    actor: str,
    reason: str = "",
    correlation_id: str | None = None,
) -> AutomationRun:
    """An operator explicitly proposes a policy's action now.

    No deduplication: a deliberate human request always creates a new pending
    approval, because "I clicked it again" is a decision, not a duplicate.
    """
    if not settings.automation_engine_enabled:
        raise AutomationEngineDisabledError(settings.automation_blocker or "engine disabled")
    if not policy.enabled:
        raise AutomationValidationError("policy is disabled; enable it first")

    trigger_ref = f"manual:{uuid.uuid4().hex}"
    return _create_run(
        session,
        settings,
        policy,
        trigger_ref=trigger_ref,
        trigger_summary=reason or f"Manually requested by {actor}",
        reason=reason or f"Manually requested by {actor}",
        correlation_id=correlation_id,
    )


# ---------------------------------------------------------------------------
# Approval workflow
# ---------------------------------------------------------------------------


def _expiry_reason(run: AutomationRun) -> str:
    return (
        f"no decision before the approval window closed "
        f"({run.expires_at.isoformat() if run.expires_at else 'n/a'})"
    )


def _mark_expired(session: Session, run: AutomationRun) -> None:
    run.status = RunStatus.EXPIRED
    session.flush()
    record(
        session,
        event_type="approval.expired",
        action="expire",
        entity_type="automation_run",
        entity_id=run.id,
        actor="system",
        outcome=AuditOutcome.OK,
        details={
            "policy": run.policy_name,
            "action_type": run.action_type,
            "requested_at": run.requested_at.isoformat(),
            "expires_at": run.expires_at.isoformat() if run.expires_at else None,
        },
    )
    notify(
        session,
        severity=Severity.INFO,
        category=NotificationCategory.APPROVAL,
        title=f"Approval expired: {run.policy_name}",
        body=_expiry_reason(run),
        automation_run_id=run.id,
        dedupe_key=f"approval_expired:{run.id}",
        details={"run_id": str(run.id), "policy": run.policy_name},
    )


def _expired_by_time(run: AutomationRun, now: datetime) -> bool:
    return run.expires_at is not None and as_aware_utc(run.expires_at) <= now


def _load_run(session: Session, run_id: uuid.UUID) -> AutomationRun:
    run = session.get(AutomationRun, run_id)
    if run is None:
        raise RunNotFoundError(run_id)
    return run


def approve_run(
    session: Session,
    run_id: uuid.UUID,
    *,
    actor: str,
    comment: str | None = None,
    correlation_id: str | None = None,
) -> AutomationRun:
    run = _load_run(session, run_id)
    now = utcnow()

    if run.status is RunStatus.PENDING_APPROVAL and _expired_by_time(run, now):
        _mark_expired(session, run)
        raise ApprovalExpiredError(run.expires_at)
    if run.status is not RunStatus.PENDING_APPROVAL:
        raise RunTransitionError(
            run.status,
            RunStatus.APPROVED,
            f"run is '{run.status.value}'; only pending_approval requests can be approved "
            "(it may already have been decided or executed)",
        )

    run.status = RunStatus.APPROVED
    run.approved_by = actor
    run.approved_at = now
    run.approval_comment = comment
    session.flush()

    record(
        session,
        event_type="approval.approved",
        action="approve",
        entity_type="automation_run",
        entity_id=run.id,
        actor=actor,
        outcome=AuditOutcome.OK,
        details={
            "policy": run.policy_name,
            "action_type": run.action_type,
            "risk_level": run.risk_level.value,
            "comment": comment,
        },
        correlation_id=correlation_id,
    )
    notify(
        session,
        severity=Severity.INFO,
        category=NotificationCategory.APPROVAL,
        title=f"Approved: {run.policy_name} — execute when ready",
        body=f"Approved by {actor}. A separate explicit execution step is required.",
        automation_run_id=run.id,
        dedupe_key=f"approval_decision:{run.id}:approved",
        details={
            "run_id": str(run.id),
            "approved_by": actor,
            "expires_at": run.expires_at.isoformat() if run.expires_at else None,
        },
    )
    return run


def reject_run(
    session: Session,
    run_id: uuid.UUID,
    *,
    actor: str,
    comment: str | None = None,
    correlation_id: str | None = None,
) -> AutomationRun:
    run = _load_run(session, run_id)
    now = utcnow()

    if run.status is RunStatus.PENDING_APPROVAL and _expired_by_time(run, now):
        _mark_expired(session, run)
        raise ApprovalExpiredError(run.expires_at)
    if run.status is not RunStatus.PENDING_APPROVAL:
        raise RunTransitionError(
            run.status,
            RunStatus.REJECTED,
            f"run is '{run.status.value}'; only pending_approval requests can be rejected",
        )

    run.status = RunStatus.REJECTED
    run.rejected_by = actor
    run.rejected_at = now
    run.rejection_comment = comment
    session.flush()

    record(
        session,
        event_type="approval.rejected",
        action="reject",
        entity_type="automation_run",
        entity_id=run.id,
        actor=actor,
        outcome=AuditOutcome.DENIED,
        details={
            "policy": run.policy_name,
            "action_type": run.action_type,
            "comment": comment,
        },
        correlation_id=correlation_id,
    )
    notify(
        session,
        severity=Severity.INFO,
        category=NotificationCategory.APPROVAL,
        title=f"Rejected: {run.policy_name}",
        body=f"Rejected by {actor}. {comment or ''}".strip(),
        automation_run_id=run.id,
        dedupe_key=f"approval_decision:{run.id}:rejected",
        details={"run_id": str(run.id), "rejected_by": actor},
    )
    return run


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def execute_run(
    session: Session,
    settings: Settings,
    run_id: uuid.UUID,
    *,
    actor: str,
    correlation_id: str | None = None,
) -> AutomationRun:
    """The explicit execution step. The only path from APPROVED to EXECUTING."""
    run = _load_run(session, run_id)
    now = utcnow()

    if run.status is RunStatus.APPROVED and _expired_by_time(run, now):
        _mark_expired(session, run)
        raise ApprovalExpiredError(run.expires_at)
    if run.status is not RunStatus.APPROVED:
        raise RunTransitionError(
            run.status,
            RunStatus.EXECUTING,
            (
                f"run is '{run.status.value}'; only approved requests can be executed. "
                "An approved action never runs by itself — call execute explicitly."
            ),
        )

    registration = get_action(run.action_type)
    config = registration.config_model.model_validate(run.action_config)

    run.status = RunStatus.EXECUTING
    run.executed_by = actor
    run.executed_at = now
    session.flush()
    record(
        session,
        event_type="execution.started",
        action="execute",
        entity_type="automation_run",
        entity_id=run.id,
        actor=actor,
        outcome=AuditOutcome.OK,
        details={"policy": run.policy_name, "action_type": run.action_type},
        correlation_id=correlation_id,
    )

    device = session.get(Device, run.device_id) if run.device_id is not None else None
    incident = session.get(Incident, run.incident_id) if run.incident_id is not None else None
    event = session.get(Event, run.event_id) if run.event_id is not None else None
    context = ActionContext(
        session,
        settings,
        run,
        device=device,
        incident=incident,
        event=event,
        config=config,
    )

    started = time.perf_counter()
    try:
        result, verification = registration.execute(context)
    except AutomationActionError as exc:
        duration_ms = (time.perf_counter() - started) * 1000.0
        _finish_failed(session, run, str(exc), duration_ms, actor, correlation_id)
        return run
    except Exception as exc:  # noqa: BLE001 - an unexpected action bug is a FAILED run, not a 500
        duration_ms = (time.perf_counter() - started) * 1000.0
        logger.exception("automation action raised unexpectedly", extra={"run": str(run.id)})
        _finish_failed(
            session,
            run,
            f"unexpected error: {type(exc).__name__}: {exc}",
            duration_ms,
            actor,
            correlation_id,
        )
        return run

    run.status = RunStatus.SUCCEEDED
    run.finished_at = utcnow()
    run.duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
    run.result = result
    run.verification = verification
    session.flush()
    record(
        session,
        event_type="execution.succeeded",
        action="execute",
        entity_type="automation_run",
        entity_id=run.id,
        actor=actor,
        outcome=AuditOutcome.OK,
        details={
            "policy": run.policy_name,
            "action_type": run.action_type,
            "duration_ms": round(run.duration_ms or 0.0, 1),
        },
        correlation_id=correlation_id,
    )
    notify(
        session,
        severity=Severity.INFO,
        category=NotificationCategory.AUTOMATION,
        title=f"Automation succeeded: {run.policy_name}",
        body=str(verification.get("conclusion", "action completed")),
        automation_run_id=run.id,
        dedupe_key=f"automation_result:{run.id}",
        details={
            "run_id": str(run.id),
            "action_type": run.action_type,
            "verification": verification,
        },
    )
    return run


def _finish_failed(
    session: Session,
    run: AutomationRun,
    error: str,
    duration_ms: float,
    actor: str,
    correlation_id: str | None,
) -> None:
    run.status = RunStatus.FAILED
    run.finished_at = utcnow()
    run.duration_ms = round(duration_ms, 1)
    run.error = error
    session.flush()
    record(
        session,
        event_type="execution.failed",
        action="execute",
        entity_type="automation_run",
        entity_id=run.id,
        actor=actor,
        outcome=AuditOutcome.ERROR,
        details={
            "policy": run.policy_name,
            "action_type": run.action_type,
            "error": error[:500],
        },
        correlation_id=correlation_id,
    )
    notify(
        session,
        severity=Severity.WARNING,
        category=NotificationCategory.AUTOMATION,
        title=f"Automation failed: {run.policy_name}",
        body=error[:500],
        automation_run_id=run.id,
        dedupe_key=f"automation_result:{run.id}",
        details={"run_id": str(run.id), "action_type": run.action_type, "error": error[:500]},
    )


# ---------------------------------------------------------------------------
# Cancellation and expiry sweep
# ---------------------------------------------------------------------------


def cancel_run(
    session: Session,
    run_id: uuid.UUID,
    *,
    actor: str,
    reason: str | None = None,
    correlation_id: str | None = None,
) -> AutomationRun:
    run = _load_run(session, run_id)
    cancellable = (RunStatus.PENDING_APPROVAL, RunStatus.APPROVED, RunStatus.EXECUTING)
    if run.status not in cancellable:
        raise RunTransitionError(
            run.status,
            RunStatus.CANCELLED,
            f"run is '{run.status.value}'; only pending_approval, approved or "
            "executing runs can be cancelled",
        )

    run.status = RunStatus.CANCELLED
    run.cancelled_by = actor
    run.cancelled_at = utcnow()
    run.cancellation_reason = reason
    session.flush()
    record(
        session,
        event_type="run.cancelled",
        action="cancel",
        entity_type="automation_run",
        entity_id=run.id,
        actor=actor,
        outcome=AuditOutcome.OK,
        details={
            "policy": run.policy_name,
            "action_type": run.action_type,
            "reason": reason,
        },
        correlation_id=correlation_id,
    )
    notify(
        session,
        severity=Severity.INFO,
        category=NotificationCategory.AUTOMATION,
        title=f"Cancelled: {run.policy_name}",
        body=f"Cancelled by {actor}. {reason or ''}".strip(),
        automation_run_id=run.id,
        dedupe_key=f"run_cancelled:{run.id}",
        details={"run_id": str(run.id), "cancelled_by": actor},
    )
    return run


def expire_stale_runs(session: Session, *, now: datetime | None = None) -> list[AutomationRun]:
    """Mark PENDING_APPROVAL runs past their expiry as EXPIRED.

    Runs on every read of the approval queue and on every status call, so an
    expired approval never lingers in a queue waiting for someone to notice.
    """
    current = as_naive_utc(now or utcnow())
    candidates = session.scalars(
        select(AutomationRun).where(
            AutomationRun.status == RunStatus.PENDING_APPROVAL,
            AutomationRun.expires_at <= current,
        )
    ).all()
    for run in candidates:
        _mark_expired(session, run)
    return list(candidates)


# ---------------------------------------------------------------------------
# Read models
# ---------------------------------------------------------------------------


def list_runs(
    session: Session,
    *,
    status_filter: RunStatus | None = None,
    policy_id: uuid.UUID | None = None,
    limit: int,
    offset: int,
) -> tuple[list[AutomationRun], int]:
    query = select(AutomationRun)
    if status_filter is not None:
        query = query.where(AutomationRun.status == status_filter)
    if policy_id is not None:
        query = query.where(AutomationRun.policy_id == policy_id)
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(AutomationRun.requested_at.desc(), AutomationRun.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


def pending_approvals(session: Session) -> list[AutomationRun]:
    """The approval queue: still-pending runs, soonest-expiring first."""
    expire_stale_runs(session)
    rows = session.scalars(
        select(AutomationRun)
        .where(AutomationRun.status == RunStatus.PENDING_APPROVAL)
        .order_by(AutomationRun.expires_at.asc(), AutomationRun.requested_at.asc())
    ).all()
    return list(rows)


def run_status(session: Session) -> dict[str, int]:
    rows = session.execute(
        select(AutomationRun.status, func.count()).group_by(AutomationRun.status)
    ).all()
    return {status_: int(count) for status_, count in rows}


def automation_status(session: Session, settings: Settings) -> dict[str, Any]:
    """The overview numbers for the Automations page."""
    expired = expire_stale_runs(session)
    if expired:
        session.flush()
    statuses = run_status(session)
    policies_total = int(session.scalar(select(func.count()).select_from(AutomationPolicy)) or 0)
    policies_enabled = int(
        session.scalar(
            select(func.count())
            .select_from(AutomationPolicy)
            .where(AutomationPolicy.enabled.is_(True))
        )
        or 0
    )
    return {
        "engine_enabled": settings.automation_engine_enabled,
        "engine_blocker": settings.automation_blocker,
        "approval_ttl_seconds": settings.automation_approval_ttl_seconds,
        "actions_registered": len(ACTIONS),
        "policies_total": policies_total,
        "policies_enabled": policies_enabled,
        "pending_approvals": statuses.get(RunStatus.PENDING_APPROVAL, 0),
        "awaiting_execution": statuses.get(RunStatus.APPROVED, 0),
        "runs_by_status": {status_.value: count for status_, count in statuses.items()},
        "recently_expired": len(expired),
    }


__all__ = [
    "approve_run",
    "automation_status",
    "cancel_run",
    "create_policy",
    "evaluate_triggers",
    "expire_stale_runs",
    "execute_run",
    "get_policy_or_none",
    "list_policies",
    "list_runs",
    "pending_approvals",
    "reject_run",
    "run_status",
    "set_policy_enabled",
    "trigger_manual",
    "update_policy",
    "validate_policy_fields",
    "validate_trigger_config",
]
