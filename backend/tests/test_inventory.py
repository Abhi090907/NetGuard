"""Inventory reconciliation tests.

`apply_scan` is the only code allowed to mutate the `devices` table, so this file
covers the identity rules, the event stream, and disappearance detection.

All reports are constructed in-process; nothing here scans anything.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.discovery.models import DiscoveredHost, ScanReport
from app.models import Device, DeviceKind, DeviceStatus, Event, EventType
from app.models.enums import ObservationSource
from app.services.inventory import apply_scan

BASE = datetime(2026, 3, 9, 12, 0, 0, tzinfo=UTC)


def host(
    ip: str,
    mac: str | None = None,
    hostname: str | None = None,
    *,
    vendor: str | None = None,
    gateway: bool = False,
    kind: DeviceKind | None = None,
    ports: tuple[int, ...] = (),
) -> DiscoveredHost:
    return DiscoveredHost(
        ip_address=ip,
        mac_address=mac,
        hostname=hostname,
        vendor=vendor,
        is_gateway=gateway,
        inferred_kind=kind,
        open_ports=ports,
        source=ObservationSource.MANUAL,
    )


def report(*hosts: DiscoveredHost, offset_seconds: int = 0, mode: str = "simulated") -> ScanReport:
    started = BASE + timedelta(seconds=offset_seconds)
    return ScanReport(
        mode=mode,
        started_at=started,
        finished_at=started + timedelta(seconds=1),
        hosts=tuple(hosts),
    )


def event_types(db: Session) -> list[EventType]:
    events = db.scalars(select(Event).order_by(Event.occurred_at)).all()
    return [event.event_type for event in events]


# ---------------------------------------------------------------------------
# Creation
# ---------------------------------------------------------------------------


def test_first_scan_creates_devices(db: Session) -> None:
    outcome = apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33", "router.lan")))

    assert len(outcome.created) == 1
    assert len(outcome.updated) == 0

    device = db.scalars(select(Device)).one()
    assert device.ip_address == "192.168.1.1"
    assert device.mac_address == "a4:2b:b0:11:22:33"
    assert device.hostname == "router.lan"
    assert device.status is DeviceStatus.ONLINE
    assert device.first_seen is not None
    assert device.last_seen is not None


def test_first_scan_emits_device_discovered(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33")))

    event = db.scalars(select(Event)).one()
    assert event.event_type is EventType.DEVICE_DISCOVERED
    assert event.device_id is not None
    assert event.details["simulated"] is True
    assert event.details["scan_mode"] == "simulated"


def test_discovered_event_carries_provenance(db: Session) -> None:
    """Evidence must say where a fact came from, so simulated data is obvious."""
    apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33", hostname="router.lan")))

    details = db.scalars(select(Event)).one().details
    assert details["source"] == ObservationSource.MANUAL.value
    assert details["ip_address"] == "192.168.1.1"
    assert details["mac_address"] == "a4:2b:b0:11:22:33"


def test_device_without_mac_is_recorded(db: Session) -> None:
    """No MAC is not 'no device'."""
    outcome = apply_scan(db, report(host("192.168.1.57")))

    assert len(outcome.created) == 1
    assert db.scalars(select(Device)).one().mac_address is None


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------


def test_rescan_does_not_duplicate_devices(db: Session) -> None:
    scan = report(host("192.168.1.1", "a4:2b:b0:11:22:33", "router.lan"))

    apply_scan(db, scan)
    second = apply_scan(db, scan)

    assert len(second.created) == 0
    assert len(second.updated) == 1
    assert len(db.scalars(select(Device)).all()) == 1


def test_rescan_with_no_changes_writes_no_events(db: Session) -> None:
    """Repeated scans must not flood the timeline; only changes are events."""
    scan = report(host("192.168.1.1", "a4:2b:b0:11:22:33", "router.lan"))

    apply_scan(db, scan)
    db.scalars(select(Event)).all()

    second = apply_scan(
        db,
        report(host("192.168.1.1", "a4:2b:b0:11:22:33", "router.lan"), offset_seconds=60),
    )

    assert second.events == []


def test_device_without_mac_is_not_duplicated_on_rescan(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.57")))
    second = apply_scan(db, report(host("192.168.1.57"), offset_seconds=60))

    assert len(second.created) == 0
    assert len(db.scalars(select(Device)).all()) == 1


def test_anonymous_device_adopts_mac_when_learned(db: Session) -> None:
    """A host that later reveals its MAC is the same device, not a new one."""
    apply_scan(db, report(host("192.168.1.57")))
    second = apply_scan(db, report(host("192.168.1.57", "aa:bb:cc:dd:ee:ff"), offset_seconds=60))

    assert len(second.created) == 0
    device = db.scalars(select(Device)).one()
    assert device.mac_address == "aa:bb:cc:dd:ee:ff"
    assert EventType.DEVICE_SEEN_AGAIN in event_types(db)


# ---------------------------------------------------------------------------
# Learning new detail
# ---------------------------------------------------------------------------


def test_learning_a_hostname_emits_seen_again(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33")))
    second = apply_scan(
        db, report(host("192.168.1.1", "a4:2b:b0:11:22:33", "router.lan"), offset_seconds=60)
    )

    assert len(second.events) == 1
    event = second.events[0]
    assert event.event_type is EventType.DEVICE_SEEN_AGAIN
    assert event.details["hostname"] == "router.lan"


def test_inferred_kind_never_overwrites_a_known_kind(db: Session) -> None:
    """Classification is a judgement; a later guess must not replace it."""
    apply_scan(db, report(host("192.168.1.88", "b8:27:eb:00:11:22", kind=DeviceKind.IOT)))
    apply_scan(
        db,
        report(
            host("192.168.1.88", "b8:27:eb:00:11:22", kind=DeviceKind.COMPUTER),
            offset_seconds=60,
        ),
    )

    assert db.scalars(select(Device)).one().device_kind is DeviceKind.IOT


def test_gateway_flag_is_sticky(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33", gateway=True)))
    apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33"), offset_seconds=60))

    assert db.scalars(select(Device)).one().is_gateway is True


def test_device_recovering_emits_online_event(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.42", "44:07:0b:fe:dc:ba")))
    # Second scan omits the device, so it disappears...
    apply_scan(db, report(offset_seconds=60))
    # ...and a third scan sees it again.
    third = apply_scan(db, report(host("192.168.1.42", "44:07:0b:fe:dc:ba"), offset_seconds=120))

    assert third.events[0].event_type is EventType.DEVICE_ONLINE
    assert third.events[0].details["previous_status"] == DeviceStatus.OFFLINE.value


# ---------------------------------------------------------------------------
# Disappearance detection
# ---------------------------------------------------------------------------


def test_missing_device_is_marked_offline(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.42", "44:07:0b:fe:dc:ba", "echo-bedroom")))
    outcome = apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33"), offset_seconds=60))

    assert len(outcome.disappeared) == 1
    echo = db.scalars(select(Device).where(Device.ip_address == "192.168.1.42")).one()
    assert echo.status is DeviceStatus.OFFLINE
    assert EventType.DEVICE_DISAPPEARED in event_types(db)


def test_disappearance_event_states_its_confidence_and_limits(db: Session) -> None:
    """Absence from a scan is evidence, not proof, and the record must say so."""
    apply_scan(db, report(host("192.168.1.42", "44:07:0b:fe:dc:ba")))
    apply_scan(db, report(offset_seconds=60))

    event = db.scalars(
        select(Event).where(Event.event_type == EventType.DEVICE_DISAPPEARED)
    ).one()

    assert event.details["confidence"] == "medium"
    assert "still running" in event.details["limitation"]
    assert event.severity.value == "warning"


def test_device_never_seen_is_not_marked_disappeared(db: Session) -> None:
    """A row that was never observed has nothing to disappear from."""
    db.add(
        Device(
            mac_address="aa:bb:cc:00:11:22",
            ip_address="192.168.1.200",
            status=DeviceStatus.ONLINE,
            last_seen=None,
        )
    )
    db.commit()

    outcome = apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33")))

    assert outcome.disappeared == []
    device = db.scalars(select(Device).where(Device.ip_address == "192.168.1.200")).one()
    assert device.status is DeviceStatus.ONLINE


def test_device_seen_in_this_scan_is_never_marked_disappeared(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.42", "44:07:0b:fe:dc:ba")))
    outcome = apply_scan(
        db, report(host("192.168.1.42", "44:07:0b:fe:dc:ba"), offset_seconds=60)
    )

    assert outcome.disappeared == []


# ---------------------------------------------------------------------------
# Address reuse
# ---------------------------------------------------------------------------


def test_new_device_receives_address_previously_held_by_another(db: Session) -> None:
    """DHCP gave the address to a different MAC; the old row must let it go."""
    apply_scan(db, report(host("192.168.1.50", "aa:aa:aa:aa:aa:aa", "old-laptop")))
    outcome = apply_scan(
        db, report(host("192.168.1.50", "bb:bb:bb:bb:bb:bb", "new-laptop"), offset_seconds=60)
    )

    assert len(outcome.created) == 1
    devices = {device.mac_address: device for device in db.scalars(select(Device)).all()}
    assert devices["bb:bb:bb:bb:bb:bb"].ip_address == "192.168.1.50"
    assert devices["aa:aa:aa:aa:aa:aa"].ip_address is None, "the old holder must release the IP"

    changed = db.scalars(
        select(Event).where(Event.event_type == EventType.DEVICE_ADDRESS_CHANGED)
    ).all()
    assert len(changed) == 1
    assert changed[0].details["previous_ip"] == "192.168.1.50"


def test_existing_device_moving_address_keeps_identity(db: Session) -> None:
    apply_scan(db, report(host("192.168.1.50", "aa:aa:aa:aa:aa:aa", "laptop")))
    second = apply_scan(
        db, report(host("192.168.1.77", "aa:aa:aa:aa:aa:aa", "laptop"), offset_seconds=60)
    )

    assert len(second.created) == 0
    device = db.scalars(select(Device)).one()
    assert device.ip_address == "192.168.1.77"
    assert device.mac_address == "aa:aa:aa:aa:aa:aa"


def test_events_are_returned_in_the_outcome(db: Session) -> None:
    outcome = apply_scan(
        db,
        report(
            host("192.168.1.1", "a4:2b:b0:11:22:33", "router.lan"),
            host("192.168.1.42", "44:07:0b:fe:dc:ba", "echo-bedroom"),
        ),
    )

    assert len(outcome.events) == 2
    assert all(event.event_type is EventType.DEVICE_DISCOVERED for event in outcome.events)


@pytest.mark.parametrize("mode", ["simulated", "live"])
def test_scan_mode_is_recorded_per_event(db: Session, mode: str) -> None:
    apply_scan(db, report(host("192.168.1.1", "a4:2b:b0:11:22:33"), mode=mode))

    assert db.scalars(select(Event)).one().details["scan_mode"] == mode
