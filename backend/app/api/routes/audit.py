"""Audit trail endpoints: read-only history.

The whole module is GET. There is deliberately no PUT/PATCH/DELETE — the
append-only guarantee is enforced by the API surface: the application has no
code path that rewrites or removes an audit row, and the documentation says
the rows are the system of record for operator actions.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.automations.audit import EVENT_TYPES, list_audit_events
from app.database.session import get_db
from app.models import AuditOutcome
from app.schemas.automation import AuditEventRead, AuditEventTypeCatalog, AuditListResponse

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("/events", response_model=AuditListResponse)
def audit_events(
    event_type: str | None = Query(
        default=None,
        description="Exact event type, e.g. 'approval.approved'",
    ),
    entity_type: str | None = Query(default=None, description="e.g. 'automation_run'"),
    actor: str | None = Query(default=None),
    outcome: AuditOutcome | None = Query(default=None),
    search: str | None = Query(
        default=None,
        max_length=200,
        description="Case-insensitive match on event type, entity id/type and details",
    ),
    since: datetime | None = Query(default=None, description="Inclusive lower bound (UTC)"),
    until: datetime | None = Query(default=None, description="Inclusive upper bound (UTC)"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> AuditListResponse:
    rows, total = list_audit_events(
        session,
        event_type=event_type,
        entity_type=entity_type,
        actor=actor,
        outcome=outcome,
        search=search,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    return AuditListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[AuditEventRead.model_validate(row) for row in rows],
    )


@router.get("/event-types", response_model=AuditEventTypeCatalog)
def audit_event_types(session: Session = Depends(get_db)) -> AuditEventTypeCatalog:
    """The closed vocabulary, so the UI can build exact filters."""
    from app.automations.audit import ENTITY_TYPES
    from app.models import AUDIT_OUTCOMES

    return AuditEventTypeCatalog(
        event_types=sorted(EVENT_TYPES),
        outcomes=[outcome.value for outcome in sorted(AUDIT_OUTCOMES, key=lambda o: o.value)],
        entity_types=sorted(ENTITY_TYPES),
    )


__all__ = ["router"]
