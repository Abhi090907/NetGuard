"""Running investigations and persisting their reports.

An investigation is synchronous by construction: it reads what monitoring has
already stored and runs pure rules over it. There is no queue, no worker and no
job id, so the API returns `200` with the finished report rather than `202`.

Persistence mirrors the domain split:

* the report records the window and the exact parameters (for reproducibility);
* each finding records its claim type and evidence strength;
* each evidence row references the event/metric it came from *and* snapshots the
  value, so retention cannot hollow out the trail.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.timeutil import as_aware_utc, as_naive_utc, utcnow
from app.diagnostics.context import load_context
from app.diagnostics.engine import Investigation, investigate
from app.diagnostics.thresholds import DiagnosticThresholds
from app.models import (
    EVIDENCE_STRENGTH_RANK,
    Device,
    DiagnosticFinding,
    DiagnosticReport,
    Event,
    FindingEvidence,
    Incident,
    IncidentStatus,
)
from app.services.incidents import (
    IncidentSyncResult,
    apply_findings,
    transition,
)

logger = get_logger(__name__)


class InvestigationError(Exception):
    """Base class for refused investigations."""


class UnknownDeviceError(InvestigationError):
    """One or more requested device ids do not exist."""

    def __init__(self, device_ids: list[uuid.UUID]) -> None:
        self.device_ids = device_ids
        listed = ", ".join(str(device_id) for device_id in device_ids)
        super().__init__(f"unknown device id(s): {listed}")


@dataclass
class InvestigationResult:
    """A finished investigation and its side effects."""

    report: DiagnosticReport
    incident_sync: IncidentSyncResult
    execution: str = "synchronous"
    findings: list[DiagnosticFinding] = field(default_factory=list)


def _validate_scope(session: Session, device_ids: list[uuid.UUID] | None) -> list[Device]:
    """Resolve and validate the scope, rejecting unknown ids explicitly."""
    if device_ids is None:
        return list(session.scalars(select(Device).order_by(Device.ip_address)).all())

    wanted = list(dict.fromkeys(device_ids))
    if not wanted:
        return []

    rows = list(session.scalars(select(Device).where(Device.id.in_(wanted))).all())
    found = {device.id for device in rows}
    missing = [device_id for device_id in wanted if device_id not in found]
    if missing:
        raise UnknownDeviceError(missing)
    return rows


def _persist_report(
    session: Session,
    investigation: Investigation,
    *,
    scope_devices: list[Device],
    incident: Incident | None,
    window_end: datetime,
) -> DiagnosticReport:
    context = investigation.context
    parameters: dict[str, Any] = dict(investigation.parameters)
    parameters["device_ids"] = sorted(str(device.id) for device in scope_devices)
    parameters["scope"] = "inventory" if not scope_devices else "devices"
    parameters["window_end"] = as_aware_utc(window_end).isoformat()

    report = DiagnosticReport(
        incident_id=incident.id if incident is not None else None,
        generated_at=utcnow(),
        window_seconds=context.thresholds.window_seconds,
        window_start=as_naive_utc(context.window_start),
        window_end=as_naive_utc(context.window_end),
        summary=investigation.summary,
        evidence_strength=investigation.evidence_strength,
        rules_version=investigation.rules_version,
        parameters=parameters,
        limitations=list(investigation.limitations),
    )
    session.add(report)
    session.flush()

    for device in scope_devices:
        report.devices.append(device)

    return report


def _persist_finding(
    session: Session, report: DiagnosticReport, finding: Any
) -> DiagnosticFinding:
    row = DiagnosticFinding(
        report_id=report.id,
        device_id=finding.device_id,
        device_label=finding.device_label,
        rule_id=finding.rule_id,
        category=finding.category,
        statement_type=finding.statement_type,
        severity=finding.severity,
        evidence_strength=finding.evidence_strength,
        title=finding.title,
        observed=finding.observed,
        interpretation=finding.interpretation,
        alternatives=list(finding.alternatives),
        next_checks=list(finding.next_checks),
        limitations=list(finding.limitations),
        observation_count=finding.effective_observation_count(),
        first_observed_at=as_naive_utc(finding.first_observed_at)
        if finding.first_observed_at
        else None,
        last_observed_at=as_naive_utc(finding.last_observed_at)
        if finding.last_observed_at
        else None,
        group_key=finding.group_key,
    )
    session.add(row)
    session.flush()

    for ref in finding.evidence:
        session.add(
            FindingEvidence(
                finding_id=row.id,
                kind=ref.kind,
                event_id=ref.event_id,
                metric_id=ref.metric_id,
                device_id=ref.device_id,
                device_label=ref.device_label,
                observed_at=as_naive_utc(ref.observed_at),
                summary=ref.summary,
                value=ref.value,
                unit=ref.unit,
                details=ref.details,
            )
        )

    session.flush()
    return row


def run_investigation(
    session: Session,
    settings: Settings,
    *,
    device_ids: list[uuid.UUID] | None = None,
    window_seconds: int | None = None,
    window_end: datetime | None = None,
    incident: Incident | None = None,
    create_incidents: bool | None = None,
    auto_resolve: bool | None = None,
) -> InvestigationResult:
    """Run one investigation and persist its report.

    The caller owns the transaction: this function flushes but never commits, so
    a route can decide what a successful request means.
    """
    if incident is not None:
        # An incident-scoped investigation looks at the incident's devices, even
        # when the caller passed a wider scope: mixing the two would make the
        # report's scope ambiguous.
        incident_device_ids = [device.id for device in incident.devices]
        if incident.device_id is not None:
            incident_device_ids.append(incident.device_id)
        if incident_device_ids:
            device_ids = list(dict.fromkeys(incident_device_ids))
        elif device_ids is None:
            device_ids = []

    scope_devices = _validate_scope(session, device_ids)
    thresholds = DiagnosticThresholds.from_settings(settings, window_seconds=window_seconds)

    context = load_context(
        session,
        thresholds,
        device_ids=[device.id for device in scope_devices] if device_ids is not None else None,
        window_end=window_end,
    )
    investigation = investigate(context)

    report = _persist_report(
        session,
        investigation,
        scope_devices=scope_devices,
        incident=incident,
        window_end=context.window_end,
    )

    findings = [_persist_finding(session, report, finding) for finding in investigation.findings]

    auto_create = (
        settings.incidents_auto_create if create_incidents is None else create_incidents
    )
    should_resolve = (
        settings.incidents_auto_resolve if auto_resolve is None else auto_resolve
    )

    sync = apply_findings(
        session,
        report,
        findings,
        context,
        scope_device_ids=(
            {device.id for device in scope_devices} if device_ids is not None else None
        ),
        auto_create=auto_create,
        auto_resolve=should_resolve,
        now=context.window_end,
    )

    if incident is not None and incident.status is IncidentStatus.OPEN:
        # Running an investigation is the definition of "investigating".
        transition(
            session,
            incident,
            IncidentStatus.INVESTIGATING,
            notes=f"diagnostic investigation {report.id}",
            now=context.window_end,
        )

    if sync.created:
        # Newly opened incidents can match automation policies. This creates
        # PENDING_APPROVAL runs only — nothing executes on detection — and the
        # engine swallows its own errors so a broken automation policy can
        # never break an investigation.
        from app.automations.engine import evaluate_triggers

        evaluate_triggers(session, settings, incident_opened=sync.created[0])

    logger.info(
        "investigation completed",
        extra={
            "report_id": str(report.id),
            "devices": len(scope_devices),
            "findings": len(findings),
            "incidents_created": len(sync.created),
            "incidents_resolved": len(sync.resolved),
            "window_seconds": thresholds.window_seconds,
        },
    )

    return InvestigationResult(report=report, incident_sync=sync, findings=findings)


def reproduce_report(session: Session, report: DiagnosticReport) -> InvestigationResult:
    """Re-run a report from its stored parameters over stored evidence.

    Side effects are disabled: reproducing history must not create incidents or
    resolve anything. The new report is a fresh record, so the original stays
    untouched as the thing being reproduced.
    """
    parameters = report.parameters or {}
    thresholds = DiagnosticThresholds.from_parameters(parameters)
    device_ids = [
        uuid.UUID(str(value)) for value in parameters.get("device_ids", [])
    ]
    scope_is_inventory = parameters.get("scope") == "inventory"

    context = load_context(
        session,
        thresholds,
        device_ids=None if scope_is_inventory else device_ids,
        window_end=as_aware_utc(report.window_end),
    )
    investigation = investigate(context)

    scope_devices = list(context.devices)
    new_report = _persist_report(
        session,
        investigation,
        scope_devices=[entry.device for entry in scope_devices],
        incident=None,
        window_end=context.window_end,
    )
    new_report.parameters = {**new_report.parameters, "reproduces": str(report.id)}

    findings = [
        _persist_finding(session, new_report, finding) for finding in investigation.findings
    ]

    logger.info(
        "report reproduced",
        extra={"source_report": str(report.id), "report_id": str(new_report.id)},
    )
    return InvestigationResult(
        report=new_report,
        incident_sync=IncidentSyncResult(),
        findings=findings,
    )


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def get_report(session: Session, report_id: uuid.UUID) -> DiagnosticReport | None:
    return session.get(DiagnosticReport, report_id)


def list_reports(
    session: Session,
    *,
    incident_id: uuid.UUID | None = None,
    device_id: uuid.UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[DiagnosticReport], int]:
    filters: list[Any] = []
    if incident_id is not None:
        filters.append(DiagnosticReport.incident_id == incident_id)
    if since is not None:
        filters.append(DiagnosticReport.generated_at >= as_naive_utc(since))
    if until is not None:
        filters.append(DiagnosticReport.generated_at <= as_naive_utc(until))
    if device_id is not None:
        filters.append(
            DiagnosticReport.id.in_(
                select(DiagnosticReport.id).join(
                    DiagnosticReport.devices
                ).where(Device.id == device_id)
            )
        )

    total = session.scalar(
        select(func.count()).select_from(DiagnosticReport).where(*filters)
    ) or 0
    rows = session.scalars(
        select(DiagnosticReport)
        .where(*filters)
        .order_by(DiagnosticReport.generated_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


def get_finding(session: Session, finding_id: uuid.UUID) -> DiagnosticFinding | None:
    return session.get(DiagnosticFinding, finding_id)


def list_findings(
    session: Session,
    *,
    report_id: uuid.UUID | None = None,
    incident_id: uuid.UUID | None = None,
    device_id: uuid.UUID | None = None,
    rule_id: str | None = None,
    category: Any | None = None,
    statement_type: Any | None = None,
    min_strength: Any | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[DiagnosticFinding], int]:
    filters: list[Any] = []
    if report_id is not None:
        filters.append(DiagnosticFinding.report_id == report_id)
    if incident_id is not None:
        filters.append(DiagnosticFinding.incident_id == incident_id)
    if device_id is not None:
        filters.append(DiagnosticFinding.device_id == device_id)
    if rule_id is not None:
        filters.append(DiagnosticFinding.rule_id == rule_id)
    if category is not None:
        filters.append(DiagnosticFinding.category == category)
    if statement_type is not None:
        filters.append(DiagnosticFinding.statement_type == statement_type)
    if min_strength is not None:
        # Filtered in SQL rather than after paging, so `total` still counts what
        # the filter selects.
        allowed = [
            strength
            for strength, rank in EVIDENCE_STRENGTH_RANK.items()
            if rank >= EVIDENCE_STRENGTH_RANK[min_strength]
        ]
        filters.append(DiagnosticFinding.evidence_strength.in_(allowed))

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


def list_evidence(
    session: Session, finding_id: uuid.UUID
) -> list[FindingEvidence]:
    return list(
        session.scalars(
            select(FindingEvidence)
            .where(FindingEvidence.finding_id == finding_id)
            .order_by(FindingEvidence.observed_at)
        ).all()
    )


def evidence_event_ids(session: Session, finding_id: uuid.UUID) -> list[Event]:
    """Resolve the events a finding cites, for callers that want the raw rows."""
    ids = [
        row.event_id
        for row in list_evidence(session, finding_id)
        if row.event_id is not None
    ]
    if not ids:
        return []
    return list(session.scalars(select(Event).where(Event.id.in_(ids))).all())


__all__ = [
    "InvestigationError",
    "InvestigationResult",
    "UnknownDeviceError",
    "get_finding",
    "get_report",
    "list_evidence",
    "list_findings",
    "list_reports",
    "reproduce_report",
    "run_investigation",
]
