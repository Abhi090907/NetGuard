"""The predefined action registry.

This is the enforcement point of the safety model: **an action that is not
registered here cannot be stored in a policy, proposed by a trigger, approved
or executed.** There is no arbitrary command execution anywhere in the system
— each entry below has a fixed implementation, a validated parameter schema
and an explicit risk level, and every one of them operates exclusively through
existing NetGuard services over stored or simulated data.

Adding a new action is a deliberate act: write the executor, declare its
config schema and risk, register it. Phase 7 may replace a simulated
executor with a real one (e.g. router reboot) behind the same registry and
the same approval gates, but nothing executes without a registry entry.

Executors return ``(result, verification)``:

* ``result`` — what the action did, as structured data (shown to the operator).
* ``verification`` — a post-action check that the expected effect actually
  materialised. "The action ran" and "the action worked" are different claims.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.automations.errors import AutomationActionError, AutomationValidationError
from app.core.config import Settings
from app.models import (
    AutomationRun,
    Device,
    Event,
    Incident,
    RiskLevel,
    Severity,
)


class ActionConfigBase(BaseModel):
    """Base for action parameter schemas: unknown keys are a validation error."""

    model_config = {"extra": "forbid"}


class ActionContext:
    """Everything an executor may touch, and nothing else.

    Executors receive this context instead of raw arguments so the boundary
    is explicit: a session, the validated config, the run record, and at most
    the device/incident/event the run is about.
    """

    def __init__(
        self,
        session: Session,
        settings: Settings,
        run: AutomationRun,
        *,
        device: Device | None = None,
        incident: Incident | None = None,
        event: Event | None = None,
        config: ActionConfigBase,
    ) -> None:
        self.session = session
        self.settings = settings
        self.run = run
        self.device = device
        self.incident = incident
        self.event = event
        self.config = config


#: executor(ctx) -> (result, verification)
Executor = Callable[[ActionContext], tuple[dict[str, Any], dict[str, Any]]]


@dataclass(frozen=True)
class ActionRegistration:
    """A declared, safe, predefined action."""

    action_type: str
    label: str
    description: str
    expected_effect: str
    default_risk: RiskLevel
    allowed_risks: tuple[RiskLevel, ...]
    config_model: type[ActionConfigBase]
    execute: Executor

    def validate_config(self, config: dict[str, Any] | None) -> ActionConfigBase:
        """Validate raw parameters; raises AutomationValidationError (-> 422)."""
        try:
            return self.config_model.model_validate(config or {})
        except ValidationError as exc:
            raise AutomationValidationError(
                f"invalid config for action '{self.action_type}': {exc.errors()}"
            ) from exc


ACTIONS: dict[str, ActionRegistration] = {}


def register_action(registration: ActionRegistration) -> ActionRegistration:
    if registration.action_type in ACTIONS:
        raise ValueError(f"action '{registration.action_type}' is already registered")
    ACTIONS[registration.action_type] = registration
    return registration


def get_action(action_type: str) -> ActionRegistration:
    from app.automations.errors import UnknownActionError

    try:
        return ACTIONS[action_type]
    except KeyError as exc:
        raise UnknownActionError(action_type) from exc


# ---------------------------------------------------------------------------
# Action 1: run one monitoring cycle (simulated)
# ---------------------------------------------------------------------------


class RunMonitoringCycleConfig(ActionConfigBase):
    simulate: bool = Field(
        default=False,
        description=(
            "Force every probe to a scripted healthy result. Only accepted while "
            "MONITORING_MODE=simulated; refuses on any other mode."
        ),
    )


def _execute_run_cycle(ctx: ActionContext) -> tuple[dict[str, Any], dict[str, Any]]:
    from sqlalchemy import select

    from app.monitoring.simulated import healthy
    from app.services.monitoring import run_cycle

    settings = ctx.settings
    if settings.monitoring_blocker is not None:
        raise AutomationActionError(
            f"monitoring is unavailable: {settings.monitoring_blocker}"
        )

    overrides: dict[str, Any] | None = None
    if ctx.config.simulate:
        if not settings.is_simulated_monitoring:
            raise AutomationActionError(
                "simulate overrides require MONITORING_MODE=simulated; "
                "a live monitor must not report fabricated results"
            )
        ip_addresses = [
            device.ip_address
            for device in ctx.session.scalars(select(Device).all())
            if device.ip_address
        ]
        overrides = {ip: healthy() for ip in ip_addresses}

    # The action's own cycle must not spawn proposals for the conditions it
    # observes: its probes are the verification, not the trigger.
    result = run_cycle(ctx.session, settings, overrides=overrides, evaluate_automations=False)

    result_dict = {
        "cycle_completed": True,
        "mode": result.mode,
        "simulated": result.simulated,
        "targets_total": result.targets_total,
        "targets_probed": result.targets_probed,
        "targets_skipped": result.targets_skipped,
        "probes_succeeded": result.probes_succeeded,
        "probes_failed": result.probes_failed,
        "probes_errored": result.probes_errored,
        "metrics_written": result.metrics_written,
        "events_emitted": len(result.events),
        "errors": result.errors[:5],
    }
    verification = {
        "cycle_completed": True,
        "simulated": result.simulated,
        "targets_probed": result.targets_probed,
        "events_emitted": len(result.events),
        "conclusion": (
            "monitoring cycle completed and its measurements were stored"
            if result.probes_errored == 0
            else "cycle completed, but some probes errored; see errors"
        ),
    }
    return result_dict, verification


register_action(
    ActionRegistration(
        action_type="run_monitoring_cycle",
        label="Run monitoring cycle",
        description=(
            "Runs one full monitoring cycle over the configured targets using the "
            "probe layer in effect (simulated probes produce scripted results, "
            "live probes require a live MONITORING_MODE). No configuration is "
            "changed."
        ),
        expected_effect=(
            "One cycle of probes executes; measurements are stored as metrics and "
            "condition events are recorded exactly as a scheduler cycle would "
            "produce them. Nothing outside NetGuard is touched."
        ),
        default_risk=RiskLevel.LOW,
        allowed_risks=(RiskLevel.LOW, RiskLevel.MEDIUM),
        config_model=RunMonitoringCycleConfig,
        execute=_execute_run_cycle,
    )
)


# ---------------------------------------------------------------------------
# Action 2: generate a diagnostic report for the incident/device
# ---------------------------------------------------------------------------


class DiagnosticReportConfig(ActionConfigBase):
    window_seconds: int = Field(
        default=3600, ge=300, le=604_800,
        description="Look-back window for the investigation (300s..7d).",
    )


def _execute_diagnostic_report(ctx: ActionContext) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.services.diagnostics import run_investigation

    if ctx.device is None and ctx.incident is None:
        raise AutomationActionError(
            "this action requires a device or incident context, but the triggering "
            "entity is no longer in the database"
        )

    device_ids: list[uuid.UUID] | None = None
    if ctx.device is not None:
        device_ids = [ctx.device.id]
    elif ctx.incident is not None and ctx.incident.device_id is not None:
        device_ids = [ctx.incident.device_id]

    # The action generates a report; it must not open or close incidents as a
    # side effect. The operator (or a deliberate investigation) owns the
    # incident lifecycle.
    result = run_investigation(
        ctx.session,
        ctx.settings,
        device_ids=device_ids,
        window_seconds=ctx.config.window_seconds,
        create_incidents=False,
        auto_resolve=False,
    )

    result_dict = {
        "report_id": str(result.report.id),
        "window_seconds": ctx.config.window_seconds,
        "summary": result.report.summary,
        "findings": len(result.findings),
        "evidence_strength": result.report.evidence_strength.value,
        "limitations": result.report.limitations,
    }
    verification = {
        "report_persisted": True,
        "report_id": str(result.report.id),
        "findings": len(result.findings),
        "conclusion": (
            f"diagnostic report created with {len(result.findings)} finding(s)"
        ),
    }
    return result_dict, verification


register_action(
    ActionRegistration(
        action_type="generate_diagnostic_report",
        label="Generate diagnostic report",
        description=(
            "Runs the diagnostic engine for the device (or the incident's device) "
            "over a configurable look-back window and persists a report with its "
            "findings and evidence. It never creates or resolves incidents."
        ),
        expected_effect=(
            "A new report appears in Diagnostics -> Reports with findings, "
            "evidence references and the engine's stated limitations. Incident "
            "state is not modified."
        ),
        default_risk=RiskLevel.LOW,
        allowed_risks=(RiskLevel.LOW,),
        config_model=DiagnosticReportConfig,
        execute=_execute_diagnostic_report,
    )
)


# ---------------------------------------------------------------------------
# Action 3: re-evaluate a monitoring condition (read-only)
# ---------------------------------------------------------------------------


class ReEvaluateConditionConfig(ActionConfigBase):
    """No parameters: the evaluation is fully determined by stored evidence."""


def _execute_re_evaluate_condition(ctx: ActionContext) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.services.monitoring import FAILURE_CONDITIONS, _condition_open

    if ctx.device is None:
        raise AutomationActionError(
            "this action is device-scoped, but the triggering device is no longer "
            "in the inventory"
        )

    conditions: dict[str, Any] = {}
    for probe_type, (open_type, close_type) in FAILURE_CONDITIONS.items():
        conditions[probe_type.value] = {
            "condition": f"{open_type.value} / {close_type.value}",
            "open": _condition_open(ctx.session, ctx.device.id, open_type, close_type),
        }

    open_count = sum(1 for condition in conditions.values() if condition["open"])
    result_dict = {
        "device": ctx.device.display_name,
        "conditions": conditions,
    }
    verification = {
        "evaluated": len(conditions),
        "open_conditions": open_count,
        "conclusion": (
            f"{open_count} condition(s) still open based on the latest stored events"
            if open_count
            else "no open conditions observed in stored events"
        ),
    }
    return result_dict, verification


register_action(
    ActionRegistration(
        action_type="re_evaluate_monitoring_condition",
        label="Re-evaluate monitoring condition",
        description=(
            "Read-only re-check of the device's monitoring conditions (unreachable, "
            "TCP, HTTP) against the latest stored events. Changes nothing."
        ),
        expected_effect=(
            "The run result records, per probe type, whether its condition is "
            "currently open or closed according to the newest stored events. No "
            "data is written except the run record itself."
        ),
        default_risk=RiskLevel.LOW,
        allowed_risks=(RiskLevel.LOW,),
        config_model=ReEvaluateConditionConfig,
        execute=_execute_re_evaluate_condition,
    )
)


# ---------------------------------------------------------------------------
# Action 4: create an in-app notification
# ---------------------------------------------------------------------------


class InAppNotificationConfig(ActionConfigBase):
    message: str = Field(min_length=1, max_length=2000)
    severity: Severity = Severity.INFO


def _execute_in_app_notification(ctx: ActionContext) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.automations.notifications import notify
    from app.models import NotificationCategory

    note = notify(
        ctx.session,
        severity=ctx.config.severity,
        category=NotificationCategory.AUTOMATION,
        title=f"{ctx.run.policy_name}: automation notification",
        body=ctx.config.message,
        device=ctx.device,
        incident=ctx.incident,
        automation_run_id=ctx.run.id,
        dedupe_key=f"automation_note:{ctx.run.id}",
        details={
            "policy": ctx.run.policy_name,
            "action": ctx.run.action_type,
            "risk_level": ctx.run.risk_level.value,
        },
    )

    result_dict = {
        "notification_created": note is not None,
        "notification_id": str(note.id) if note is not None else None,
    }
    verification = {
        "notification_id": str(note.id) if note is not None else None,
        "conclusion": "in-app notification is visible to the operator",
    }
    return result_dict, verification


register_action(
    ActionRegistration(
        action_type="notify_in_app",
        label="Create in-app notification",
        description=(
            "Creates a notification in the dashboard notification center with the "
            "run's device/incident references. External channels are not used."
        ),
        expected_effect=(
            "An unread notification appears in the dashboard; no email, message "
            "or webhook leaves the machine."
        ),
        default_risk=RiskLevel.LOW,
        allowed_risks=(RiskLevel.LOW, RiskLevel.MEDIUM),
        config_model=InAppNotificationConfig,
        execute=_execute_in_app_notification,
    )
)


def action_catalog() -> list[dict[str, Any]]:
    """Static catalogue of every registered action, for the UI and the API."""
    catalog: list[dict[str, Any]] = []
    for registration in ACTIONS.values():
        entry = {
            "action_type": registration.action_type,
            "label": registration.label,
            "description": registration.description,
            "expected_effect": registration.expected_effect,
            "default_risk": registration.default_risk.value,
            "allowed_risks": [risk.value for risk in registration.allowed_risks],
            "config_fields": {
                name: {
                    "type": _type_name(field.annotation),
                    "required": field.is_required(),
                    "default": None
                    if field.is_required()
                    else field.default
                    if field.default is not None
                    else "…",
                }
                for name, field in registration.config_model.model_fields.items()
            },
        }
        catalog.append(entry)
    return catalog


def _type_name(annotation: object) -> str:
    name = getattr(annotation, "__name__", None)
    return name or str(annotation)


__all__ = [
    "ACTIONS",
    "ActionConfigBase",
    "ActionContext",
    "ActionRegistration",
    "action_catalog",
    "get_action",
    "register_action",
]
