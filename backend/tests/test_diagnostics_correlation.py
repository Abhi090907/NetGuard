"""Correlation tests: shared-cause hypotheses across devices.

The properties that matter:

* a shared cause is only suggested when failures genuinely overlap in time;
* the gateway rule reports the *healthy* gateway case too, because that is
  evidence against an upstream cause;
* nothing is claimed when there is no cluster to explain.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from diagnostics_helpers import (
    T0,
    device_evidence,
    make_context,
    make_device,
    make_metric,
    probe_window,
)

from app.diagnostics.correlation import (
    RULE_GATEWAY_HYPOTHESIS,
    RULE_MULTI_DEVICE_OUTAGE,
    cluster_failures,
    rule_gateway_upstream_hypothesis,
    rule_multi_device_shared_outage,
)
from app.diagnostics.engine import investigate
from app.models import (
    EventType,
    EvidenceStrength,
    FindingCategory,
    IncidentSeverity,
    MetricType,
    ProbeStatus,
    ProbeType,
    StatementType,
)


def _failing(
    label: str,
    *,
    started_at,
    is_gateway: bool = False,
    consecutive: int = 5,
    ip: str | None = None,
):  # noqa: ANN202
    """A device that is failing now, with its first failure at `started_at`."""
    device = make_device(label, is_gateway=is_gateway, ip=ip)
    rows = tuple(
        make_metric(
            device,
            MetricType.PING_PACKET_LOSS_PCT,
            100.0,
            ProbeStatus.TIMEOUT,
            at=started_at - timedelta(seconds=index * 30),
            unit="%",
        )
        for index in range(min(consecutive, 4))
    )
    return device_evidence(
        device,
        probes={
            ProbeType.ICMP: probe_window(
                ProbeType.ICMP,
                timeouts=consecutive,
                losses=(100.0,) * consecutive,
                failure_rows=rows,
            )
        },
        conditions=(EventType.DEVICE_UNREACHABLE.value,),
        trailing_failures={ProbeType.ICMP: consecutive},
    )


def _healthy(label: str, *, is_gateway: bool = False):  # noqa: ANN202
    device = make_device(label, is_gateway=is_gateway)
    rows = tuple(make_metric(device, MetricType.PING_LATENCY_MS, 3.0) for _ in range(6))
    return device_evidence(
        device,
        probes={
            ProbeType.ICMP: probe_window(
                ProbeType.ICMP, successes=6, latencies=(3.0,) * 6, success_rows=rows
            )
        },
    )


def test_simultaneous_failures_raise_a_shared_hypothesis() -> None:
    first = _failing("cam-1", started_at=T0 - timedelta(seconds=30))
    second = _failing("cam-2", started_at=T0 - timedelta(seconds=10))
    ctx = make_context(first, second)

    finding = rule_multi_device_shared_outage(ctx)

    assert finding is not None
    assert finding.rule_id == RULE_MULTI_DEVICE_OUTAGE
    assert finding.category is FindingCategory.NETWORK
    assert finding.statement_type is StatementType.HYPOTHESIS
    assert finding.group_key == "network:*:network"
    assert finding.device_id is None
    assert "cam-1" in finding.observed and "cam-2" in finding.observed
    # Evidence must cover both devices, not just the first one examined.
    labels = {ref.device_label for ref in finding.evidence}
    assert labels == {"cam-1", "cam-2"}


def test_failures_far_apart_are_not_correlated() -> None:
    early = _failing("cam-1", started_at=T0 - timedelta(minutes=40))
    late = _failing("cam-2", started_at=T0 - timedelta(seconds=5))
    ctx = make_context(early, late)

    assert cluster_failures(ctx) == []
    assert rule_multi_device_shared_outage(ctx) is None


def test_three_simultaneous_devices_give_high_strength() -> None:
    entries = [
        _failing(f"cam-{index}", started_at=T0 - timedelta(seconds=index * 15))
        for index in range(3)
    ]
    finding = rule_multi_device_shared_outage(make_context(*entries))

    assert finding is not None
    assert finding.evidence_strength is EvidenceStrength.HIGH
    assert finding.severity is IncidentSeverity.HIGH


def test_single_failure_is_not_a_network_incident() -> None:
    only = _failing("cam-1", started_at=T0 - timedelta(seconds=10))
    assert rule_multi_device_shared_outage(make_context(only)) is None


def test_recovered_device_is_not_part_of_a_cluster() -> None:
    """Old failures with a healthy present must not count as currently failing."""
    device = make_device("cam-3")
    rows = tuple(
        make_metric(
            device,
            MetricType.PING_PACKET_LOSS_PCT,
            100.0,
            ProbeStatus.TIMEOUT,
            at=T0 - timedelta(minutes=10),
            unit="%",
        )
        for _ in range(3)
    )
    recovered = device_evidence(
        device,
        probes={
            ProbeType.ICMP: probe_window(
                ProbeType.ICMP,
                successes=6,
                timeouts=3,
                losses=(100.0,) * 3 + (0.0,) * 6,
                failure_rows=rows,
            )
        },
        trailing_failures={ProbeType.ICMP: 0},
    )
    other = _failing("cam-4", started_at=T0 - timedelta(seconds=20))

    assert cluster_failures(make_context(recovered, other)) == []


def test_failing_gateway_supports_an_upstream_hypothesis() -> None:
    gateway = _failing("router", started_at=T0 - timedelta(seconds=25), is_gateway=True)
    other = _failing("cam-1", started_at=T0 - timedelta(seconds=20))
    ctx = make_context(gateway, other)

    finding = rule_gateway_upstream_hypothesis(ctx)

    assert finding is not None
    assert finding.rule_id == RULE_GATEWAY_HYPOTHESIS
    assert finding.severity is IncidentSeverity.CRITICAL
    assert finding.evidence_strength is EvidenceStrength.HIGH
    assert "gateway" in finding.title.lower()
    # It must stay a hypothesis, with the innocent explanation present.
    assert finding.statement_type is StatementType.HYPOTHESIS
    assert any("ICMP" in alternative for alternative in finding.alternatives)


def test_healthy_gateway_is_reported_as_evidence_against_upstream() -> None:
    gateway = _healthy("router", is_gateway=True)
    first = _failing("cam-1", started_at=T0 - timedelta(seconds=30))
    second = _failing("cam-2", started_at=T0 - timedelta(seconds=15))
    ctx = make_context(gateway, first, second)

    finding = rule_gateway_upstream_hypothesis(ctx)

    assert finding is not None
    assert "healthy" in finding.title.lower()
    assert finding.severity is IncidentSeverity.MEDIUM
    assert "against" in (finding.interpretation or "").lower()
    assert finding.device_id is None


def test_gateway_hypothesis_requires_a_cluster() -> None:
    gateway = _failing("router", started_at=T0 - timedelta(seconds=10), is_gateway=True)
    assert rule_gateway_upstream_hypothesis(make_context(gateway)) is None


def test_no_gateway_means_no_gateway_hypothesis() -> None:
    first = _failing("cam-1", started_at=T0 - timedelta(seconds=30))
    second = _failing("cam-2", started_at=T0 - timedelta(seconds=20))
    ctx = make_context(first, second)

    assert rule_gateway_upstream_hypothesis(ctx) is None
    assert rule_multi_device_shared_outage(ctx) is not None


def test_investigation_orders_network_findings_last() -> None:
    gateway = _healthy("router", is_gateway=True)
    first = _failing("cam-1", started_at=T0 - timedelta(seconds=30))
    second = _failing("cam-2", started_at=T0 - timedelta(seconds=15))

    report = investigate(make_context(gateway, first, second))
    categories = [finding.category for finding in report.findings]

    assert FindingCategory.NETWORK in categories
    assert categories == sorted(
        categories, key=lambda category: [
            FindingCategory.DEVICE,
            FindingCategory.SERVICE,
            FindingCategory.NETWORK,
        ].index(category)
    )
    assert report.evidence_strength in (EvidenceStrength.MEDIUM, EvidenceStrength.HIGH)


def test_cluster_selection_is_deterministic() -> None:
    entries = [
        _failing("cam-2", started_at=T0 - timedelta(seconds=20)),
        _failing("cam-1", started_at=T0 - timedelta(seconds=10)),
        _failing("cam-3", started_at=T0 - timedelta(minutes=30)),
    ]
    ctx = make_context(*entries)

    first = [(entry.label, start) for entry, start in cluster_failures(ctx)]
    second = [(entry.label, start) for entry, start in cluster_failures(ctx)]
    assert first == second


@pytest.mark.parametrize("min_devices", [2, 3])
def test_correlation_min_devices_is_configurable(min_devices: int) -> None:
    from app.diagnostics.thresholds import DiagnosticThresholds

    first = _failing("cam-1", started_at=T0 - timedelta(seconds=30))
    second = _failing("cam-2", started_at=T0 - timedelta(seconds=15))
    thresholds = DiagnosticThresholds(correlation_min_devices=min_devices)
    ctx = make_context(first, second, thresholds=thresholds)

    finding = rule_multi_device_shared_outage(ctx)
    if min_devices == 2:
        assert finding is not None
    else:
        assert finding is None
