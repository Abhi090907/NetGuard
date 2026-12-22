"""Network device inventory."""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import DeviceKind, DeviceStatus


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Device(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A device observed on, or known to exist on, the monitored network.

    Identity model (deliberately conservative):
      * `mac_address` is the strongest local identifier available without
        credentials, so it is the preferred natural key.
      * `ip_address` is expected to change (DHCP) and is therefore indexed but
        never treated as identity.
      * `hostname` may be absent, stale, or self-asserted. It is evidence, not
        truth.
      * `device_kind` is always *inferred* and is nullable-by-design: when there
        is no evidence, it is `unknown` rather than a guess.
    """

    __tablename__ = "devices"
    __table_args__ = (
        sa.Index("ix_devices_status_last_seen", "status", "last_seen"),
        # Portable across PostgreSQL and SQLite: `length()` exists in both and a
        # canonical MAC in colon notation is always 17 characters.
        sa.CheckConstraint(
            "mac_address IS NULL OR length(mac_address) = 17",
            name="ck_devices_mac_format",
        ),
    )

    mac_address: Mapped[str | None] = mapped_column(sa.String(17), unique=True, index=True)
    ip_address: Mapped[str | None] = mapped_column(sa.String(45), index=True)
    hostname: Mapped[str | None] = mapped_column(sa.String(255))
    vendor: Mapped[str | None] = mapped_column(sa.String(128))

    device_kind: Mapped[DeviceKind] = mapped_column(
        enum_column(DeviceKind, name="device_kind"),
        nullable=False,
        default=DeviceKind.UNKNOWN,
        server_default=DeviceKind.UNKNOWN.value,
    )
    status: Mapped[DeviceStatus] = mapped_column(
        enum_column(DeviceStatus, name="device_status"),
        nullable=False,
        default=DeviceStatus.UNKNOWN,
        server_default=DeviceStatus.UNKNOWN.value,
    )

    is_gateway: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    is_user_approved: Mapped[bool] = mapped_column(
        sa.Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
        doc="Set when a human confirms the device is theirs and may be acted on.",
    )

    first_seen: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
    )
    last_seen: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    notes: Mapped[str | None] = mapped_column(sa.Text)

    events: Mapped[list["Event"]] = relationship(  # noqa: F821
        back_populates="device",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    metrics: Mapped[list["Metric"]] = relationship(  # noqa: F821
        back_populates="device",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    monitor_targets: Mapped[list["MonitorTarget"]] = relationship(  # noqa: F821
        back_populates="device",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def display_name(self) -> str:
        """Best available human label, with an explicit fallback chain."""
        return self.hostname or self.mac_address or self.ip_address or str(self.id)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<Device {self.display_name} ip={self.ip_address} "
            f"mac={self.mac_address} status={self.status.value}>"
        )
