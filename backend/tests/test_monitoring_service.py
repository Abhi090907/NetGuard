"""Service-level tests for the monitoring cycle.

Everything runs against a throwaway SQLite database with simulated probes. The
assertions are about evidence: what was stored, what was derived from it, and
which conclusions were deliberately *not* drawn.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.timeutil import utcnow
from app.models import (
    Device,
    DeviceStatus,
    Event,
    EventType,
    Metric,
    MetricType,
    MonitorTarget,
    ProbeStatus,
    ProbeType,
    Severity,
)
from app.monitoring.errors import InvalidTargetError
from app.monitoring.simulated import (
    SimulatedProbeSet,
    healthy,
    http_error,
    lossy,
    refused,
    slow,
    unreachable,
)
from app.monitoring.thresholds import MonitoringThresholds
from app.services.monitoring import (
    device_monitoring_summary,
    list_metrics,
    list_monitoring_events,
    monitoring_status,
    open_condition_counts,
    open_conditions,
    resolve_targets,
    run_cycle,
    target_configs,
    upsert_targets,
)


@pytest.fixture()
def sim_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"monitoring_mode": "simulated"})


def probes_for(scripts=None, overrides=None):  # noqa: ANN001, ANN201
    """Probe set whose script cursors survive between cycles."""
    return SimulatedProbeSet(scripts=scripts, overrides=overrides).probes()


def cycle(  # noqa: ANN001, ANN201
    session: Session,
    settings: Settings,
    probes,  # noqa: ANN001
    *,
    thresholds: MonitoringThresholds | None = None,
    now=None,  # noqa: ANN001
    respect_intervals: bool = False,
):
    result = run_cycle(
        session,
        settings,
        probes=probes,
        thresholds=thresholds,
        now=now,
        respect_intervals=respect_intervals,
    )
    session.commit()
    return result


def events_of(session: Session, event_type: EventType) -> list[Event]:
    return list(session.scalars(select(Event).where(Event.event_type == event_type)).all())


def metrics_of(session: Session, device: Device, metric_type: MetricType) -> list[Metric]:
    return list(
        session.scalars(
            select(Metric)
            .where(Metric.device_id == device.id, Metric.metric_type == metric_type)
            .order_by(Metric.recorded_at)
        ).all()
    )


def add_tcp_target(session: Session, device: Device, port: int = 443) -> MonitorTarget:
    target = MonitorTarget(device_id=device.id, probe_type=ProbeType.TCP, port=port)
    session.add(target)
    session.commit()
    return target


def add_http_target(session: Session, device: Device, url: str) -> MonitorTarget:
    target = MonitorTarget(device_id=device.id, probe_type=ProbeType.HTTP, url=url)
    session.add(target)
    session.commit()
    return target


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def test_successful_icmp_cycle_persists_loss_and_latency(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.20")

    result = cycle(db, sim_settings, probes_for(overrides={"192.168.1.20": healthy(11.0)}))

    assert result.targets_probed == 1
    assert result.probes_succeeded == 1
    assert result.metrics_written == 2

    loss = metrics_of(db, device, MetricType.PING_PACKET_LOSS_PCT)
    latency = metrics_of(db, device, MetricType.PING_LATENCY_MS)
    assert len(loss) == 1 and float(loss[0].value) == 0.0
    assert len(latency) == 1 and float(latency[0].value) == 11.0
    assert latency[0].unit == "ms"
    assert latency[0].probe_status is ProbeStatus.SUCCESS
    assert latency[0].source.value == "icmp"
    assert latency[0].details["simulated"] is True


def test_failed_icmp_cycle_records_loss_but_no_invented_latency(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.21")

    result = cycle(db, sim_settings, probes_for(overrides={"192.168.1.21": unreachable()}))

    assert result.probes_failed == 1
    assert result.metrics_written == 1

    loss = metrics_of(db, device, MetricType.PING_PACKET_LOSS_PCT)
    assert float(loss[0].value) == 100.0
    assert loss[0].probe_status is ProbeStatus.TIMEOUT
    assert metrics_of(db, device, MetricType.PING_LATENCY_MS) == []


def test_cycle_records_an_audit_event(db: Session, sim_settings: Settings, make_device) -> None:  # noqa: ANN001
    make_device("192.168.1.22")

    cycle(db, sim_settings, probes_for())

    audit = events_of(db, EventType.MONITORING_CYCLE_COMPLETED)
    assert len(audit) == 1
    assert audit[0].details["probes_succeeded"] == 1
    assert audit[0].details["simulated"] is True
    assert audit[0].device_id is None, "a cycle is network-scoped, not device-scoped"


def test_monitoring_never_mutates_the_inventory(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.23")
    before_status, before_seen = device.status, device.last_seen

    cycle(db, sim_settings, probes_for(overrides={"192.168.1.23": unreachable()}))

    db.refresh(device)
    assert device.status is before_status is DeviceStatus.UNKNOWN
    assert device.last_seen == before_seen


def test_device_without_ip_produces_no_targets(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.24")
    orphan = Device(mac_address="aa:bb:cc:00:00:99", ip_address=None)
    db.add(orphan)
    db.commit()

    targets = resolve_targets(db, sim_settings)

    assert [t.device_id for t in targets] == [] or all(t.ip_address for t in targets)
    assert orphan.id not in {t.device_id for t in targets}


# ---------------------------------------------------------------------------
# Derived statistics
# ---------------------------------------------------------------------------


def test_availability_is_computed_from_probe_outcomes(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.30")
    scripts = {
        "icmp:192.168.1.30": [healthy(10.0), healthy(11.0), unreachable(), unreachable()]
    }
    probes = probes_for(scripts=scripts)

    for _ in range(4):
        cycle(db, sim_settings, probes)

    summary = device_monitoring_summary(
        db,
        device,
        window_seconds=3600,
        thresholds=MonitoringThresholds.from_settings(sim_settings),
    )

    icmp = summary["probes"]["icmp"]
    assert icmp["probes_total"] == 4
    assert icmp["counts"]["success"] == 2
    assert icmp["counts"]["timeout"] == 2
    assert icmp["availability_pct"] == 50.0


def test_latency_statistics_are_reported(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.31")
    probes = probes_for(
        scripts={"icmp:192.168.1.31": [healthy(10.0), healthy(20.0), healthy(30.0), healthy(40.0)]}
    )

    for _ in range(4):
        cycle(db, sim_settings, probes)

    summary = device_monitoring_summary(
        db,
        device,
        window_seconds=3600,
        thresholds=MonitoringThresholds.from_settings(sim_settings),
    )

    latency = summary["probes"]["icmp"]["latency_ms"]
    assert latency == {
        "min": 10.0,
        "max": 40.0,
        "avg": 25.0,
        "median": 25.0,
        "p95": 40.0,
        "samples": 4,
    }


def test_packet_loss_statistics_are_reported(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.32")
    probes = probes_for(scripts={"icmp:192.168.1.32": [lossy(50.0), lossy(50.0)]})

    for _ in range(2):
        cycle(db, sim_settings, probes)

    summary = device_monitoring_summary(
        db,
        device,
        window_seconds=3600,
        thresholds=MonitoringThresholds.from_settings(sim_settings),
    )

    loss = summary["probes"]["icmp"]["packet_loss_pct"]
    assert loss["avg"] == 50.0
    assert loss["max"] == 50.0
    assert loss["successful_probes"] == 2
    assert loss["failed_probes"] == 0


def test_summary_has_no_availability_before_any_probe(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.33")

    summary = device_monitoring_summary(
        db,
        device,
        window_seconds=3600,
        thresholds=MonitoringThresholds.from_settings(sim_settings),
    )

    assert summary["probes"] == {}
    assert summary["open_conditions"] == []


def test_metric_history_is_paginated_and_filtered(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.34")
    probes = probes_for(scripts={"icmp:192.168.1.34": [healthy(10.0), healthy(20.0)]})
    cycle(db, sim_settings, probes)
    cycle(db, sim_settings, probes)

    rows, total = list_metrics(db, device.id, limit=2, offset=0)
    assert total == 4
    assert len(rows) == 2

    first_page_ids = {row.id for row in rows}
    second_page, _ = list_metrics(db, device.id, limit=2, offset=2)
    assert {row.id for row in second_page}.isdisjoint(first_page_ids)

    latency_only, latency_total = list_metrics(
        db, device.id, metric_type=MetricType.PING_LATENCY_MS
    )
    assert latency_total == 2
    assert all(row.metric_type is MetricType.PING_LATENCY_MS for row in latency_only)


def test_metric_history_respects_the_time_range(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.35")
    cycle(db, sim_settings, probes_for())

    future_rows, _ = list_metrics(db, device.id, since=utcnow() + timedelta(minutes=5))
    past_rows, past_total = list_metrics(db, device.id, until=utcnow() + timedelta(minutes=5))

    assert future_rows == []
    assert past_total == 2


# ---------------------------------------------------------------------------
# Events: thresholds, duplicate suppression, recovery
# ---------------------------------------------------------------------------


def test_unreachable_event_requires_the_failure_threshold(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.40")
    thresholds = MonitoringThresholds(failure_threshold=3)
    probes = probes_for(scripts={"icmp:192.168.1.40": [unreachable()]})

    cycle(db, sim_settings, probes, thresholds=thresholds)
    cycle(db, sim_settings, probes, thresholds=thresholds)
    assert events_of(db, EventType.DEVICE_UNREACHABLE) == [], "two failures is not an outage"

    cycle(db, sim_settings, probes, thresholds=thresholds)
    unreachable_events = events_of(db, EventType.DEVICE_UNREACHABLE)
    assert len(unreachable_events) == 1
    assert unreachable_events[0].severity is Severity.WARNING
    assert unreachable_events[0].details["consecutive_failures"] == 3
    assert "not that the device is down" in unreachable_events[0].details["limitation"]


def test_gateway_unreachable_is_critical(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.1", is_gateway=True)
    probes = probes_for(scripts={"icmp:192.168.1.1": [unreachable()]})

    for _ in range(3):
        cycle(db, sim_settings, probes, thresholds=MonitoringThresholds(failure_threshold=3))

    [event] = events_of(db, EventType.DEVICE_UNREACHABLE)
    assert event.severity is Severity.CRITICAL


def test_repeated_failure_does_not_duplicate_the_event(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.41")
    thresholds = MonitoringThresholds(failure_threshold=2)
    probes = probes_for(scripts={"icmp:192.168.1.41": [unreachable()]})

    for _ in range(5):
        cycle(db, sim_settings, probes, thresholds=thresholds)

    assert len(events_of(db, EventType.DEVICE_UNREACHABLE)) == 1


def test_recovery_event_closes_an_open_condition(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.42")
    thresholds = MonitoringThresholds(failure_threshold=2, recovery_threshold=1)
    probes = probes_for(
        scripts={"icmp:192.168.1.42": [unreachable(), unreachable(), healthy(12.0)]}
    )

    cycle(db, sim_settings, probes, thresholds=thresholds)
    cycle(db, sim_settings, probes, thresholds=thresholds)
    assert open_conditions(db, device.id) == ["DEVICE_UNREACHABLE"]

    cycle(db, sim_settings, probes, thresholds=thresholds)

    recovered = events_of(db, EventType.DEVICE_RECOVERED)
    assert len(recovered) == 1
    assert recovered[0].severity is Severity.INFO
    assert open_conditions(db, device.id) == []


def test_no_recovery_event_without_an_open_condition(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.43")

    for _ in range(3):
        cycle(db, sim_settings, probes_for(overrides={"192.168.1.43": healthy(9.0)}))

    assert events_of(db, EventType.DEVICE_RECOVERED) == []


def test_high_latency_event_and_recovery(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.44")
    thresholds = MonitoringThresholds(latency_warning_ms=100.0)
    probes = probes_for(scripts={"icmp:192.168.1.44": [slow(250.0), healthy(15.0)]})

    cycle(db, sim_settings, probes, thresholds=thresholds)
    cycle(db, sim_settings, probes, thresholds=thresholds)

    [opened] = events_of(db, EventType.HIGH_LATENCY)
    assert opened.details["latency_ms"] == 250.0
    assert opened.details["threshold_ms"] == 100.0
    assert len(events_of(db, EventType.LATENCY_RECOVERED)) == 1


def test_high_latency_is_not_reported_twice(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.45")
    thresholds = MonitoringThresholds(latency_warning_ms=100.0)
    probes = probes_for(scripts={"icmp:192.168.1.45": [slow(300.0)]})

    for _ in range(4):
        cycle(db, sim_settings, probes, thresholds=thresholds)

    assert len(events_of(db, EventType.HIGH_LATENCY)) == 1


def test_packet_loss_event_and_recovery(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.46")
    thresholds = MonitoringThresholds(packet_loss_warning_pct=20.0)
    probes = probes_for(scripts={"icmp:192.168.1.46": [lossy(60.0), healthy(10.0)]})

    cycle(db, sim_settings, probes, thresholds=thresholds)
    cycle(db, sim_settings, probes, thresholds=thresholds)

    [opened] = events_of(db, EventType.PACKET_LOSS_DETECTED)
    assert opened.details["packet_loss_pct"] == 60.0
    assert len(events_of(db, EventType.PACKET_LOSS_RECOVERED)) == 1


def test_tcp_failure_and_recovery_events(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.47")
    add_tcp_target(db, device, port=443)
    thresholds = MonitoringThresholds(failure_threshold=2)
    probes = probes_for(
        scripts={"tcp:192.168.1.47:443": [refused(), refused(), healthy(5.0)]}
    )

    cycle(db, sim_settings, probes, thresholds=thresholds)
    cycle(db, sim_settings, probes, thresholds=thresholds)
    cycle(db, sim_settings, probes, thresholds=thresholds)

    [failed] = events_of(db, EventType.TCP_CHECK_FAILED)
    assert failed.details["probe_type"] == "tcp"
    assert failed.details["port"] == 443
    assert len(events_of(db, EventType.TCP_CHECK_RECOVERED)) == 1


def test_http_failure_event(db: Session, sim_settings: Settings, make_device) -> None:  # noqa: ANN001
    device = make_device("192.168.1.48")
    url = "http://192.168.1.48:8080/health"
    add_http_target(db, device, url)
    thresholds = MonitoringThresholds(failure_threshold=1)
    probes = probes_for(scripts={url: [http_error(503)]})

    cycle(db, sim_settings, probes, thresholds=thresholds)

    [failed] = events_of(db, EventType.HTTP_CHECK_FAILED)
    assert failed.details["status_code"] == 503
    assert failed.details["probe_type"] == "http"


def test_probe_error_does_not_blame_the_device(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    """A broken monitor must not produce DEVICE_UNREACHABLE.

    This is the distinction between "we could not check" and "the check failed",
    and it is the one that decides whether an operator is paged.
    """
    device = make_device("192.168.1.49")

    class BrokenProbe:
        probe_type = ProbeType.ICMP
        simulated = True

        def run(self, target):  # noqa: ANN001, ANN202
            raise RuntimeError("probe exploded")

    for _ in range(5):
        result = cycle(
            db,
            sim_settings,
            {ProbeType.ICMP: BrokenProbe()},
            thresholds=MonitoringThresholds(failure_threshold=1),
        )

    assert result.probes_errored == 1
    assert events_of(db, EventType.DEVICE_UNREACHABLE) == []
    assert open_conditions(db, device.id) == []

    rows = metrics_of(db, device, MetricType.PING_PACKET_LOSS_PCT)
    assert len(rows) == 5, "every attempt is recorded, including the broken ones"
    assert all(row.probe_status is ProbeStatus.ERROR for row in rows)
    assert float(rows[-1].value) == 0.0, "an error must not be recorded as total packet loss"
    assert rows[-1].details["loss_unavailable"] is True


def test_errored_probes_are_excluded_from_availability(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.50")
    cycle(db, sim_settings, probes_for(overrides={"192.168.1.50": healthy(10.0)}))

    db.add(
        Metric(
            device_id=device.id,
            metric_type=MetricType.PING_PACKET_LOSS_PCT,
            value=0.0,
            unit="%",
            probe_status=ProbeStatus.ERROR,
        )
    )
    db.commit()

    summary = device_monitoring_summary(
        db, device, window_seconds=3600, thresholds=MonitoringThresholds()
    )

    icmp = summary["probes"]["icmp"]
    assert icmp["counts"]["error"] == 1
    assert icmp["availability_pct"] == 100.0, "errors are a monitor problem, not downtime"


# ---------------------------------------------------------------------------
# Target resolution and intervals
# ---------------------------------------------------------------------------


def test_implicit_icmp_target_is_derived_not_stored(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.60")

    targets = resolve_targets(db, sim_settings)

    assert len(targets) == 1
    assert targets[0].implicit is True
    assert targets[0].probe_type is ProbeType.ICMP
    assert db.scalars(select(MonitorTarget)).all() == [], "resolution must not write config"


def test_explicit_target_suppresses_the_implicit_one(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.61")
    add_tcp_target(db, device, port=22)

    targets = resolve_targets(db, sim_settings)

    assert [t.probe_type for t in targets] == [ProbeType.TCP]
    assert targets[0].implicit is False


def test_implicit_targets_can_be_switched_off(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.62")
    no_implicit = sim_settings.model_copy(update={"monitor_implicit_icmp": False})

    assert resolve_targets(db, no_implicit) == []


def test_disabled_target_is_not_probed(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.63")
    target = add_tcp_target(db, device)
    target.enabled = False
    db.commit()

    targets = resolve_targets(db, sim_settings)

    # The explicit row exists but is disabled, and a device with any stored row
    # has had its intent expressed: no implicit ICMP is invented for it either.
    assert targets == []


def test_respect_intervals_skips_a_freshly_probed_target(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.64")
    probes = probes_for()

    first = cycle(db, sim_settings, probes, respect_intervals=True)
    second = cycle(db, sim_settings, probes, respect_intervals=True)

    assert first.targets_probed == 1
    assert second.targets_probed == 0
    assert second.targets_skipped == 1


def test_target_is_probed_again_once_its_interval_elapsed(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.65")
    probes = probes_for()
    cycle(db, sim_settings, probes, respect_intervals=True)

    for metric in db.scalars(select(Metric).where(Metric.device_id == device.id)).all():
        metric.recorded_at = utcnow() - timedelta(seconds=sim_settings.monitor_interval_seconds + 5)
    db.commit()

    second = cycle(db, sim_settings, probes, respect_intervals=True)

    assert second.targets_probed == 1


def test_unusable_target_is_skipped_with_a_reason(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.66")
    # TCP with no port cannot be attempted; it must be skipped, not counted.
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.TCP, port=None))
    db.commit()

    result = cycle(db, sim_settings, probes_for())

    assert result.targets_skipped == 1
    assert result.targets_probed == 0
    assert any("port" in error for error in result.errors)


def test_open_condition_counts_match_per_device_checks(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    """The set-based status count must agree with the per-device derivation."""
    first = make_device("192.168.1.81")
    second = make_device("192.168.1.82")
    make_device("192.168.1.83")  # healthy, should not be counted
    probes = probes_for(
        overrides={"192.168.1.81": unreachable(), "192.168.1.82": unreachable()}
    )

    for _ in range(3):
        cycle(db, sim_settings, probes, thresholds=MonitoringThresholds(failure_threshold=3))

    counts = open_condition_counts(db)

    assert counts["DEVICE_UNREACHABLE"] == 2
    assert open_conditions(db, first.id) == ["DEVICE_UNREACHABLE"]
    assert open_conditions(db, second.id) == ["DEVICE_UNREACHABLE"]
    assert counts["HIGH_LATENCY"] == 0


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_upsert_creates_then_updates_a_target(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.70")

    [created] = upsert_targets(
        db,
        [{"device_id": device.id, "probe_type": "tcp", "port": 80}],
        sim_settings,
    )
    db.commit()

    [updated] = upsert_targets(
        db,
        [{"device_id": device.id, "probe_type": "tcp", "port": 8080}],
        sim_settings,
    )
    db.commit()

    assert created.id == updated.id
    assert updated.port == 8080
    assert len(db.scalars(select(MonitorTarget)).all()) == 1


def test_tcp_target_requires_a_port(db: Session, sim_settings: Settings, make_device) -> None:  # noqa: ANN001
    device = make_device("192.168.1.71")

    with pytest.raises(InvalidTargetError, match="require a port"):
        upsert_targets(db, [{"device_id": device.id, "probe_type": "tcp"}], sim_settings)


def test_http_target_requires_an_absolute_url(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.72")

    with pytest.raises(InvalidTargetError, match="http://"):
        upsert_targets(
            db,
            [{"device_id": device.id, "probe_type": "http", "url": "ftp://nope"}],
            sim_settings,
        )


def test_unsupported_probe_type_is_rejected(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.73")

    with pytest.raises(InvalidTargetError, match="not implemented"):
        upsert_targets(db, [{"device_id": device.id, "probe_type": "snmp"}], sim_settings)


def test_interval_below_the_floor_is_rejected(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.74")

    with pytest.raises(InvalidTargetError, match="at least 5"):
        upsert_targets(
            db,
            [{"device_id": device.id, "probe_type": "icmp", "interval_seconds": 1}],
            sim_settings,
        )


def test_target_for_an_unknown_device_is_rejected(
    db: Session, sim_settings: Settings
) -> None:  # noqa: ANN001
    with pytest.raises(InvalidTargetError, match="not found"):
        upsert_targets(db, [{"device_id": uuid.uuid4(), "probe_type": "icmp"}], sim_settings)


def test_live_mode_requires_ip_literal_http_targets(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.75")
    live = sim_settings.model_copy(
        update={"monitoring_mode": "live", "network_cidr": "192.168.1.0/24"}
    )

    with pytest.raises(InvalidTargetError, match="IP literal"):
        upsert_targets(
            db,
            [{"device_id": device.id, "probe_type": "http", "url": "http://router.local/"}],
            live,
        )


def test_target_configs_marks_implicit_entries(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.76")

    configs = target_configs(db, sim_settings)

    assert len(configs) == 1
    assert configs[0]["implicit"] is True
    assert configs[0]["interval_seconds"] == sim_settings.monitor_interval_seconds


def test_monitoring_status_explains_why_it_is_blocked(
    db: Session, settings: Settings
) -> None:  # noqa: ANN001
    status = monitoring_status(db, settings)

    assert status["enabled"] is False
    assert status["mode"] == "disabled"
    assert "MONITORING_MODE" in status["blocker"]


# ---------------------------------------------------------------------------
# Event query scoping
# ---------------------------------------------------------------------------


def test_monitoring_event_query_excludes_discovery_events(
    db: Session, sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.80")
    db.add(
        Event(
            device_id=device.id,
            event_type=EventType.DEVICE_DISCOVERED,
            severity=Severity.INFO,
            message="discovered by ARP",
        )
    )
    db.commit()
    cycle(db, sim_settings, probes_for(overrides={"192.168.1.80": unreachable()}))

    events, total = list_monitoring_events(db, limit=50)

    assert total >= 1
    assert all(event.event_type is not EventType.DEVICE_DISCOVERED for event in events)
    assert any(event.event_type is EventType.MONITORING_CYCLE_COMPLETED for event in events)
