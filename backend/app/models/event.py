"""Discrete things that happened, in order, with attribution."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import EventType, ObservationSource, Severity


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Event(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An immutable observation-derived record.

    `device_id` is nullable because some events are network-scoped (a scan that
    found nothing, a WAN probe failure) rather than device-scoped.

    `source` records *how* the fact was obtained. A device that stopped
    answering ICMP produces an ICMP-sourced event; it does not, on its own,
    justify a claim that the device lost power.
    """

    __tablename__ = "events"
    __table_args__ = (
        sa.Index("ix_events_occurred_at", "occurred_at"),
        sa.Index("ix_events_device_occurred", "device_id", "occurred_at"),
        sa.Index("ix_events_type_occurred", "event_type", "occurred_at"),
    )

    device_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("devices.id", ondelete="CASCADE"),
        index=True,
    )

    event_type: Mapped[EventType] = mapped_column(
        enum_column(EventType, name="event_type"),
        nullable=False,
    )
    severity: Mapped[Severity] = mapped_column(
        enum_column(Severity, name="event_severity"),
        nullable=False,
        default=Severity.INFO,
        server_default=Severity.INFO.value,
    )
    source: Mapped[ObservationSource | None] = mapped_column(
        enum_column(ObservationSource, name="event_source"),
        doc="Which probe or mechanism produced this event.",
    )

    occurred_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
    )
    message: Mapped[str] = mapped_column(sa.Text, nullable=False)

    details: Mapped[dict[str, Any]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        doc="Raw supporting values (latency, probe target, transition from/to).",
    )

    device: Mapped["Device | None"] = relationship(back_populates="events")  # noqa: F821

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Event {self.event_type.value} device={self.device_id} at={self.occurred_at}>"
