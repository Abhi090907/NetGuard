"""Append-only audit recording.

The single write path for `AuditEvent`. Every important operation in Phase 6
goes through `record()`:

* policy created / updated / enabled / disabled
* approval requested / approved / rejected / expired
* execution started / succeeded / failed
* run cancelled
* notification generated
* configuration changes (engine enabled/disabled)

Rules:

* `record()` only ever **inserts**. There is no update, delete or rewrite
  path in the API or the ORM layer; the route module for audit is read-only.
* `details` holds identifiers, names, counts and outcomes — never credentials,
  tokens or configuration secrets. Provider status reports *whether* a token
  is configured, not its value.
* The caller owns the transaction: `record()` flushes so the row is visible to
  the rest of the operation, and commits with everything else.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.models import AuditEvent, AuditOutcome

logger = get_logger(__name__)

#: The event_type vocabulary. Dotted: "<domain>.<operation>". The API exposes
#: this list so filters can be built against a known set.
EVENT_TYPES: frozenset[str] = frozenset(
    {
        "policy.created",
        "policy.updated",
        "policy.enabled",
        "policy.disabled",
        "approval.requested",
        "approval.approved",
        "approval.rejected",
        "approval.expired",
        "execution.started",
        "execution.succeeded",
        "execution.failed",
        "run.cancelled",
        "notification.generated",
        "engine.enabled",
        "engine.disabled",
    }
)

ENTITY_TYPES: frozenset[str] = frozenset(
    {
        "automation_policy",
        "automation_run",
        "notification",
        "incident",
        "device",
        "config",
    }
)


def record(
    session: Session,
    *,
    event_type: str,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID | str | int | None = None,
    actor: str = "system",
    outcome: AuditOutcome = AuditOutcome.OK,
    details: dict[str, Any] | None = None,
    correlation_id: str | None = None,
    occurred_at: datetime | None = None,
) -> AuditEvent:
    """Insert one audit row and return it.

    Unknown `event_type`/`entity_type` values raise `ValueError` at dev time —
    the vocabulary is closed so history stays classifiable.
    """
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown audit event type: {event_type!r}")
    if entity_type not in ENTITY_TYPES:
        raise ValueError(f"unknown audit entity type: {entity_type!r}")

    event = AuditEvent(
        occurred_at=occurred_at or utcnow(),
        event_type=event_type,
        action=action,
        actor=actor or "system",
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        outcome=outcome,
        details=details or {},
        correlation_id=correlation_id,
    )
    session.add(event)
    session.flush()
    return event


def list_audit_events(
    session: Session,
    *,
    event_type: str | None = None,
    entity_type: str | None = None,
    actor: str | None = None,
    outcome: AuditOutcome | None = None,
    search: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int,
    offset: int,
) -> tuple[list[AuditEvent], int]:
    """Newest-first paged read of the audit history.

    `search` matches case-insensitively against event type, entity id and the
    JSON details (as text). It is a filter over history, not a mutation of it.
    """
    import sqlalchemy as sa
    from sqlalchemy import func, or_, select

    from app.core.timeutil import as_naive_utc

    def _bound(value: datetime) -> datetime:
        return as_naive_utc(value)

    query = select(AuditEvent)
    if event_type is not None:
        query = query.where(AuditEvent.event_type == event_type)
    if entity_type is not None:
        query = query.where(AuditEvent.entity_type == entity_type)
    if actor is not None:
        query = query.where(AuditEvent.actor == actor)
    if outcome is not None:
        query = query.where(AuditEvent.outcome == outcome)
    if since is not None:
        query = query.where(AuditEvent.occurred_at >= _bound(since))
    if until is not None:
        query = query.where(AuditEvent.occurred_at <= _bound(until))
    if search:
        pattern = f"%{search.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(AuditEvent.event_type).like(pattern),
                func.lower(AuditEvent.entity_id).like(pattern),
                func.lower(AuditEvent.entity_type).like(pattern),
                # JSON is stored as text on SQLite and as jsonb on PostgreSQL;
                # cast through a real SQL type (never the Python `str` builtin,
                # which is not a cacheable SQLAlchemy type).
                func.lower(AuditEvent.details.cast(sa.Text)).like(pattern),
            )
        )

    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(AuditEvent.occurred_at.desc(), AuditEvent.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


def audit_count(session: Session) -> int:
    from sqlalchemy import func, select

    return int(session.scalar(select(func.count()).select_from(AuditEvent)) or 0)


__all__ = ["ENTITY_TYPES", "EVENT_TYPES", "audit_count", "list_audit_events", "record"]
