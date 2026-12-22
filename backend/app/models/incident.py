"""Incidents: groups of related observations that describe one problem.

An incident is deliberately *not* a copy of an event. Events record single
observations ("probe failed"); an incident records that several observations
belong to the same condition ("this device has been unreachable since 12:04").
Keeping the two apart is what lets an incident be reopened, annotated and
resolved without rewriting history.

Grouping is deterministic and durable:

    group_key = "<scope>:<scope_id or '*'>:<group>"

    e.g. "device:1f3c…:reachability", "network:*:reachability"

The key is unique in the database, which is the whole deduplication mechanism: a
second occurrence of the same condition finds the existing row and either joins it
(while live) or reopens it (if resolved). No in-memory state, no "already
alerted?" flags that a restart would forget.

`device_label` is a snapshot of the device's display name. Device rows can be
deleted or renamed; the incident must still say what it was about.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import (
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


#: Devices an incident concerns. Association rows carry no meaning of their own,
#: so they may be cascaded away with either side; the evidence that matters lives
#: in `finding_evidence`, which snapshots what it referenced.
incident_devices = sa.Table(
    "incident_devices",
    Base.metadata,
    sa.Column(
        "incident_id",
        sa.Uuid(),
        sa.ForeignKey("incidents.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column(
        "device_id",
        sa.Uuid(),
        sa.ForeignKey("devices.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)

#: Monitoring events that contributed to an incident. This is a *link*, not a
#: copy: the events themselves stay in `events` as the immutable record.
incident_events = sa.Table(
    "incident_events",
    Base.metadata,
    sa.Column(
        "incident_id",
        sa.Uuid(),
        sa.ForeignKey("incidents.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column(
        "event_id",
        sa.Uuid(),
        sa.ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class Incident(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One grouped condition, with a lifecycle."""

    __tablename__ = "incidents"
    __table_args__ = (
        # The deduplication mechanism. One row per condition, forever.
        sa.UniqueConstraint("group_key", name="uq_incidents_group_key"),
        sa.Index("ix_incidents_status_opened", "status", "opened_at"),
        sa.Index("ix_incidents_severity_status", "severity", "status"),
        sa.Index("ix_incidents_last_observed", "last_observed_at"),
    )

    group_key: Mapped[str] = mapped_column(
        sa.String(128),
        nullable=False,
        doc="Deterministic grouping identity; unique across all incidents.",
    )
    group_class: Mapped[IncidentGroup] = mapped_column(
        enum_column(IncidentGroup, name="incident_group"),
        nullable=False,
    )

    title: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    description: Mapped[str] = mapped_column(sa.Text, nullable=False, default="")

    severity: Mapped[IncidentSeverity] = mapped_column(
        enum_column(IncidentSeverity, name="incident_severity"),
        nullable=False,
        default=IncidentSeverity.MEDIUM,
        server_default=IncidentSeverity.MEDIUM.value,
    )
    status: Mapped[IncidentStatus] = mapped_column(
        enum_column(IncidentStatus, name="incident_status"),
        nullable=False,
        default=IncidentStatus.OPEN,
        server_default=IncidentStatus.OPEN.value,
    )

    device_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("devices.id", ondelete="SET NULL"),
        index=True,
        doc="Primary device, or NULL for network-scoped incidents.",
    )
    device_label: Mapped[str | None] = mapped_column(
        sa.String(255),
        doc="Snapshot of the device name at detection time; survives deletion.",
    )

    opened_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
    )
    last_observed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
        doc="Newest observation attributed to this incident.",
    )
    resolved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    resolution_notes: Mapped[str | None] = mapped_column(sa.Text)

    investigation_count: Mapped[int] = mapped_column(
        sa.Integer,
        nullable=False,
        default=0,
        server_default=sa.text("0"),
        doc="How many investigations have attached evidence to this incident.",
    )

    devices: Mapped[list["Device"]] = relationship(  # noqa: F821
        secondary=incident_devices,
        lazy="selectin",
    )
    events: Mapped[list["Event"]] = relationship(  # noqa: F821
        secondary=incident_events,
        lazy="selectin",
    )
    findings: Mapped[list["DiagnosticFinding"]] = relationship(  # noqa: F821
        back_populates="incident",
        lazy="selectin",
    )

    @property
    def is_active(self) -> bool:
        """True while the condition may still be happening."""
        return self.status is not IncidentStatus.RESOLVED

    @property
    def duration_seconds(self) -> float | None:
        """How long the incident has been (or was) live, in seconds."""
        end = self.resolved_at or _utcnow()
        start = self.opened_at
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
        if end.tzinfo is None:
            end = end.replace(tzinfo=UTC)
        return round((end - start).total_seconds(), 1)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Incident {self.group_key} {self.status.value} severity={self.severity.value}>"
