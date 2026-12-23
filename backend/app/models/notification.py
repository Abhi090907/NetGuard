"""In-app notifications.

A notification is a record, not a delivery: the row *is* the in-app message.
Provider abstractions (email/telegram/webhook) are declared in
`app.automations.providers` but are unconfigured and disabled in Phase 6 —
nothing external is ever sent, and this table remains the single source of
truth for what the operator should have seen.

`dedupe_key` (nullable, unique) is the duplicate-suppression mechanism: the
service layer may pass a stable key ("approval_requested:<run_id>") and a
second notification with the same key is a no-op, not a second row. Keys are
only used where the caller knows the key is stable for the lifetime of the
condition; free-form notifications leave it NULL, which never collides.

`details` (not `metadata`, which the declarative base reserves) carries
structured extras: references, delivery notes, anything the UI wants to show
without a new column.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import NotificationCategory, Severity


class Notification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One in-app message, with read tracking and optional deduplication."""

    __tablename__ = "notifications"
    __table_args__ = (
        sa.UniqueConstraint("dedupe_key", name="uq_notifications_dedupe"),
        sa.Index("ix_notifications_read_created", "read_at", "created_at"),
        sa.Index("ix_notifications_category", "category"),
        sa.Index("ix_notifications_severity", "severity"),
        sa.Index("ix_notifications_device", "device_id"),
    )

    severity: Mapped[Severity] = mapped_column(
        enum_column(Severity, name="notification_severity"),
        nullable=False,
        default=Severity.INFO,
        server_default=Severity.INFO.value,
    )
    category: Mapped[NotificationCategory] = mapped_column(
        enum_column(NotificationCategory, name="notification_category"),
        nullable=False,
        default=NotificationCategory.SYSTEM,
        server_default=NotificationCategory.SYSTEM.value,
    )

    title: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    body: Mapped[str] = mapped_column(sa.Text, nullable=False, default="")

    read_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        doc="NULL while unread. Read status is a timestamp, not a boolean.",
    )
    dedupe_key: Mapped[str | None] = mapped_column(
        sa.String(255),
        index=True,
        doc="Stable suppression key; NULL for unsuppressible notifications.",
    )

    details: Mapped[dict] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
        doc="Structured extras: delivery notes, counts, references.",
    )

    # Optional references; SET NULL so the message outlives its subjects.
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("devices.id", ondelete="SET NULL")
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="SET NULL")
    )
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("events.id", ondelete="SET NULL")
    )
    automation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("automation_runs.id", ondelete="SET NULL"),
        index=True,
    )

    @property
    def is_read(self) -> bool:
        return self.read_at is not None

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Notification {self.category.value} '{self.title}' read={self.is_read}>"
