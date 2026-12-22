"""Time-series measurements attached to a device."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import MetricType, ObservationSource, ProbeStatus


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Metric(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A single numeric measurement.

    Kept intentionally narrow (one row per value) rather than a wide table of
    columns, because the set of measurements grows as probes are added and a
    narrow schema lets Prometheus-style exporters read it without a join.

    A row records *how the probe ended* as well as what it measured. That is what
    makes a failure storable at all: a probe that timed out has no latency to
    report, but it still happened, and silently omitting the row would make the
    availability denominator wrong.

    `details` holds the qualitative evidence that does not belong in a numeric
    column — HTTP status code, error text, port, packet counts. Keeping it out of
    `value` preserves the meaning of the numeric series.
    """

    __tablename__ = "metrics"
    __table_args__ = (
        sa.Index("ix_metrics_device_type_time", "device_id", "metric_type", "recorded_at"),
        sa.Index("ix_metrics_recorded_at", "recorded_at"),
        sa.Index("ix_metrics_type_recorded", "metric_type", "recorded_at"),
        sa.CheckConstraint("value >= 0", name="ck_metrics_value_non_negative"),
    )

    device_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    metric_type: Mapped[MetricType] = mapped_column(
        enum_column(MetricType, name="metric_type"),
        nullable=False,
    )
    value: Mapped[float] = mapped_column(sa.Float, nullable=False)
    unit: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    source: Mapped[ObservationSource | None] = mapped_column(
        enum_column(ObservationSource, name="metric_source"),
    )

    probe_status: Mapped[ProbeStatus] = mapped_column(
        enum_column(ProbeStatus, name="probe_status"),
        nullable=False,
        default=ProbeStatus.SUCCESS,
        server_default=ProbeStatus.SUCCESS.value,
        doc="How the probe that produced this measurement ended.",
    )

    details: Mapped[dict[str, Any]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        # Mirrors the migration: the column is NOT NULL, so raw SQL inserts that
        # omit it (and the backfill of pre-Phase-3 rows) need a database-side
        # value. Without this, any populated metrics table fails to migrate.
        server_default=sa.text("'{}'"),
        doc="Probe evidence that is not a number: status code, error, port, counts.",
    )

    recorded_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
    )

    device: Mapped["Device"] = relationship(back_populates="metrics")  # noqa: F821

    @property
    def succeeded(self) -> bool:
        return self.probe_status is ProbeStatus.SUCCESS

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<Metric {self.metric_type.value}={self.value}{self.unit} "
            f"status={self.probe_status.value} device={self.device_id}>"
        )
