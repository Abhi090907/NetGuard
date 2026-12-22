"""Diagnostic endpoints.

`POST /diagnostics/investigate` is synchronous: it reads stored evidence, runs
deterministic rules and returns the finished report with `200`. There is no
background worker, so the API never returns `202` and never promises a result it
cannot deliver.

Reads are separated from writes so a case can be reviewed without re-running
anything: reports and findings are immutable records, and a finding's evidence is
addressable on its own path.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.database.session import get_db
from app.models import (
    DiagnosticFinding,
    DiagnosticReport,
    EvidenceStrength,
    FindingCategory,
    StatementType,
)
from app.schemas.diagnostics import (
    InvestigationRequest,
    InvestigationResponse,
    ReportDetail,
    ReportListResponse,
    ReportRead,
)
from app.schemas.incidents import (
    EvidenceListResponse,
    EvidenceRead,
    FindingListResponse,
    FindingRead,
    FindingSummary,
    IncidentSyncRead,
)
from app.services.diagnostics import (
    UnknownDeviceError,
    get_finding,
    get_report,
    list_evidence,
    list_findings,
    list_reports,
    reproduce_report,
    run_investigation,
)
from app.services.incidents import get_incident

router = APIRouter(prefix="/diagnostics", tags=["diagnostics"])
logger = get_logger(__name__)


def _report_read(report: DiagnosticReport) -> ReportRead:
    return ReportRead(
        id=report.id,
        incident_id=report.incident_id,
        generated_at=report.generated_at,
        window_seconds=report.window_seconds,
        window_start=report.window_start,
        window_end=report.window_end,
        summary=report.summary,
        evidence_strength=report.evidence_strength,
        rules_version=report.rules_version,
        parameters=report.parameters or {},
        limitations=report.limitations or [],
        device_ids=sorted({device.id for device in report.devices}),
        finding_count=len(report.findings),
    )


def _report_detail(report: DiagnosticReport) -> ReportDetail:
    base = _report_read(report)
    findings = sorted(report.findings, key=lambda finding: (finding.rule_id, finding.title))
    return ReportDetail(
        **base.model_dump(),
        findings=[FindingSummary.model_validate(finding) for finding in findings],
    )


def _require_report(session: Session, report_id: uuid.UUID) -> DiagnosticReport:
    report = get_report(session, report_id)
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"diagnostic report {report_id} not found",
        )
    return report


def _require_finding(session: Session, finding_id: uuid.UUID) -> DiagnosticFinding:
    finding = get_finding(session, finding_id)
    if finding is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"diagnostic finding {finding_id} not found",
        )
    return finding


@router.post(
    "/investigate",
    response_model=InvestigationResponse,
    summary="Run a diagnostic investigation and return the finished report",
    responses={
        404: {"description": "The referenced incident does not exist"},
        422: {"description": "Unknown device ids, invalid window, or ambiguous scope"},
    },
)
def investigate_endpoint(
    payload: InvestigationRequest,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> InvestigationResponse:
    try:
        window_end = payload.validated_window_end(now=utcnow())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    incident = None
    if payload.incident_id is not None:
        incident = get_incident(session, payload.incident_id)
        if incident is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"incident {payload.incident_id} not found",
            )

    try:
        result = run_investigation(
            session,
            settings,
            device_ids=payload.device_ids,
            window_seconds=payload.window_seconds,
            window_end=window_end,
            incident=incident,
            create_incidents=payload.create_incidents,
            auto_resolve=payload.auto_resolve,
        )
    except UnknownDeviceError as exc:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": str(exc),
                "unknown_device_ids": [str(device_id) for device_id in exc.device_ids],
            },
        ) from exc

    session.commit()

    return InvestigationResponse(
        report=_report_detail(result.report),
        findings=[FindingSummary.model_validate(finding) for finding in result.findings],
        incidents=IncidentSyncRead(
            created=[incident_.id for incident_ in result.incident_sync.created],
            updated=[incident_.id for incident_ in result.incident_sync.updated],
            reopened=[incident_.id for incident_ in result.incident_sync.reopened],
            resolved=[incident_.id for incident_ in result.incident_sync.resolved],
        ),
    )


@router.get(
    "/reports",
    response_model=ReportListResponse,
    summary="List diagnostic reports, newest first",
)
def list_reports_endpoint(
    incident_id: uuid.UUID | None = Query(default=None),
    device_id: uuid.UUID | None = Query(default=None),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> ReportListResponse:
    if since is not None and until is not None and since > until:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="since must not be later than until",
        )

    rows, total = list_reports(
        session,
        incident_id=incident_id,
        device_id=device_id,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    return ReportListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[_report_read(report) for report in rows],
    )


@router.get(
    "/reports/{report_id}",
    response_model=ReportDetail,
    summary="Report with its findings",
    responses={404: {"description": "No report with that id"}},
)
def get_report_endpoint(
    report_id: uuid.UUID, session: Session = Depends(get_db)
) -> ReportDetail:
    return _report_detail(_require_report(session, report_id))


@router.post(
    "/reports/{report_id}/reproduce",
    response_model=InvestigationResponse,
    summary="Re-run a report from its stored parameters",
    responses={404: {"description": "No report with that id"}},
)
def reproduce_report_endpoint(
    report_id: uuid.UUID, session: Session = Depends(get_db)
) -> InvestigationResponse:
    source = _require_report(session, report_id)
    result = reproduce_report(session, source)
    session.commit()

    return InvestigationResponse(
        report=_report_detail(result.report),
        findings=[FindingSummary.model_validate(finding) for finding in result.findings],
        incidents=IncidentSyncRead(),
    )


@router.get(
    "/findings",
    response_model=FindingListResponse,
    summary="List diagnostic findings across reports",
)
def list_findings_endpoint(
    report_id: uuid.UUID | None = Query(default=None),
    incident_id: uuid.UUID | None = Query(default=None),
    device_id: uuid.UUID | None = Query(default=None),
    rule_id: str | None = Query(default=None, max_length=64),
    category: FindingCategory | None = Query(default=None),
    statement_type: StatementType | None = Query(default=None),
    min_strength: EvidenceStrength | None = Query(
        default=None, description="Only findings at or above this evidence strength"
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> FindingListResponse:
    rows, total = list_findings(
        session,
        report_id=report_id,
        incident_id=incident_id,
        device_id=device_id,
        rule_id=rule_id,
        category=category,
        statement_type=statement_type,
        min_strength=min_strength,
        limit=limit,
        offset=offset,
    )

    return FindingListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[FindingSummary.model_validate(row) for row in rows],
    )


@router.get(
    "/findings/{finding_id}",
    response_model=FindingRead,
    summary="A finding with its evidence",
    responses={404: {"description": "No finding with that id"}},
)
def get_finding_endpoint(
    finding_id: uuid.UUID, session: Session = Depends(get_db)
) -> FindingRead:
    finding = _require_finding(session, finding_id)
    return FindingRead.model_validate(finding)


@router.get(
    "/findings/{finding_id}/evidence",
    response_model=EvidenceListResponse,
    summary="The observations supporting a finding",
    responses={404: {"description": "No finding with that id"}},
)
def get_finding_evidence_endpoint(
    finding_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> EvidenceListResponse:
    _require_finding(session, finding_id)
    rows = list_evidence(session, finding_id)
    page = rows[offset : offset + limit]

    return EvidenceListResponse(
        finding_id=finding_id,
        total=len(rows),
        count=len(page),
        limit=limit,
        offset=offset,
        items=[EvidenceRead.model_validate(row) for row in page],
    )


__all__ = ["router"]
