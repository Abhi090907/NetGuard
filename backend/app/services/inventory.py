"""Device inventory: turning observations into durable state.

This is where "what a scanner saw" becomes "what NetGuard knows". It is the only
module allowed to mutate the `devices` table, so identity rules live in exactly
one place.

Identity rules, in order of precedence:

1. **MAC address** — the strongest identifier available without credentials.
2. **IP address, but only for a device that has no MAC yet** — an IP alone is
   weak evidence (DHCP reassigns them), so it is used to adopt an existing
   anonymous record, never to overwrite an identified one.

A host that disappears from a scan is *evidence* of absence, not proof: a
firewall can hide a device that is still running. The event carries that
limitation explicitly.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import as_naive_utc
from app.discovery.models import DiscoveredHost, ScanReport
from app.models import Device, DeviceKind, DeviceStatus, Event, EventType, Severity
from app.models.enums import ObservationSource

logger = get_logger(__name__)


@dataclass(slots=True)
class InventoryOutcome:
    """What one scan changed. Returned to the API and written to the log."""

    created: list[Device] = field(default_factory=list)
    updated: list[Device] = field(default_factory=list)
    disappeared: list[Device] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)

    @property
    def seen(self) -> int:
        return len(self.created) + len(self.updated)


def _record_event(
    session: Session,
    *,
    event_type: EventType,
    message: str,
    device: Device | None = None,
    severity: Severity = Severity.INFO,
    source: ObservationSource | None = None,
    details: dict[str, Any] | None = None,
) -> Event:
    event = Event(
        device_id=device.id if device is not None else None,
        event_type=event_type,
        severity=severity,
        source=source,
        message=message,
        details=details or {},
    )
    session.add(event)
    return event


def _find_existing(session: Session, host: DiscoveredHost) -> Device | None:
    """Resolve a host to an existing device row, if one can be justified."""
    if host.mac_address:
        match = session.scalars(
            select(Device).where(Device.mac_address == host.mac_address)
        ).first()
        if match is not None:
            return match

    if host.ip_address:
        # Adopt an anonymous record for this address only if it has no MAC; a
        # device that already has a MAC is not the same device just because it
        # once held this IP.
        return session.scalars(
            select(Device).where(
                Device.ip_address == host.ip_address,
                Device.mac_address.is_(None),
            )
        ).first()

    return None


def _release_address(session: Session, ip_address: str, keep_device_id: uuid.UUID) -> None:
    """Detach an IP from any other device, recording the move.

    DHCP reuse otherwise leaves two rows claiming the same address, which makes
    every later diagnostic ambiguous.
    """
    holders = session.scalars(
        select(Device).where(
            Device.ip_address == ip_address,
            Device.id != keep_device_id,
        )
    ).all()

    for holder in holders:
        previous_ip = holder.ip_address
        holder.ip_address = None
        _record_event(
            session,
            event_type=EventType.DEVICE_ADDRESS_CHANGED,
            device=holder,
            severity=Severity.WARNING,
            source=ObservationSource.ARP,
            message=f"{holder.display_name} no longer holds {previous_ip}",
            details={
                "reason": "address reassigned to another device",
                "previous_ip": previous_ip,
                "new_holder_id": str(keep_device_id),
            },
        )


def apply_scan(session: Session, report: ScanReport) -> InventoryOutcome:
    """Reconcile one scan report against the database.

    Flushes but does not commit: the caller owns the transaction, so a scan that
    fails mid-way cannot leave a half-applied inventory.
    """
    outcome = InventoryOutcome()
    observed_at = report.finished_at
    seen_ids: set[uuid.UUID] = set()

    for host in report.hosts:
        device = _find_existing(session, host)

        if device is None:
            device = Device(
                mac_address=host.mac_address,
                ip_address=host.ip_address,
                hostname=host.hostname,
                vendor=host.vendor,
                device_kind=host.inferred_kind or DeviceKind.UNKNOWN,
                status=DeviceStatus.ONLINE,
                is_gateway=host.is_gateway,
                first_seen=observed_at,
                last_seen=observed_at,
            )
            session.add(device)
            session.flush()  # assigns the UUID so events can reference it

            # A brand-new device may be occupying an address that another row
            # still claims (DHCP reuse). Detach the previous holder before the
            # inventory is read again, or two devices appear to share an IP.
            if host.ip_address:
                _release_address(session, host.ip_address, device.id)

            outcome.created.append(device)
            seen_ids.add(device.id)
            outcome.events.append(
                _record_event(
                    session,
                    event_type=EventType.DEVICE_DISCOVERED,
                    device=device,
                    source=host.source,
                    message=f"{device.display_name} discovered at {host.ip_address}",
                    details=_evidence(host, report),
                )
            )
            continue

        seen_ids.add(device.id)
        learned: dict[str, Any] = {}

        if host.mac_address and device.mac_address is None:
            device.mac_address = host.mac_address
            learned["mac_address"] = host.mac_address

        if host.ip_address and device.ip_address != host.ip_address:
            _release_address(session, host.ip_address, device.id)
            learned["previous_ip"] = device.ip_address
            device.ip_address = host.ip_address
            learned["ip_address"] = host.ip_address

        if host.hostname and device.hostname != host.hostname:
            learned["previous_hostname"] = device.hostname
            device.hostname = host.hostname
            learned["hostname"] = host.hostname

        if host.vendor and device.vendor != host.vendor:
            device.vendor = host.vendor
            learned["vendor"] = host.vendor

        # Never overwrite an existing classification with an inference.
        if host.inferred_kind and device.device_kind is DeviceKind.UNKNOWN:
            device.device_kind = host.inferred_kind

        if host.is_gateway and not device.is_gateway:
            device.is_gateway = True

        previous_status = device.status
        device.last_seen = observed_at
        device.status = DeviceStatus.ONLINE
        outcome.updated.append(device)

        if previous_status is not DeviceStatus.ONLINE:
            outcome.events.append(
                _record_event(
                    session,
                    event_type=EventType.DEVICE_ONLINE,
                    device=device,
                    source=host.source,
                    message=(
                        f"{device.display_name} is online "
                        f"(was {previous_status.value})"
                    ),
                    details={
                        "previous_status": previous_status.value,
                        **_evidence(host, report),
                    },
                )
            )
        elif learned:
            outcome.events.append(
                _record_event(
                    session,
                    event_type=EventType.DEVICE_SEEN_AGAIN,
                    device=device,
                    source=host.source,
                    message=f"New detail learned for {device.display_name}",
                    details=learned,
                )
            )

    outcome.disappeared.extend(_detect_disappearances(session, report, seen_ids))
    session.flush()
    return outcome


def _detect_disappearances(
    session: Session, report: ScanReport, seen_ids: set[uuid.UUID]
) -> list[Device]:
    """Mark devices that were online before this scan but absent from it."""
    cutoff = as_naive_utc(report.started_at)

    candidates = session.scalars(
        select(Device).where(Device.status == DeviceStatus.ONLINE)
    ).all()

    disappeared: list[Device] = []
    for device in candidates:
        if device.id in seen_ids:
            continue
        if device.last_seen is None:
            continue
        if as_naive_utc(device.last_seen) >= cutoff:
            continue

        device.status = DeviceStatus.OFFLINE
        disappeared.append(device)

        _record_event(
            session,
            event_type=EventType.DEVICE_DISAPPEARED,
            device=device,
            severity=Severity.WARNING,
            source=ObservationSource.ARP,
            message=f"{device.display_name} was not present in the latest scan",
            details={
                "last_seen": device.last_seen.isoformat() if device.last_seen else None,
                "scan_started_at": report.started_at.isoformat(),
                "confidence": "medium",
                # Stated limitation: absence from a scan is not proof of absence.
                "limitation": (
                    "A device can be missed by a scan while still running "
                    "(firewall, power saving, ICMP suppression)."
                ),
            },
        )

    logger.info("disappearance check complete", extra={"disappeared": len(disappeared)})
    return disappeared


def _evidence(host: DiscoveredHost, report: ScanReport) -> dict[str, Any]:
    """Structured evidence attached to an event, with provenance preserved."""
    return {
        "ip_address": host.ip_address,
        "mac_address": host.mac_address,
        "hostname": host.hostname,
        "source": host.source.value,
        "scan_mode": report.mode,
        "simulated": report.is_simulated,
        "open_ports": list(host.open_ports),
        **({"vendor": host.vendor} if host.vendor else {}),
    }
