"""Scheduler tests.

They prove the concurrency claims rather than assuming them: one thread, no
overlap, immediate shutdown, and no background thread left behind when a test app
shuts down.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models import Metric, ProbeType
from app.models.enums import ProbeStatus
from app.monitoring.models import ProbeOutcome
from app.monitoring.scheduler import THREAD_NAME, MonitoringScheduler
from app.monitoring.simulated import SimulatedProbeSet, unreachable


def running_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith(THREAD_NAME)]


@pytest.fixture()
def sim_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"monitoring_mode": "simulated"})


@pytest.fixture()
def factory(engine):  # noqa: ANN001, ANN201
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def build_scheduler(settings: Settings, factory) -> MonitoringScheduler:  # noqa: ANN001
    return MonitoringScheduler(
        settings,
        probes=SimulatedProbeSet().probes(),
        session_factory=factory,
    )


def test_start_refuses_when_monitoring_is_disabled(settings: Settings, factory) -> None:  # noqa: ANN001
    scheduler = MonitoringScheduler(settings, session_factory=factory)

    with pytest.raises(RuntimeError, match="monitoring is disabled"):
        scheduler.start()


def test_start_and_stop_leave_no_thread_behind(sim_settings: Settings, factory) -> None:  # noqa: ANN001
    scheduler = build_scheduler(sim_settings, factory)

    scheduler.start()
    assert scheduler.is_running is True
    assert len(running_threads()) == 1

    assert scheduler.stop(timeout=5.0) is True
    assert scheduler.is_running is False
    assert running_threads() == []


def test_stop_is_safe_without_start(sim_settings: Settings, factory) -> None:  # noqa: ANN001
    scheduler = MonitoringScheduler(sim_settings, session_factory=factory)

    assert scheduler.stop() is True
    assert scheduler.is_running is False


def test_start_is_idempotent(sim_settings: Settings, factory) -> None:  # noqa: ANN001
    scheduler = build_scheduler(sim_settings, factory)

    scheduler.start()
    scheduler.start()
    assert len(running_threads()) == 1

    assert scheduler.stop() is True


def test_state_reports_the_configured_interval(sim_settings: Settings, factory) -> None:  # noqa: ANN001
    tuned = sim_settings.model_copy(update={"monitor_interval_seconds": 7})
    scheduler = build_scheduler(tuned, factory)

    state = scheduler.state()

    assert state["enabled"] is False, "the scheduler is opt-in via configuration"
    assert state["running"] is False
    assert state["interval_seconds"] == 7
    assert state["cycles_completed"] == 0


def test_run_once_persists_measurements(
    sim_settings: Settings, factory, make_device, db: Session
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.120")
    scheduler = build_scheduler(sim_settings, factory)

    result = scheduler.run_once()

    assert result is not None
    assert result.targets_probed == 1
    assert scheduler.state()["cycles_completed"] == 1
    assert scheduler.state()["last_cycle_at"] is not None

    db.expire_all()
    metrics = db.scalars(select(Metric).where(Metric.device_id == device.id)).all()
    assert len(metrics) == 2


def test_overlapping_cycles_are_skipped_not_queued(
    sim_settings: Settings, factory, make_device
) -> None:  # noqa: ANN001
    """A hung probe must delay monitoring, never multiply it."""
    make_device("192.168.1.121")
    started = threading.Event()
    release = threading.Event()

    class BlockingProbe:
        probe_type = ProbeType.ICMP
        simulated = True

        def run(self, target):  # noqa: ANN001, ANN202
            started.set()
            release.wait(5.0)
            return ProbeOutcome(
                probe_type=ProbeType.ICMP, status=ProbeStatus.SUCCESS, latency_ms=1.0
            )

    scheduler = MonitoringScheduler(
        sim_settings,
        probes={ProbeType.ICMP: BlockingProbe()},
        session_factory=factory,
    )

    worker = threading.Thread(target=scheduler.run_once, name="test-blocking-cycle")
    worker.start()
    try:
        assert started.wait(5.0), "the blocking probe never started"

        assert scheduler.run_once() is None, "a second cycle must not start"
        assert scheduler.state()["cycles_skipped"] == 1
    finally:
        release.set()
        worker.join(5.0)

    assert scheduler.state()["cycles_completed"] == 1


def test_probe_exception_is_contained_by_the_cycle(
    sim_settings: Settings, factory, make_device
) -> None:  # noqa: ANN001
    """A probe blowing up must not abort the cycle or the scheduler loop."""
    make_device("192.168.1.122")

    class ExplodingProbe:
        probe_type = ProbeType.ICMP
        simulated = True

        def run(self, target):  # noqa: ANN001, ANN202
            raise RuntimeError("probe crashed")

    scheduler = MonitoringScheduler(
        sim_settings,
        probes={ProbeType.ICMP: ExplodingProbe()},
        session_factory=factory,
    )

    result = scheduler.run_once()

    assert result is not None
    assert result.probes_errored == 1
    assert scheduler.state()["cycles_completed"] == 1


def test_persisted_cycle_failure_updates_state(
    sim_settings: Settings, make_device
) -> None:  # noqa: ANN001
    """A database failure must be visible in the scheduler's state."""
    make_device("192.168.1.123")

    class BrokenFactory:
        def __call__(self):  # noqa: ANN204
            raise RuntimeError("cannot open session")

    scheduler = MonitoringScheduler(sim_settings, probes=SimulatedProbeSet().probes())
    scheduler._session_factory = BrokenFactory()  # noqa: SLF001 - simulating infrastructure loss

    with pytest.raises(RuntimeError):
        scheduler.run_once()

    assert scheduler.state()["cycles_failed"] == 1
    assert scheduler.state()["cycles_completed"] == 0
    assert "cannot open session" in scheduler.state()["last_error"]


def test_simulated_scripts_survive_between_cycles(
    sim_settings: Settings, factory, make_device, db: Session
) -> None:  # noqa: ANN001
    """Probes are built once, so a scenario advances instead of restarting.

    The scheduler honours per-target intervals, so the first cycle's rows are
    backdated to make the second cycle due.
    """
    device = make_device("192.168.1.124")
    probes = SimulatedProbeSet(scripts={"icmp:192.168.1.124": [unreachable()]}).probes()
    scheduler = MonitoringScheduler(sim_settings, probes=probes, session_factory=factory)

    scheduler.run_once()
    stale = datetime.now(UTC) - timedelta(seconds=sim_settings.monitor_interval_seconds + 5)
    db.execute(update(Metric).values(recorded_at=stale))
    db.commit()
    scheduler.run_once()

    db.expire_all()
    statuses = [
        row.probe_status
        for row in db.scalars(
            select(Metric).where(
                Metric.device_id == device.id,
                Metric.metric_type == "ping_packet_loss_pct",
            )
        ).all()
    ]
    assert statuses == [ProbeStatus.TIMEOUT, ProbeStatus.TIMEOUT]


def test_app_does_not_start_a_scheduler_by_default(monitoring_client) -> None:  # noqa: ANN001
    assert monitoring_client.app.state.monitoring_scheduler is None
    assert running_threads() == []


def test_app_starts_and_stops_the_scheduler_when_configured(make_client) -> None:  # noqa: ANN001
    client = make_client(monitoring_mode="simulated", monitoring_scheduler_enabled=True)

    scheduler = client.app.state.monitoring_scheduler
    assert scheduler is not None
    assert scheduler.is_running is True
    assert len(running_threads()) == 1

    assert scheduler.stop(timeout=5.0) is True
    assert scheduler.is_running is False
    assert running_threads() == []
