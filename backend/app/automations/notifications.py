"""Notification creation, deduplication and read status.

The in-app notification center is the one channel that exists in Phase 6.
External providers (email, Telegram, webhook) are declared as interfaces in
`app.automations.providers` but are unconfigured and disabled: `fan_out()` is
the only place delivery *would* happen, and with no configured provider it is
an explicit no-op that still records the no-op in the notification's
`details["delivery"]` so the UI can show "not delivered — no provider
configured" instead of silently pretending.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.automations import providers as provider_registry
from app.automations.audit import record
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.models import (
    AuditOutcome,
    Device,
    Incident,
    Notification,
    NotificationCategory,
    Severity,
)

logger = get_logger(__name__)


def notify(
    session: Session,
    *,
    severity: Severity,
    category: NotificationCategory,
    title: str,
    body: str = "",
    device: Device | None = None,
    incident: Incident | None = None,
    event_id: uuid.UUID | None = None,
    automation_run_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
    record_audit: bool = True,
) -> Notification | None:
    """Create a notification, suppressing duplicates by `dedupe_key`.

    Returns the created notification, or `None` when a notification with the
    same dedupe key already exists (the suppression itself is the answer).
    The caller owns the transaction.
    """
    if dedupe_key is not None:
        from sqlalchemy import select

        existing = session.scalar(
            select(Notification.id).where(Notification.dedupe_key == dedupe_key)
        )
        if existing is not None:
            logger.debug(
                "notification suppressed by dedupe key",
                extra={"dedupe_key": dedupe_key, "title": title[:120]},
            )
            return None

    merged_details: dict[str, Any] = dict(details or {})

    # Fan out to configured external providers first so the row records what
    # actually happened. With no provider configured this is a documented
    # no-op; when Phase 7 wires one up, only this function changes.
    delivery = provider_registry.fan_out(
        severity=severity,
        category=category,
        title=title,
        body=body,
        details=merged_details,
    )
    merged_details["delivery"] = delivery

    notification = Notification(
        severity=severity,
        category=category,
        title=title,
        body=body,
        dedupe_key=dedupe_key,
        details=merged_details,
        device_id=device.id if device is not None else None,
        incident_id=incident.id if incident is not None else None,
        event_id=event_id,
        automation_run_id=automation_run_id,
    )
    session.add(notification)
    session.flush()

    if record_audit:
        record(
            session,
            event_type="notification.generated",
            action="create",
            entity_type="notification",
            entity_id=notification.id,
            actor="system",
            outcome=AuditOutcome.OK,
            details={
                "severity": severity.value,
                "category": category.value,
                "title": title[:160],
            },
        )

    return notification


def list_notifications(
    session: Session,
    *,
    unread_only: bool = False,
    category: NotificationCategory | None = None,
    severity: Severity | None = None,
    device_id: uuid.UUID | None = None,
    limit: int,
    offset: int,
) -> tuple[list[Notification], int]:
    from sqlalchemy import func, select

    query = select(Notification)
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    if category is not None:
        query = query.where(Notification.category == category)
    if severity is not None:
        query = query.where(Notification.severity == severity)
    if device_id is not None:
        query = query.where(Notification.device_id == device_id)

    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


def unread_count(session: Session) -> int:
    from sqlalchemy import func, select

    return int(
        session.scalar(
            select(func.count()).select_from(Notification).where(
                Notification.read_at.is_(None)
            )
        )
        or 0
    )


def mark_read(session: Session, notification: Notification) -> Notification:
    """Mark one notification read. Idempotent: an already-read row is unchanged."""
    if notification.read_at is None:
        notification.read_at = utcnow()
        session.flush()
    return notification


def mark_all_read(session: Session) -> int:
    """Mark every unread notification read. Returns how many changed."""
    from sqlalchemy import update

    result = session.execute(
        update(Notification)
        .where(Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    session.flush()
    return int(result.rowcount or 0)


__all__ = [
    "list_notifications",
    "mark_all_read",
    "mark_read",
    "notify",
    "unread_count",
]
