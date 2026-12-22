"""Builders for diagnostic tests.

Rules are pure functions of `EvidenceContext`, so most tests build the context by
hand. That keeps rule tests fast and free of database setup, and it makes the
exact evidence under test explicit in the test body instead of implied by a
fixture.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.diagnostics.context import DeviceEvidence, EvidenceContext, ProbeWindow
from app.diagnostics.thresholds import DiagnosticThresholds
from app.models import (
    Device,
    DeviceKind,
    DeviceStatus,
    Event,
    EventType,
    Metric,
    MetricType,
    ProbeStatus,
    ProbeType,
)

#: Fixed clock: diagnostics must never read the wall clock inside a rule.
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def make_device(
    label: str = "device-a",
    *,
    ip: str | None = None,
    is_gateway: bool = False,
    device_id: uuid.UUID | None = None,
) -> Device:
    resolved_ip = ip or f"192.168.1.{abs(hash(label)) % 200 + 10}"
    device = Device(
        mac_address=f"aa:bb:cc:00:00:{abs(hash(label)) % 255:02x}",
        ip_address=resolved_ip,
        hostname=label,
        is_gateway=is_gateway,
        # Column defaults only apply on flush, so set them explicitly: a
        # transient device must look the same as a stored one.
        status=DeviceStatus.UNKNOWN,
        device_kind=DeviceKind.UNKNOWN,
    )
    device.id = device_id or uuid.uuid4()
    return device


def make_metric(
    device: Device,
    metric_type: MetricType,
    value: float,
    status: ProbeStatus = ProbeStatus.SUCCESS,
    *,
    at: datetime | None = None,
    unit: str = "ms",
    details: dict | None = None,
) -> Metric:
    metric = Metric(
        device_id=device.id,
        metric_type=metric_type,
        value=value,
        unit=unit,
        probe_status=status,
        details=details or {},
        recorded_at=at or T0,
    )
    metric.id = uuid.uuid4()
    return metric


def make_event(
    device: Device,
    event_type: EventType,
    *,
    at: datetime | None = None,
    message: str | None = None,
    details: dict | None = None,
) -> Event:
    """A transient Event, as monitoring would have written it."""
    event = Event(
        device_id=device.id,
        event_type=event_type,
        message=message or f"{event_type.value} for {device.display_name}",
        details=details or {},
        occurred_at=at or T0,
    )
    event.id = uuid.uuid4()
    return event


def probe_window(
    probe_type: ProbeType = ProbeType.ICMP,
    *,
    successes: int = 0,
    failures: int = 0,
    timeouts: int = 0,
    errors: int = 0,
    latencies: tuple[float, ...] = (),
    losses: tuple[float, ...] = (),
    failure_rows: tuple[Metric, ...] = (),
    success_rows: tuple[Metric, ...] = (),
) -> ProbeWindow:
    return ProbeWindow(
        probe_type=probe_type,
        successes=successes,
        failures=failures,
        timeouts=timeouts,
        errors=errors,
        latencies=latencies,
        losses=losses,
        failure_rows=failure_rows,
        success_rows=success_rows,
    )


def device_evidence(
    device: Device | None = None,
    *,
    label: str | None = None,
    probes: dict[ProbeType, ProbeWindow] | None = None,
    conditions: tuple[str, ...] = (),
    trailing_failures: dict[ProbeType, int] | None = None,
    transitions: int = 0,
    events: tuple = (),
) -> DeviceEvidence:
    resolved = device or make_device(label or "device-a")
    return DeviceEvidence(
        device=resolved,
        label=label or resolved.display_name,
        probes=probes or {},
        events=events,
        conditions=conditions,
        trailing_failures=trailing_failures or {},
        transitions=transitions,
    )


def make_context(
    *devices: DeviceEvidence,
    thresholds: DiagnosticThresholds | None = None,
    window_seconds: int = 3600,
) -> EvidenceContext:
    return EvidenceContext(
        window_start=T0 - timedelta(seconds=window_seconds),
        window_end=T0,
        thresholds=thresholds or DiagnosticThresholds(window_seconds=window_seconds),
        devices=tuple(devices),
        events=tuple(event for entry in devices for event in entry.events),
    )


# ---------------------------------------------------------------------------
# Database seeding (integration tests)
# ---------------------------------------------------------------------------


def seed_icmp(
    session,
    device: Device,
    *,
    successes: int = 0,
    timeouts: int = 0,
    errors: int = 0,
    failures: int = 0,
    latency_ms: float = 5.0,
    end: datetime | None = None,
    spacing_seconds: int = 30,
) -> None:
    """Write ICMP metrics as a monitoring cycle would: successes, then failures.

    Rows end at `end`, so the newest rows are the failures, which is what
    "consecutive failures at window end" means.
    """
    finish = end or T0
    total = successes + failures + timeouts + errors
    for index in range(total):
        recorded = finish - timedelta(seconds=(total - 1 - index) * spacing_seconds)
        if index < successes:
            session.add(
                Metric(
                    device_id=device.id,
                    metric_type=MetricType.PING_PACKET_LOSS_PCT,
                    value=0.0,
                    unit="%",
                    probe_status=ProbeStatus.SUCCESS,
                    details={"probe_type": "icmp"},
                    recorded_at=recorded,
                )
            )
            session.add(
                Metric(
                    device_id=device.id,
                    metric_type=MetricType.PING_LATENCY_MS,
                    value=latency_ms,
                    unit="ms",
                    probe_status=ProbeStatus.SUCCESS,
                    details={"probe_type": "icmp"},
                    recorded_at=recorded,
                )
            )
        elif index < successes + failures:
            session.add(
                Metric(
                    device_id=device.id,
                    metric_type=MetricType.PING_PACKET_LOSS_PCT,
                    value=100.0,
                    unit="%",
                    probe_status=ProbeStatus.FAILURE,
                    details={"probe_type": "icmp", "error": "destination unreachable"},
                    recorded_at=recorded,
                )
            )
        elif index < successes + failures + timeouts:
            session.add(
                Metric(
                    device_id=device.id,
                    metric_type=MetricType.PING_PACKET_LOSS_PCT,
                    value=100.0,
                    unit="%",
                    probe_status=ProbeStatus.TIMEOUT,
                    details={"probe_type": "icmp", "error": "ping timed out"},
                    recorded_at=recorded,
                )
            )
        else:
            session.add(
                Metric(
                    device_id=device.id,
                    metric_type=MetricType.PING_PACKET_LOSS_PCT,
                    value=0.0,
                    unit="%",
                    probe_status=ProbeStatus.ERROR,
                    details={"probe_type": "icmp", "loss_unavailable": True},
                    recorded_at=recorded,
                )
            )
    session.flush()


def seed_service(
    session,
    device: Device,
    probe_type: ProbeType,
    *,
    successes: int = 0,
    failures: int = 0,
    timeouts: int = 0,
    latency_ms: float = 4.0,
    end: datetime | None = None,
    spacing_seconds: int = 30,
    port: int = 443,
    url: str = "http://192.168.1.10/health",
    status_code: int = 200,
) -> None:
    finish = end or T0
    total = successes + failures + timeouts
    metric_type = (
        MetricType.TCP_CONNECT_MS if probe_type is ProbeType.TCP else MetricType.HTTP_RESPONSE_MS
    )
    for index in range(total):
        recorded = finish - timedelta(seconds=(total - 1 - index) * spacing_seconds)
        if index < successes:
            status, code, value = ProbeStatus.SUCCESS, status_code, latency_ms
        elif index < successes + failures:
            status, code, value = ProbeStatus.FAILURE, status_code if status_code >= 500 else 0, 2.0
        else:
            status, code, value = ProbeStatus.TIMEOUT, None, 1000.0

        details: dict = {"probe_type": probe_type.value}
        if probe_type is ProbeType.TCP:
            details["port"] = port
        else:
            details["url"] = url
            details["status_code"] = code
        if status is not ProbeStatus.SUCCESS:
            details["error"] = (
                "connection timed out" if status is ProbeStatus.TIMEOUT else "refused"
            )

        session.add(
            Metric(
                device_id=device.id,
                metric_type=metric_type,
                value=value,
                unit="ms",
                probe_status=status,
                details=details,
                recorded_at=recorded,
            )
        )
    session.flush()


def seed_event(
    session,
    device: Device,
    event_type: EventType,
    *,
    at: datetime | None = None,
    message: str | None = None,
    details: dict | None = None,
) -> Event:
    event = Event(
        device_id=device.id,
        event_type=event_type,
        message=message or f"{event_type.value} for {device.display_name}",
        details=details or {},
        occurred_at=at or T0,
    )
    session.add(event)
    session.flush()
    return event


def seed_outage(
    session, device: Device, *, at: datetime | None = None, count: int = 5
) -> None:
    """A device that is unreachable now: consecutive timeouts + open condition."""
    moment = at or T0
    seed_icmp(session, device, timeouts=count, end=moment)
    seed_event(
        session, device, EventType.DEVICE_UNREACHABLE, at=moment - timedelta(seconds=30)
    )


def seed_recovery(
    session, device: Device, *, at: datetime | None = None, count: int = 5
) -> None:
    """A device that was unreachable and has just recovered."""
    moment = at or T0
    seed_icmp(session, device, successes=count, end=moment)
    seed_event(
        session, device, EventType.DEVICE_UNREACHABLE, at=moment - timedelta(minutes=10)
    )
    seed_event(
        session, device, EventType.DEVICE_RECOVERED, at=moment - timedelta(seconds=10)
    )


__all__ = [
    "T0",
    "device_evidence",
    "make_context",
    "make_device",
    "make_event",
    "make_metric",
    "probe_window",
    "seed_event",
    "seed_icmp",
    "seed_outage",
    "seed_recovery",
    "seed_service",
]
