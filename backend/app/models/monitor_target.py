"""Per-device monitoring configuration.

A row says *what to check* on a device, not *what was found*. Measurements live in
`metrics`; conditions live in `events`. Keeping configuration, measurement and
inference in three separate places is what stops "the config said TCP/80" from
being mistaken for evidence that port 80 was open.

Overrides are nullable on purpose: `None` means "inherit the application default"
rather than "zero", so an operator can raise the global interval without silently
rewriting every device's explicit override.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import ProbeType


class MonitorTarget(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One configured check for one device."""

    __tablename__ = "monitor_targets"
    __table_args__ = (
        # A device gets at most one check of each kind; two ICMP rows for the
        # same device would double-count availability.
        sa.UniqueConstraint("device_id", "probe_type", name="uq_monitor_targets_device_probe"),
        sa.CheckConstraint(
            "port IS NULL OR (port >= 1 AND port <= 65535)",
            name="ck_monitor_targets_port_range",
        ),
        sa.CheckConstraint(
            "interval_seconds IS NULL OR interval_seconds >= 5",
            name="ck_monitor_targets_interval_min",
        ),
        sa.CheckConstraint(
            "timeout_ms IS NULL OR (timeout_ms >= 100 AND timeout_ms <= 60000)",
            name="ck_monitor_targets_timeout_range",
        ),
    )

    device_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    probe_type: Mapped[ProbeType] = mapped_column(
        enum_column(ProbeType, name="probe_type"),
        nullable=False,
    )

    enabled: Mapped[bool] = mapped_column(
        sa.Boolean,
        nullable=False,
        default=True,
        server_default=sa.true(),
    )

    port: Mapped[int | None] = mapped_column(
        sa.SmallInteger,
        doc="Required for TCP; optional for HTTP (defaults to the URL's scheme).",
    )
    url: Mapped[str | None] = mapped_column(
        sa.String(2048),
        doc="Required for HTTP; must be an absolute http(s) URL.",
    )

    interval_seconds: Mapped[int | None] = mapped_column(
        sa.Integer,
        doc="Probe interval override; NULL inherits the application default.",
    )
    timeout_ms: Mapped[int | None] = mapped_column(
        sa.Integer,
        doc="Probe timeout override; NULL inherits the application default.",
    )

    device: Mapped["Device"] = relationship(back_populates="monitor_targets")  # noqa: F821

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<MonitorTarget {self.probe_type.value} device={self.device_id} "
            f"enabled={self.enabled}>"
        )
