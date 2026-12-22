"""Probe-level tests: simulation, metric derivation and the safety gates.

None of these touch a network. The live probes are exercised only through their
authorisation check, which raises before any socket, subprocess or request is
created.
"""

from __future__ import annotations

import inspect
import ipaddress
import uuid

import pytest

from app.core.config import Settings
from app.models.enums import MetricType, ProbeStatus, ProbeType
from app.monitoring import simulated as simulated_module
from app.monitoring.errors import (
    MonitoringDisabledError,
    UnauthorisedTargetError,
)
from app.monitoring.factory import build_probes
from app.monitoring.models import ProbeTarget, samples_from_outcome
from app.monitoring.probes import HttpProbe, IcmpProbe, TcpProbe
from app.monitoring.simulated import (
    SimulatedProbeSet,
    healthy,
    http_error,
    lossy,
    refused,
    slow,
    unreachable,
)

DEVICE_ID = uuid.uuid4()


def icmp_target(ip: str = "192.168.1.20", **kwargs) -> ProbeTarget:  # noqa: ANN003
    return ProbeTarget(
        device_id=DEVICE_ID, probe_type=ProbeType.ICMP, ip_address=ip, packet_count=3, **kwargs
    )


def tcp_target(port: int = 443, ip: str = "192.168.1.20") -> ProbeTarget:
    return ProbeTarget(
        device_id=DEVICE_ID, probe_type=ProbeType.TCP, ip_address=ip, port=port
    )


def http_target(url: str = "http://192.168.1.20:8080/health") -> ProbeTarget:
    return ProbeTarget(device_id=DEVICE_ID, probe_type=ProbeType.HTTP, url=url)


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


def test_simulated_icmp_success() -> None:
    probe = SimulatedProbeSet(overrides={"192.168.1.20": healthy(12.5)}).probe(ProbeType.ICMP)

    outcome = probe.run(icmp_target())

    assert outcome.status is ProbeStatus.SUCCESS
    assert outcome.succeeded is True
    assert outcome.latency_ms == 12.5
    assert outcome.simulated is True
    assert outcome.detail["packets_received"] == 3


def test_simulated_icmp_failure() -> None:
    probe = SimulatedProbeSet(overrides={"192.168.1.20": unreachable()}).probe(ProbeType.ICMP)

    outcome = probe.run(icmp_target())

    assert outcome.status is ProbeStatus.TIMEOUT
    assert outcome.succeeded is False
    assert outcome.packet_loss_pct == 100.0
    # Silence has no round-trip time; inventing one would be a fabricated measurement.
    assert outcome.latency_ms is None
    assert outcome.detail["packets_received"] == 0


def test_scripted_sequence_is_sticky_on_the_last_response() -> None:
    """A scenario must stay in its final state, or "still down" tests flap."""
    probes = SimulatedProbeSet(
        scripts={"icmp:192.168.1.20": [healthy(10.0), unreachable()]}
    ).probe(ProbeType.ICMP)

    first = probes.run(icmp_target())
    second = probes.run(icmp_target())
    third = probes.run(icmp_target())

    assert [first.status, second.status, third.status] == [
        ProbeStatus.SUCCESS,
        ProbeStatus.TIMEOUT,
        ProbeStatus.TIMEOUT,
    ]


def test_default_simulation_is_deterministic() -> None:
    a = SimulatedProbeSet().probe(ProbeType.ICMP).run(icmp_target())
    b = SimulatedProbeSet().probe(ProbeType.ICMP).run(icmp_target())

    assert a.latency_ms == b.latency_ms
    assert a.detail["simulated"] is True


def test_simulated_http_failure_carries_status_code() -> None:
    probe = SimulatedProbeSet(
        overrides={"http://192.168.1.20:8080/health": http_error(503)}
    ).probe(ProbeType.HTTP)

    outcome = probe.run(http_target())

    assert outcome.status is ProbeStatus.FAILURE
    assert outcome.detail["status_code"] == 503


def test_simulated_module_cannot_touch_the_network() -> None:
    """Structural guarantee: the simulation has no transport imports at all.

    This is the test that stops someone from "helpfully" adding a real probe
    fallback to the simulated path.
    """
    source = inspect.getsource(simulated_module)

    for forbidden in ("import socket", "import urllib", "import subprocess", "import http"):
        assert forbidden not in source


def test_ip_override_reaches_http_probes() -> None:
    """Regression: an IP-keyed scenario must apply to HTTP probes too.

    HTTP targets carry their address inside the URL rather than in `ip_address`,
    so the override lookup used to fall through to the healthy default and the
    requested scenario was silently ignored.
    """
    probe = SimulatedProbeSet(overrides={"192.168.1.20": unreachable()}).probe(ProbeType.HTTP)

    outcome = probe.run(http_target())

    assert outcome.status is ProbeStatus.TIMEOUT


# ---------------------------------------------------------------------------
# Outcome -> measurement derivation
# ---------------------------------------------------------------------------


def test_icmp_success_emits_loss_and_latency() -> None:
    outcome = SimulatedProbeSet(overrides={"192.168.1.20": healthy(9.0)}).probe(
        ProbeType.ICMP
    ).run(icmp_target())

    samples = samples_from_outcome(outcome)

    by_type = {sample.metric_type: sample for sample in samples}
    assert by_type[MetricType.PING_PACKET_LOSS_PCT].value == 0.0
    assert by_type[MetricType.PING_LATENCY_MS].value == 9.0
    assert by_type[MetricType.PING_LATENCY_MS].unit == "ms"
    assert all(sample.probe_status is ProbeStatus.SUCCESS for sample in samples)


def test_icmp_failure_emits_loss_only() -> None:
    outcome = SimulatedProbeSet(overrides={"192.168.1.20": unreachable()}).probe(
        ProbeType.ICMP
    ).run(icmp_target())

    samples = samples_from_outcome(outcome)

    assert len(samples) == 1
    assert samples[0].metric_type is MetricType.PING_PACKET_LOSS_PCT
    assert samples[0].value == 100.0
    assert samples[0].probe_status is ProbeStatus.TIMEOUT


def test_partial_loss_is_recorded_as_success_with_loss() -> None:
    outcome = SimulatedProbeSet(overrides={"192.168.1.20": lossy(33.0)}).probe(
        ProbeType.ICMP
    ).run(icmp_target())

    samples = samples_from_outcome(outcome)
    loss = next(s for s in samples if s.metric_type is MetricType.PING_PACKET_LOSS_PCT)

    # Some packets arrived: the probe succeeded, and loss is the evidence.
    assert loss.probe_status is ProbeStatus.SUCCESS
    assert loss.value == 33.0


def test_tcp_failure_still_records_attempt_duration() -> None:
    outcome = SimulatedProbeSet(overrides={"192.168.1.20": refused()}).probe(
        ProbeType.TCP
    ).run(tcp_target())

    samples = samples_from_outcome(outcome)

    assert len(samples) == 1
    assert samples[0].metric_type is MetricType.TCP_CONNECT_MS
    assert samples[0].probe_status is ProbeStatus.FAILURE
    assert samples[0].value == 2.0


def test_loss_is_clamped_into_a_percentage() -> None:
    from app.monitoring.models import ProbeOutcome

    outcome = ProbeOutcome(
        probe_type=ProbeType.ICMP, status=ProbeStatus.SUCCESS, packet_loss_pct=140.0
    )

    samples = samples_from_outcome(outcome)

    assert samples[0].value == 100.0


# ---------------------------------------------------------------------------
# Factory and authorisation
# ---------------------------------------------------------------------------


def test_factory_refuses_when_monitoring_is_disabled(settings: Settings) -> None:
    with pytest.raises(MonitoringDisabledError):
        build_probes(settings)


def test_factory_returns_only_simulated_probes(settings: Settings) -> None:
    simulated = settings.model_copy(update={"monitoring_mode": "simulated"})

    probes = build_probes(simulated)

    assert set(probes) == {ProbeType.ICMP, ProbeType.TCP, ProbeType.HTTP}
    assert all(probe.simulated for probe in probes.values())


def test_factory_refuses_live_mode_without_an_authorised_network(settings: Settings) -> None:
    live = settings.model_copy(update={"monitoring_mode": "live", "network_cidr": ""})

    with pytest.raises(MonitoringDisabledError):
        build_probes(live)


def test_live_icmp_probe_refuses_a_target_outside_the_authorised_network() -> None:
    probe = IcmpProbe(ipaddress.IPv4Network("192.168.1.0/24"))

    with pytest.raises(UnauthorisedTargetError):
        probe.run(icmp_target("10.0.0.5"))


def test_live_tcp_probe_refuses_a_target_outside_the_authorised_network() -> None:
    probe = TcpProbe(ipaddress.IPv4Network("192.168.1.0/24"))

    with pytest.raises(UnauthorisedTargetError):
        probe.run(tcp_target(443, ip="8.8.8.8"))


def test_live_http_probe_refuses_a_hostname() -> None:
    """A DNS name could resolve outside the authorised range, so it is refused.

    This raises during authorisation, before any request is built.
    """
    probe = HttpProbe(ipaddress.IPv4Network("192.168.1.0/24"))

    with pytest.raises(UnauthorisedTargetError):
        probe.run(http_target("http://example.com/health"))


def test_live_probe_refuses_a_missing_address() -> None:
    probe = TcpProbe(ipaddress.IPv4Network("192.168.1.0/24"))
    target = ProbeTarget(device_id=DEVICE_ID, probe_type=ProbeType.TCP, ip_address=None, port=80)

    with pytest.raises(UnauthorisedTargetError):
        probe.run(target)


def test_live_probes_are_marked_not_simulated() -> None:
    probes = build_probes(
        Settings(
            _env_file=None,
            app_env="test",
            database_url="sqlite://",
            monitoring_mode="live",
            network_cidr="192.168.1.0/24",
        )
    )

    assert all(probe.simulated is False for probe in probes.values())


def test_slow_response_is_not_a_failure() -> None:
    outcome = SimulatedProbeSet(overrides={"192.168.1.20": slow(500.0)}).probe(
        ProbeType.ICMP
    ).run(icmp_target())

    assert outcome.status is ProbeStatus.SUCCESS
    assert outcome.latency_ms == 500.0
