"""Incident endpoints.

Lifecycle changes are deliberately narrow: `PATCH` moves an incident between the
statuses the transition map allows, `resolve` and `reopen` are the two named
operations with their own semantics (resolution notes; a mandatory reason). Every
refused transition returns `409` with an explanation, because "you cannot do that
from this state" is a conflict with the resource's state, not a malformed request.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.database.session import get_db
from app.models import Incident, IncidentGroup, IncidentSeverity, IncidentStatus
from app.schemas.incidents import (
    FindingListResponse,
    FindingSummary,
    IncidentDetail,
    IncidentListResponse,
    IncidentRead,
    IncidentReopenRequest,
    IncidentResolveRequest,
    IncidentStatusUpdate,
)
from app.services.incidents import (
    IncidentTransitionError,
    get_incident,
    incident_findings,
    list_incidents,
    reopen,
    resolve,
    transition,
)

router = APIRouter(prefix="/incidents", tags=["incidents"])
logger = get_logger(__name__)

#: How many findings an incident detail embeds before paging is required.
_DETAIL_FINDING_LIMIT = 25


def _require_incident(session: Session, incident_id: uuid.UUID) -> Incident:
    incident = get_incident(session, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"incident {incident_id} not found",
        )
    return incident


def _incident_read(incident: Incident) -> IncidentRead:
    device_ids = sorted({device.id for device in incident.devices})
    if incident.device_id is not None and incident.device_id not in device_ids:
        device_ids.append(incident.device_id)

    return IncidentRead(
        id=incident.id,
        group_key=incident.group_key,
        group_class=incident.group_class,
        title=incident.title,
        description=incident.description,
        severity=incident.severity,
        status=incident.status,
        device_id=incident.device_id,
        device_label=incident.device_label,
        device_ids=device_ids,
        opened_at=incident.opened_at,
        last_observed_at=incident.last_observed_at,
        resolved_at=incident.resolved_at,
        resolution_notes=incident.resolution_notes,
        duration_seconds=incident.duration_seconds,
        investigation_count=incident.investigation_count,
        finding_count=len(incident.findings),
    )


def _incident_detail(incident: Incident) -> IncidentDetail:
    ordered = sorted(
        incident.findings,
        key=lambda finding: finding.created_at or incident.opened_at,
        reverse=True,
    )
    base = _incident_read(incident)
    return IncidentDetail(
        **base.model_dump(),
        findings=[
            FindingSummary.model_validate(finding)
            for finding in ordered[:_DETAIL_FINDING_LIMIT]
        ],
        findings_truncated=len(ordered) > _DETAIL_FINDING_LIMIT,
        event_ids=sorted({event.id for event in incident.events}),
    )


@router.get(
    "",
    response_model=IncidentListResponse,
    summary="List incidents, newest observation first",
)
def list_incidents_endpoint(
    status_filter: IncidentStatus | None = Query(default=None, alias="status"),
    severity: IncidentSeverity | None = Query(default=None),
    group_class: IncidentGroup | None = Query(default=None),
    device_id: uuid.UUID | None = Query(default=None),
    active_only: bool = Query(
        default=False, description="Only incidents that are not resolved"
    ),
    since: datetime | None = Query(default=None, description="Opened at or after"),
    until: datetime | None = Query(default=None, description="Opened at or before"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> IncidentListResponse:
    if since is not None and until is not None and since > until:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="since must not be later than until",
        )

    rows, total = list_incidents(
        session,
        status=status_filter,
        severity=severity,
        group_class=group_class,
        device_id=device_id,
        active_only=active_only,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )

    return IncidentListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[_incident_read(incident) for incident in rows],
    )


@router.get(
    "/{incident_id}",
    response_model=IncidentDetail,
    summary="Incident detail with its most recent findings",
    responses={404: {"description": "No incident with that id"}},
)
def get_incident_endpoint(
    incident_id: uuid.UUID, session: Session = Depends(get_db)
) -> IncidentDetail:
    return _incident_detail(_require_incident(session, incident_id))


@router.patch(
    "/{incident_id}",
    response_model=IncidentDetail,
    summary="Move an incident to another lifecycle status",
    responses={
        404: {"description": "No incident with that id"},
        409: {"description": "Transition not allowed from the current status"},
    },
)
def update_incident_status(
    incident_id: uuid.UUID,
    payload: IncidentStatusUpdate,
    session: Session = Depends(get_db),
) -> IncidentDetail:
    incident = _require_incident(session, incident_id)

    try:
        transition(session, incident, payload.status, notes=payload.notes)
    except IncidentTransitionError as exc:
        session.rollback()
        logger.warning(
            "incident transition refused",
            extra={"incident_id": str(incident_id), "reason": exc.reason},
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.reason) from exc

    session.commit()
    return _incident_detail(_require_incident(session, incident_id))


@router.post(
    "/{incident_id}/resolve",
    response_model=IncidentDetail,
    summary="Resolve an incident",
    responses={
        404: {"description": "No incident with that id"},
        409: {"description": "Already resolved, or the transition is not allowed"},
    },
)
def resolve_incident_endpoint(
    incident_id: uuid.UUID,
    payload: IncidentResolveRequest | None = None,
    session: Session = Depends(get_db),
) -> IncidentDetail:
    incident = _require_incident(session, incident_id)
    notes = payload.notes if payload is not None else None

    try:
        resolve(session, incident, notes=notes)
    except IncidentTransitionError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.reason) from exc

    session.commit()
    return _incident_detail(_require_incident(session, incident_id))


@router.post(
    "/{incident_id}/reopen",
    response_model=IncidentDetail,
    summary="Reopen a resolved incident (reason required)",
    responses={
        404: {"description": "No incident with that id"},
        409: {"description": "The incident is not resolved, so it cannot be reopened"},
        422: {"description": "Missing or too short reason"},
    },
)
def reopen_incident_endpoint(
    incident_id: uuid.UUID,
    payload: IncidentReopenRequest,
    session: Session = Depends(get_db),
) -> IncidentDetail:
    incident = _require_incident(session, incident_id)

    try:
        reopen(session, incident, reason=payload.reason)
    except ValueError as exc:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except IncidentTransitionError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.reason) from exc

    session.commit()
    return _incident_detail(_require_incident(session, incident_id))


@router.get(
    "/{incident_id}/findings",
    response_model=FindingListResponse,
    summary="Diagnostic findings attached to an incident, newest first",
    responses={404: {"description": "No incident with that id"}},
)
def list_incident_findings(
    incident_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> FindingListResponse:
    _require_incident(session, incident_id)
    rows, total = incident_findings(session, incident_id, limit=limit, offset=offset)

    return FindingListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[FindingSummary.model_validate(row) for row in rows],
    )


__all__ = ["router"]
