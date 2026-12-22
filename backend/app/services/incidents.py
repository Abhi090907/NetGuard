"""Incident grouping, deduplication and lifecycle.

The rules of this module, stated once:

* **Grouping.** A finding carries a `group_key`. That key is the incident's
  identity, and it is unique in the database.
* **Deduplication.** Evidence for a live incident joins it. Evidence for a
  resolved incident reopens it. Neither creates a second incident for the same
  condition, so a device that flaps for an hour produces one incident with many
  observations, not forty incidents.
* **Recovery.** An incident is closed automatically only when the group's own
  condition is demonstrably no longer open *and* the device is producing
  successful measurements again. Silence is not recovery: a device that stopped
  being monitored keeps its incident open until a human closes it.
* **Scope.** Automatic resolution only ever touches incidents whose devices were
  part of the investigation that is running. A scoped investigation must not
  quietly close an unrelated incident it never looked at.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import as_aware_utc, as_naive_utc, utcnow
from app.diagnostics.context import EvidenceContext
from app.diagnostics.rules import INCIDENT_OPENING_RULES
from app.diagnostics.types import Finding
from app.models import (
    ACTIVE_INCIDENT_STATUSES,
    INCIDENT_SEVERITY_RANK,
    INCIDENT_TRANSITIONS,
    Device,
    DiagnosticFinding,
    DiagnosticReport,
    Event,
    EventType,
    Incident,
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
    ProbeType,
    Severity,
)

logger = get_logger(__name__)

#: The monitoring condition(s) that keep an incident of each group open.
#: Used for automatic resolution: an incident is only closed when its own
#: condition is clear, not when some unrelated condition happens to be quiet.
GROUP_CONDITIONS: dict[IncidentGroup, tuple[EventType, ...]] = {
    IncidentGroup.REACHABILITY: (EventType.DEVICE_UNREACHABLE,),
    IncidentGroup.PERFORMANCE: (EventType.HIGH_LATENCY, EventType.PACKET_LOSS_DETECTED),
    IncidentGroup.SERVICE: (EventType.TCP_CHECK_FAILED, EventType.HTTP_CHECK_FAILED),
    IncidentGroup.INTERMITTENT: (EventType.DEVICE_UNREACHABLE,),
    IncidentGroup.NETWORK: (EventType.DEVICE_UNREACHABLE,),
}


class IncidentTransitionError(Exception):
    """A lifecycle transition that is not allowed from the current status."""

    def __init__(self, current: IncidentStatus, target: IncidentStatus, reason: str) -> None:
        super().__init__(reason)
        self.current = current
        self.target = target
        self.reason = reason


@dataclass
class IncidentSyncResult:
    """What one investigation did to the incident set."""

    created: list[Incident] = field(default_factory=list)
    updated: list[Incident] = field(default_factory=list)
    reopened: list[Incident] = field(default_factory=list)
    resolved: list[Incident] = field(default_factory=list)

    @property
    def touched(self) -> int:
        return len(self.created) + len(self.updated) + len(self.reopened) + len(self.resolved)


# ---------------------------------------------------------------------------
# Creation and joining
# ---------------------------------------------------------------------------


def _incident_event(
    session: Session,
    incident: Incident,
    event_type: EventType,
    message: str,
    *,
    occurred_at: datetime,
    severity: Severity,
    details: dict[str, Any],
) -> Event:
    event = Event(
        device_id=incident.device_id,
        event_type=event_type,
        severity=severity,
        message=message,
        details=details,
        occurred_at=occurred_at,
    )
    session.add(event)
    return event


def _create_incident(
    session: Session, finding: DiagnosticFinding, *, now: datetime
) -> Incident:
    severity = finding.severity
    incident = Incident(
        group_key=finding.group_key or "",
        group_class=_group_from_key(finding.group_key),
        title=finding.title,
        description=finding.observed,
        severity=severity,
        status=IncidentStatus.OPEN,
        device_id=finding.device_id,
        device_label=finding.device_label,
        opened_at=now,
        last_observed_at=finding.last_observed_at or now,
        # Counted by the caller, once per investigation, so several findings
        # from one report do not inflate it.
        investigation_count=0,
    )
    session.add(incident)
    session.flush()
    event = _incident_event(
        session,
        incident,
        EventType.INCIDENT_OPENED,
        f"Incident opened: {finding.title}",
        occurred_at=now,
        severity=Severity.WARNING,
        details={
            "rule_id": finding.rule_id,
            "group_key": incident.group_key,
            "evidence_strength": finding.evidence_strength.value,
            "statement_type": finding.statement_type.value,
            "observation_count": finding.observation_count,
        },
    )
    incident.events.append(event)

    logger.info(
        "incident opened",
        extra={
            "incident_id": str(incident.id),
            "group_key": incident.group_key,
            "rule_id": finding.rule_id,
            "severity": severity.value,
        },
    )
    return incident


def _group_from_key(group_key: str | None) -> IncidentGroup:
    """Group class is encoded in the key, so it cannot disagree with it."""
    if not group_key:
        return IncidentGroup.REACHABILITY
    try:
        return IncidentGroup(group_key.rsplit(":", 1)[-1])
    except ValueError:
        return IncidentGroup.REACHABILITY


def _link_finding(
    session: Session,
    incident: Incident,
    finding: Finding,
    report: DiagnosticReport,
    *,
    now: datetime,
) -> None:
    """Attach a persisted finding, its devices and event references."""
    # Appending through the relationship (rather than assigning the foreign key)
    # keeps the already-loaded collection consistent in this session.
    incident.findings.append(finding)

    if finding.device_id is not None:
        device_ids = {device.id for device in incident.devices}
        if finding.device_id not in device_ids:
            device = session.get(Device, finding.device_id)
            if device is not None:
                incident.devices.append(device)

    existing_event_ids = {event.id for event in incident.events}
    for ref in finding.evidence:
        if ref.event_id is not None and ref.event_id not in existing_event_ids:
            event = session.get(Event, ref.event_id)
            if event is not None:
                incident.events.append(event)
                existing_event_ids.add(event.id)

    incident.last_observed_at = max(
        as_aware_utc(incident.last_observed_at), as_aware_utc(now)
    )

    # Severity escalates but never silently downgrades: a human may have triaged
    # it upward, and an automatic downgrade would undo that judgement.
    if INCIDENT_SEVERITY_RANK[finding.severity] > INCIDENT_SEVERITY_RANK[incident.severity]:
        incident.severity = finding.severity

    # Keep the description pointing at the newest observation, so the list view
    # reflects why it is still open.
    incident.description = finding.observed

    logger.info(
        "incident updated",
        extra={
            "incident_id": str(incident.id),
            "group_key": incident.group_key,
            "rule_id": finding.rule_id,
            "report_id": str(report.id),
        },
    )


def _reopen(
    session: Session, incident: Incident, finding: DiagnosticFinding, *, now: datetime
) -> None:
    """Recurrence after resolution: same incident, new chapter.

    `resolution_notes` keeps the *previous* resolution's text and the reopen is
    recorded as an event, so the history of "closed, then came back" stays
    readable instead of being overwritten by the newer state.
    """
    previous = incident.resolved_at
    incident.status = IncidentStatus.REOPENED
    incident.resolved_at = None
    incident.last_observed_at = max(as_aware_utc(incident.last_observed_at), as_aware_utc(now))
    incident.title = finding.title
    incident.description = finding.observed
    if INCIDENT_SEVERITY_RANK[finding.severity] > INCIDENT_SEVERITY_RANK[incident.severity]:
        incident.severity = finding.severity

    event = _incident_event(
        session,
        incident,
        EventType.INCIDENT_OPENED,
        f"Incident reopened: {finding.title}",
        occurred_at=now,
        severity=Severity.WARNING,
        details={
            "reopened": True,
            "rule_id": finding.rule_id,
            "group_key": incident.group_key,
            "previous_resolution_at": previous.isoformat() if previous else None,
            "previous_resolution_notes": incident.resolution_notes,
        },
    )
    incident.events.append(event)


# ---------------------------------------------------------------------------
# Applying findings
# ---------------------------------------------------------------------------


def apply_findings(
    session: Session,
    report: DiagnosticReport,
    findings: list[DiagnosticFinding],
    context: EvidenceContext,
    *,
    scope_device_ids: set[uuid.UUID] | None,
    auto_create: bool = True,
    auto_resolve: bool = True,
    now: datetime | None = None,
) -> IncidentSyncResult:
    """Create/join/reopen incidents for a report's findings, then close the quiet ones.

    `scope_device_ids` is `None` when the investigation covered the whole
    inventory; anything else limits which incidents may be auto-resolved.
    """
    current = as_aware_utc(now) if now is not None else utcnow()
    result = IncidentSyncResult()
    active_keys: set[str] = set()
    # One investigation is one increment per incident, however many of its
    # findings point at that incident.
    counted: set[uuid.UUID] = set()

    for finding in findings:
        if not finding.is_actionable or not finding.group_key:
            continue

        # A `device_recovered` finding shares its group key with the outage it
        # closes, but it must not keep the incident active, create one, or
        # reopen a resolved one. Only opening rules do that.
        opening = finding.rule_id in INCIDENT_OPENING_RULES
        incident = session.scalars(
            select(Incident).where(Incident.group_key == finding.group_key)
        ).first()

        if opening:
            active_keys.add(finding.group_key)
            if incident is None:
                if not auto_create:
                    # Findings still exist; only incident creation is suppressed.
                    continue
                incident = _create_incident(session, finding, now=current)
                result.created.append(incident)
            elif incident.status is IncidentStatus.RESOLVED:
                _reopen(session, incident, finding, now=current)
                result.reopened.append(incident)
            elif incident not in result.updated:
                result.updated.append(incident)
        else:
            # Closing evidence annotates a live incident; it never creates one.
            if incident is None or incident.status is IncidentStatus.RESOLVED:
                continue
            if incident not in result.updated:
                result.updated.append(incident)

        _link_finding(session, incident, finding, report, now=current)
        if incident.id not in counted:
            incident.investigation_count += 1
            counted.add(incident.id)

    if auto_resolve:
        resolved = auto_resolve_incidents(
            session, context, active_keys, scope_device_ids=scope_device_ids, now=current
        )
        result.resolved.extend(resolved)

    return result


def _device_recovered(entry: Any, group: IncidentGroup) -> bool:
    """Positive evidence that this group's condition is over for this device.

    Requires an actual success, not merely an absence of failures: a device that
    stopped being monitored produces no failures either, and resolving on that
    would hide a real outage behind a configuration change.
    """
    conditions = GROUP_CONDITIONS[group]
    if any(entry.condition_open(condition) for condition in conditions):
        return False

    if group is IncidentGroup.SERVICE:
        return (
            entry.window(ProbeType.TCP).successes > 0
            or entry.window(ProbeType.HTTP).successes > 0
        )
    # Reachability, performance, intermittent and network groups all rest on the
    # ICMP series, so a successful reply is the recovery signal for each.
    return entry.window(ProbeType.ICMP).successes > 0


def auto_resolve_incidents(
    session: Session,
    context: EvidenceContext,
    active_keys: set[str],
    *,
    scope_device_ids: set[uuid.UUID] | None,
    now: datetime,
) -> list[Incident]:
    """Close live incidents whose condition is demonstrably over."""
    if scope_device_ids is None:
        candidates = session.scalars(
            select(Incident).where(Incident.status.in_(list(ACTIVE_INCIDENT_STATUSES)))
        ).all()
    else:
        if not scope_device_ids:
            return []
        candidates = session.scalars(
            select(Incident).where(
                Incident.status.in_(list(ACTIVE_INCIDENT_STATUSES)),
                Incident.device_id.in_(scope_device_ids),
            )
        ).all()

    resolved: list[Incident] = []
    for incident in candidates:
        if incident.group_key in active_keys:
            continue
        # A network-scoped incident can only be judged by a whole-inventory run.
        if incident.group_class is IncidentGroup.NETWORK and scope_device_ids is not None:
            continue
        if scope_device_ids is not None and incident.device_id not in scope_device_ids:
            continue

        target_ids = {device.id for device in incident.devices}
        if incident.device_id is not None:
            target_ids.add(incident.device_id)
        entries = [context.device(device_id) for device_id in target_ids]
        entries = [entry for entry in entries if entry is not None]
        if not entries:
            continue

        if not all(_device_recovered(entry, incident.group_class) for entry in entries):
            continue

        notes = (
            f"[automatic] No active evidence in the investigation at {now.isoformat()}: "
            f"the {incident.group_class.value} condition is closed and "
            f"{len(entries)} device(s) are producing successful checks again."
        )
        _transition(
            session,
            incident,
            IncidentStatus.RESOLVED,
            notes=notes,
            now=now,
            automatic=True,
        )
        resolved.append(incident)

        logger.info(
            "incident auto-resolved",
            extra={"incident_id": str(incident.id), "group_key": incident.group_key},
        )

    return resolved


# ---------------------------------------------------------------------------
# Lifecycle transitions
# ---------------------------------------------------------------------------


def _transition(
    session: Session,
    incident: Incident,
    target: IncidentStatus,
    *,
    notes: str | None,
    now: datetime,
    automatic: bool = False,
) -> Incident:
    """Validate and perform one transition, emitting an audit event."""
    current = incident.status
    if target is current:
        raise IncidentTransitionError(
            current, target, f"incident is already {current.value}"
        )
    allowed = INCIDENT_TRANSITIONS[current]
    if target not in allowed:
        raise IncidentTransitionError(
            current,
            target,
            f"cannot move an incident from {current.value} to {target.value}; "
            f"allowed from {current.value}: {sorted(status.value for status in allowed)}",
        )

    incident.status = target

    if target is IncidentStatus.RESOLVED:
        incident.resolved_at = now
        incident.resolution_notes = notes
        event_type = EventType.INCIDENT_RESOLVED
        message = f"Incident resolved: {incident.title}"
        details: dict[str, Any] = {
            "automatic": automatic,
            "resolution_notes": notes,
            "group_key": incident.group_key,
        }
    elif target is IncidentStatus.REOPENED:
        previous = incident.resolved_at
        incident.resolved_at = None
        # `resolution_notes` keeps the previous resolution's text: the reason for
        # reopening is recorded on the event, not written over the closure record.
        event_type = EventType.INCIDENT_OPENED
        message = f"Incident reopened: {incident.title}"
        details = {
            "reopened": True,
            "reason": notes,
            "previous_resolution_at": previous.isoformat() if previous else None,
            "group_key": incident.group_key,
        }
    else:
        event_type = EventType.INCIDENT_OPENED
        message = f"Incident moved to {target.value}: {incident.title}"
        details = {
            "previous_status": current.value,
            "status": target.value,
            "notes": notes,
            "group_key": incident.group_key,
        }

    event = _incident_event(
        session,
        incident,
        event_type,
        message,
        occurred_at=now,
        severity=(
            Severity.INFO if target is IncidentStatus.RESOLVED else Severity.WARNING
        ),
        details=details,
    )
    session.add(event)
    incident.events.append(event)
    incident.last_observed_at = max(
        as_aware_utc(incident.last_observed_at), as_aware_utc(now)
    )
    return incident


def transition(
    session: Session,
    incident: Incident,
    target: IncidentStatus,
    *,
    notes: str | None = None,
    now: datetime | None = None,
) -> Incident:
    """Human-initiated transition (API). Validates against the transition map."""
    current = as_aware_utc(now) if now is not None else utcnow()
    return _transition(session, incident, target, notes=notes, now=current)


def resolve(
    session: Session,
    incident: Incident,
    *,
    notes: str | None = None,
    now: datetime | None = None,
) -> Incident:
    return transition(session, incident, IncidentStatus.RESOLVED, notes=notes, now=now)


def reopen(
    session: Session,
    incident: Incident,
    *,
    reason: str,
    now: datetime | None = None,
) -> Incident:
    """Reopen a resolved incident. A reason is mandatory by contract."""
    if not reason.strip():
        raise ValueError("reason is required to reopen an incident")
    return transition(session, incident, IncidentStatus.REOPENED, notes=reason, now=now)


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def get_incident(session: Session, incident_id: uuid.UUID) -> Incident | None:
    return session.get(Incident, incident_id)


def list_incidents(
    session: Session,
    *,
    status: IncidentStatus | None = None,
    severity: IncidentSeverity | None = None,
    group_class: IncidentGroup | None = None,
    device_id: uuid.UUID | None = None,
    active_only: bool = False,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Incident], int]:
    filters: list[Any] = []
    if status is not None:
        filters.append(Incident.status == status)
    if active_only:
        filters.append(Incident.status.in_(list(ACTIVE_INCIDENT_STATUSES)))
    if severity is not None:
        filters.append(Incident.severity == severity)
    if group_class is not None:
        filters.append(Incident.group_class == group_class)
    if device_id is not None:
        filters.append(Incident.device_id == device_id)
    if since is not None:
        filters.append(Incident.opened_at >= as_naive_utc(since))
    if until is not None:
        filters.append(Incident.opened_at <= as_naive_utc(until))

    total = session.scalar(select(func.count()).select_from(Incident).where(*filters)) or 0
    rows = session.scalars(
        select(Incident)
        .where(*filters)
        .order_by(Incident.last_observed_at.desc(), Incident.opened_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


def incident_findings(
    session: Session,
    incident_id: uuid.UUID,
    *,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[DiagnosticFinding], int]:
    filters = [DiagnosticFinding.incident_id == incident_id]
    total = session.scalar(
        select(func.count()).select_from(DiagnosticFinding).where(*filters)
    ) or 0
    rows = session.scalars(
        select(DiagnosticFinding)
        .where(*filters)
        .order_by(DiagnosticFinding.created_at.desc(), DiagnosticFinding.rule_id)
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


__all__ = [
    "GROUP_CONDITIONS",
    "IncidentSyncResult",
    "IncidentTransitionError",
    "apply_findings",
    "auto_resolve_incidents",
    "get_incident",
    "incident_findings",
    "list_incidents",
    "reopen",
    "resolve",
    "transition",
]
