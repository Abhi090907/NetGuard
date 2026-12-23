"""Notification endpoints: list, read status, provider inventory.

Only *in-app* notification management lives here. There is no endpoint that
configures an external channel or triggers an external send: providers are
declared interfaces (see `app.automations.providers`), and enabling one in
Phase 7 is a code change with review, not a runtime API call.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from fastapi import status as http_status
from sqlalchemy.orm import Session

from app.automations import providers as provider_registry
from app.automations.notifications import (
    list_notifications,
    mark_all_read,
    mark_read,
    unread_count,
)
from app.core.config import get_settings
from app.database.session import get_db
from app.models import Notification, NotificationCategory, Severity
from app.schemas.notifications import (
    MarkAllReadResponse,
    NotificationListResponse,
    NotificationRead,
    NotificationSummaryResponse,
    ProviderStatusResponse,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListResponse)
def notifications(
    unread_only: bool = Query(default=False),
    category: NotificationCategory | None = Query(default=None),
    severity: Severity | None = Query(default=None),
    device_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> NotificationListResponse:
    rows, total = list_notifications(
        session,
        unread_only=unread_only,
        category=category,
        severity=severity,
        device_id=device_id,
        limit=limit,
        offset=offset,
    )
    return NotificationListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        unread=unread_count(session),
        items=[NotificationRead.model_validate(row) for row in rows],
    )


@router.get("/summary", response_model=NotificationSummaryResponse)
def notifications_summary(session: Session = Depends(get_db)) -> NotificationSummaryResponse:
    from sqlalchemy import func, select

    rows = session.execute(
        select(Notification.severity, func.count()).where(Notification.read_at.is_(None))
    ).all()
    return NotificationSummaryResponse(
        unread=unread_count(session),
        by_severity={severity.value: int(count) for severity, count in rows},
    )


@router.post("/{notification_id}/read", response_model=NotificationRead)
def notification_mark_read(
    notification_id: uuid.UUID, session: Session = Depends(get_db)
) -> NotificationRead:
    row = session.get(Notification, notification_id)
    if row is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"notification {notification_id} not found",
        )
    result = mark_read(session, row)
    session.commit()
    return NotificationRead.model_validate(result)


@router.post("/read-all", response_model=MarkAllReadResponse)
def notifications_mark_all_read(session: Session = Depends(get_db)) -> MarkAllReadResponse:
    marked = mark_all_read(session)
    remaining = unread_count(session)
    session.commit()
    return MarkAllReadResponse(marked=marked, remaining_unread=remaining)


# ---------------------------------------------------------------------------
# Providers (status only — configuration is a Phase 7 code change)
# ---------------------------------------------------------------------------


@router.get("/providers", response_model=ProviderStatusResponse)
def notification_providers() -> ProviderStatusResponse:
    return ProviderStatusResponse(providers=provider_registry.provider_status(get_settings()))


__all__ = ["router"]
