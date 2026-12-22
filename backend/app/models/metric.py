"""Time-series measurements attached to a device."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import MetricType, ObservationSource


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Metric(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A single numeric measurement.

    Kept intentionally narrow (one row per value) rather than a wide table of
    columns, because the set of measurements grows as probes are added and a
    narrow schema lets Prometheus-style exporters read it without a join.
    """

    __tablename__ = "metrics"
    __table_args__ = (
        sa.Index("ix_metrics_device_type_time", "device_id", "metric_type", "recorded_at"),
        sa.Index("ix_metrics_recorded_at", "recorded_at"),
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

    recorded_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
    )

    device: Mapped["Device"] = relationship(back_populates="metrics")  # noqa: F821

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Metric {self.metric_type.value}={self.value}{self.unit} device={self.device_id}>"
