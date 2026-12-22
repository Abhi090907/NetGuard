"""Model-level tests: persistence, defaults, constraints, relationships.

These use a real database engine (SQLite) rather than mocks, so constraint and
cascade behaviour is genuinely exercised.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Device, DeviceKind, DeviceStatus, Event, EventType, Metric, MetricType


def _device(**overrides: object) -> Device:
    payload: dict[str, object] = {
        "mac_address": "aa:bb:cc:dd:ee:ff",
        "ip_address": "192.168.1.105",
        "hostname": "echo-bedroom",
    }
    payload.update(overrides)
    return Device(**payload)  # type: ignore[arg-type]


def _metric(device_id: uuid.UUID, **overrides: object) -> Metric:
    payload: dict[str, object] = {
        "device_id": device_id,
        "metric_type": MetricType.PING_LATENCY_MS,
        "value": 4.2,
        "unit": "ms",
    }
    payload.update(overrides)
    return Metric(**payload)  # type: ignore[arg-type]


def test_device_creation_applies_conservative_defaults(db: Session) -> None:
    device = _device()
    db.add(device)
    db.commit()

    stored = db.scalars(select(Device)).one()
    assert stored.id is not None
    assert isinstance(stored.id, uuid.UUID)
    # No evidence means "unknown", never a guess.
    assert stored.status is DeviceStatus.UNKNOWN
    assert stored.device_kind is DeviceKind.UNKNOWN
    assert stored.is_gateway is False
    assert stored.is_user_approved is False
    assert stored.first_seen is not None
    assert stored.last_seen is None


def test_device_retrieval_roundtrip(db: Session) -> None:
    device = _device(hostname="kitchen-hub", device_kind=DeviceKind.SMART_SPEAKER)
    db.add(device)
    db.commit()

    fetched = db.get(Device, device.id)
    assert fetched is not None
    assert fetched.hostname == "kitchen-hub"
    assert fetched.device_kind is DeviceKind.SMART_SPEAKER


def test_display_name_falls_back_when_hostname_missing(db: Session) -> None:
    named = _device(hostname="laptop")
    unnamed = _device(mac_address=None, ip_address="192.168.1.7", hostname=None)

    assert named.display_name == "laptop"
    assert unnamed.display_name == "192.168.1.7"


def test_duplicate_mac_address_is_rejected(db: Session) -> None:
    db.add(_device(ip_address="192.168.1.10"))
    db.commit()

    db.add(_device(ip_address="192.168.1.11"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_multiple_devices_without_mac_are_allowed(db: Session) -> None:
    """NULL MACs must not collide: many devices hide their hardware address."""
    db.add(_device(mac_address=None, ip_address="192.168.1.20"))
    db.add(_device(mac_address=None, ip_address="192.168.1.21"))
    db.commit()

    assert len(db.scalars(select(Device)).all()) == 2


def test_malformed_mac_is_rejected_by_check_constraint(db: Session) -> None:
    db.add(_device(mac_address="not-a-mac"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_event_records_device_transition(db: Session) -> None:
    device = _device()
    db.add(device)
    db.flush()

    event = Event(
        device_id=device.id,
        event_type=EventType.DEVICE_UNREACHABLE,
        message="echo-bedroom stopped answering ICMP",
        details={"probe": "icmp", "packets_sent": 3, "packets_lost": 3},
    )
    db.add(event)
    db.commit()

    stored = db.scalars(select(Event)).one()
    assert stored.event_type is EventType.DEVICE_UNREACHABLE
    assert stored.device_id == device.id
    assert stored.details["packets_lost"] == 3


def test_network_scoped_event_has_no_device(db: Session) -> None:
    """Scan-level events are not attributable to a single device."""
    db.add(Event(event_type=EventType.SCAN_FAILED, message="nmap exited non-zero"))
    db.commit()

    stored = db.scalars(select(Event)).one()
    assert stored.device_id is None


def test_deleting_device_cascades_to_events_and_metrics(db: Session) -> None:
    device = _device()
    db.add(device)
    db.flush()
    db.add(Event(device_id=device.id, event_type=EventType.DEVICE_ONLINE, message="up"))
    db.add(_metric(device.id))
    db.commit()

    db.delete(device)
    db.commit()

    assert db.scalars(select(Event)).all() == []
    assert db.scalars(select(Metric)).all() == []


def test_metric_persists_typed_value(db: Session) -> None:
    device = _device()
    db.add(device)
    db.flush()

    db.add(_metric(device.id, value=12.5))
    db.commit()

    stored = db.scalars(select(Metric)).one()
    assert stored.metric_type is MetricType.PING_LATENCY_MS
    assert stored.value == pytest.approx(12.5)
    assert stored.unit == "ms"


def test_negative_metric_is_rejected_by_check_constraint(db: Session) -> None:
    device = _device()
    db.add(device)
    db.flush()

    db.add(
        _metric(
            device.id,
            metric_type=MetricType.PING_PACKET_LOSS_PCT,
            value=-1.0,
            unit="%",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_metric_requires_an_existing_device(db: Session) -> None:
    """Foreign keys are enforced, so orphan measurements cannot exist."""
    db.add(
        Metric(
            device_id=uuid.uuid4(),
            metric_type=MetricType.PING_LATENCY_MS,
            value=1.0,
            unit="ms",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
