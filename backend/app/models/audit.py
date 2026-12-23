"""Audit events: an append-only record of important operations.

Design rules:

* **Append-only.** There is no ORM relationship, no `updated_at`, and no API
  endpoint that updates or deletes an `AuditEvent`. The only code path that
  writes these rows is `app.automations.audit.record()`, and it only ever
  inserts. The database does not enforce append-only (no such constraint
  exists in SQL), so the guarantee is contractual at the API layer: the
  schema deliberately exposes no way to rewrite history through the
  application.
* **Entity references are plain strings, not foreign keys.** An audit row must
  outlive the entity it describes. If a policy or device is deleted, the
  history of what was done to it stays — with the name snapshot in `details`.
* **No secrets.** `details` may hold identifiers, counts, names and outcomes.
  It must never hold credentials, tokens or configuration values; the
  provider-status endpoint reports *that* a token exists, never the token.
"""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import AuditOutcome


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AuditEvent(UUIDPrimaryKeyMixin, Base):
    """One audited operation. Never updated, never deleted through the API."""

    __tablename__ = "audit_events"
    __table_args__ = (
        sa.Index("ix_audit_events_occurred", "occurred_at"),
        sa.Index("ix_audit_events_entity", "entity_type", "entity_id"),
        sa.Index("ix_audit_events_type", "event_type"),
        sa.Index("ix_audit_events_actor", "actor"),
    )

    occurred_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
        doc="When the operation happened (supplied by the recorder, not the clock at INSERT).",
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
        doc="When the audit row itself was written.",
    )

    event_type: Mapped[str] = mapped_column(
        sa.String(128),
        nullable=False,
        doc="Dotted vocabulary, e.g. 'approval.approved', 'execution.failed'.",
    )
    action: Mapped[str] = mapped_column(
        sa.String(64),
        nullable=False,
        doc="Verb of the operation: create, update, approve, execute, read_all, ...",
    )
    actor: Mapped[str] = mapped_column(
        sa.String(128),
        nullable=False,
        default="system",
        server_default=sa.text("'system'"),
        doc="'system' for automated paths, otherwise the operator identity.",
    )

    entity_type: Mapped[str] = mapped_column(
        sa.String(64),
        nullable=False,
        doc="automation_policy | automation_run | notification | incident | config | ...",
    )
    entity_id: Mapped[str | None] = mapped_column(
        sa.String(64),
        doc="UUID as a string; deliberately not a foreign key (see module doc).",
    )

    outcome: Mapped[AuditOutcome] = mapped_column(
        enum_column(AuditOutcome, name="audit_outcome"),
        nullable=False,
        default=AuditOutcome.OK,
        server_default=AuditOutcome.OK.value,
    )

    details: Mapped[dict] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
        doc="Free metadata; identifiers and summaries only, never secrets.",
    )

    correlation_id: Mapped[str | None] = mapped_column(
        sa.String(64),
        doc="Request id (X-Request-ID) when the operation was API-initiated.",
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<AuditEvent {self.event_type} {self.entity_type}:{self.entity_id} "
            f"{self.outcome.value}>"
        )
