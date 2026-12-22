"""Rule-level tests: device and service diagnostics.

These assert the *claim discipline* as much as the detection logic:

* a failed ICMP probe is a hypothesis, never the fact "offline";
* monitor errors never become device failures;
* below the observation floor, rules stay silent.
"""

from __future__ import annotations

import pytest
from diagnostics_helpers import (
    T0,
    device_evidence,
    make_context,
    make_device,
    make_metric,
    probe_window,
)

from app.diagnostics.engine import investigate
from app.diagnostics.rules import (
    RULE_DEVICE_RECOVERED,
    RULE_HTTP_CHECK_FAILED,
    RULE_INSUFFICIENT_EVIDENCE,
    RULE_INTERMITTENT_CONNECTIVITY,
    RULE_SERVICE_RESPONSE_DEGRADATION,
    RULE_SERVICE_UNAVAILABLE_DEVICE_UP,
    rule_device_recovered,
    rule_device_unreachable,
    rule_http_check_failed,
    rule_insufficient_evidence,
    rule_intermittent_connectivity,
    rule_service_response_degradation,
    rule_service_unavailable_device_up,
    rule_significant_packet_loss,
    rule_sustained_high_latency,
    rule_tcp_check_failed,
)
from app.diagnostics.thresholds import DiagnosticThresholds
from app.diagnostics.types import Finding
from app.models import (
    EventType,
    EvidenceStrength,
    FindingCategory,
    IncidentGroup,
    IncidentSeverity,
    MetricType,
    ProbeStatus,
    ProbeType,
    StatementType,
)


def _icmp(
    *,
    successes: int = 0,
    failures: int = 0,
    timeouts: int = 0,
    errors: int = 0,
    latencies: tuple[float, ...] = (),
    losses: tuple[float, ...] = (),
    failure_rows: tuple = (),
    success_rows: tuple = (),
):  # noqa: ANN202
    return probe_window(
        ProbeType.ICMP,
        successes=successes,
        failures=failures,
        timeouts=timeouts,
        errors=errors,
        latencies=latencies,
        losses=losses,
        failure_rows=failure_rows,
        success_rows=success_rows,
    )


# ---------------------------------------------------------------------------
# Device unreachable
# ---------------------------------------------------------------------------


def test_unreachable_is_a_hypothesis_not_an_offline_fact() -> None:
    device = make_device("hallway-cam")
    rows = tuple(
        make_metric(
            device,
            MetricType.PING_PACKET_LOSS_PCT,
            100.0,
            ProbeStatus.TIMEOUT,
            unit="%",
            details={"error": "ping timed out"},
        )
        for _ in range(5)
    )
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(
                timeouts=5, losses=(100.0, 100.0, 100.0, 100.0, 100.0), failure_rows=rows
            )
        },
        conditions=(EventType.DEVICE_UNREACHABLE.value,),
        trailing_failures={ProbeType.ICMP: 5},
    )

    finding = rule_device_unreachable(entry, make_context(entry))

    assert finding is not None
    assert finding.statement_type is StatementType.HYPOTHESIS
    assert "offline" not in finding.title.lower()
    assert finding.evidence_strength is EvidenceStrength.HIGH
    assert finding.severity is IncidentSeverity.HIGH
    assert finding.group_key.endswith(IncidentGroup.REACHABILITY.value)
    # The alternatives must include the innocent explanations.
    joined = " ".join(finding.alternatives).lower()
    assert "firewall" in joined
    assert "powered off" in joined
    assert all(ref.observed_at is not None for ref in finding.evidence)


def test_unreachable_gateway_is_critical() -> None:
    device = make_device("router", is_gateway=True)
    entry = device_evidence(
        device,
        probes={ProbeType.ICMP: _icmp(timeouts=4, losses=(100.0,) * 4)},
        conditions=(EventType.DEVICE_UNREACHABLE.value,),
        trailing_failures={ProbeType.ICMP: 4},
    )

    finding = rule_device_unreachable(entry, make_context(entry))

    assert finding is not None
    assert finding.severity is IncidentSeverity.CRITICAL


def test_unreachable_below_threshold_stays_silent() -> None:
    device = make_device("tablet")
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(
                successes=3, timeouts=2, losses=(0.0, 0.0, 0.0, 100.0, 100.0)
            )
        },
        trailing_failures={ProbeType.ICMP: 2},
    )

    assert rule_device_unreachable(entry, make_context(entry)) is None


def test_monitor_errors_are_never_device_failures() -> None:
    """An ERROR means the monitor broke, so no failure rule may fire."""
    device = make_device("printer")
    rows = tuple(
        make_metric(
            device,
            MetricType.PING_PACKET_LOSS_PCT,
            0.0,
            ProbeStatus.ERROR,
            unit="%",
            details={"loss_unavailable": True},
        )
        for _ in range(6)
    )
    entry = device_evidence(
        device,
        probes={ProbeType.ICMP: _icmp(errors=6, failure_rows=(), losses=(0.0,) * 6)},
        trailing_failures={ProbeType.ICMP: 0},
    )
    ctx = make_context(entry)

    assert rule_device_unreachable(entry, ctx) is None
    assert rule_significant_packet_loss(entry, ctx) is None
    assert rule_sustained_high_latency(entry, ctx) is None

    unknown = rule_insufficient_evidence(entry, ctx)
    assert unknown is not None
    assert unknown.statement_type is StatementType.UNKNOWN
    assert unknown.evidence_strength is EvidenceStrength.INSUFFICIENT
    assert unknown.rule_id == RULE_INSUFFICIENT_EVIDENCE
    assert "monitor" in unknown.observed.lower()
    assert rows  # the error rows existed; they were simply not treated as failures


def test_errors_do_not_shrink_availability_denominator() -> None:
    window = _icmp(successes=4, errors=6)
    assert window.attempts == 4
    assert window.total_executions == 10
    assert window.availability_pct == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


def test_recovery_is_an_observed_fact() -> None:
    from diagnostics_helpers import make_event

    device = make_device("desktop")
    recovered = make_event(
        device,
        EventType.DEVICE_RECOVERED,
        at=T0,
        message="desktop recovered: ICMP probe succeeded",
        details={"latency_ms": 3.4},
    )
    outage = make_event(
        device,
        EventType.DEVICE_UNREACHABLE,
        at=T0.replace(hour=11),
        message="desktop failed 3 consecutive ICMP probes",
    )
    entry = device_evidence(
        device,
        probes={ProbeType.ICMP: _icmp(successes=3, latencies=(3.4, 3.1, 9.0))},
        events=(outage, recovered),
    )

    finding = rule_device_recovered(entry, make_context(entry))

    assert finding is not None
    assert finding.statement_type is StatementType.OBSERVED_FACT
    assert finding.rule_id == RULE_DEVICE_RECOVERED
    assert "3.4" in finding.observed


def test_recovery_without_prior_failure_is_not_a_finding() -> None:
    device = make_device("desktop")
    entry = device_evidence(
        device, probes={ProbeType.ICMP: _icmp(successes=3, latencies=(1.0, 1.0, 1.0))}
    )
    assert rule_device_recovered(entry, make_context(entry)) is None


# ---------------------------------------------------------------------------
# Performance
# ---------------------------------------------------------------------------


def test_sustained_latency_is_a_fact_with_high_strength() -> None:
    device = make_device("tv")
    latencies = (400.0, 420.0, 380.0, 410.0, 395.0, 405.0, 399.0, 402.0, 388.0)
    rows = tuple(make_metric(device, MetricType.PING_LATENCY_MS, value) for value in latencies)
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(successes=9, latencies=latencies, success_rows=rows)
        },
    )

    finding = rule_sustained_high_latency(entry, make_context(entry))

    assert finding is not None
    assert finding.statement_type is StatementType.OBSERVED_FACT
    assert finding.evidence_strength is EvidenceStrength.HIGH
    assert "median" in finding.observed
    assert finding.group_key.endswith(IncidentGroup.PERFORMANCE.value)


def test_latency_spikes_without_high_median_are_weaker() -> None:
    device = make_device("tv")
    # Median 20ms is fine; one sample is far above threshold.
    latencies = (20.0, 21.0, 19.0, 22.0, 900.0)
    rows = tuple(make_metric(device, MetricType.PING_LATENCY_MS, value) for value in latencies)
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(successes=5, latencies=latencies, success_rows=rows)
        },
    )

    finding = rule_sustained_high_latency(entry, make_context(entry))

    assert finding is not None
    assert "spiky" in finding.title
    assert finding.evidence_strength is EvidenceStrength.LOW


def test_latency_needs_minimum_samples() -> None:
    device = make_device("tv")
    entry = device_evidence(
        device, probes={ProbeType.ICMP: _icmp(successes=2, latencies=(900.0, 900.0))}
    )
    assert rule_sustained_high_latency(entry, make_context(entry)) is None


def test_packet_loss_above_threshold_is_reported() -> None:
    device = make_device("laptop")
    loss_rows = tuple(
        make_metric(
            device,
            MetricType.PING_PACKET_LOSS_PCT,
            100.0 if index % 2 else 0.0,
            ProbeStatus.TIMEOUT if index % 2 else ProbeStatus.SUCCESS,
            unit="%",
        )
        for index in range(10)
    )
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(
                successes=4,
                timeouts=6,
                losses=(0.0, 100.0, 0.0, 100.0, 0.0, 100.0, 0.0, 100.0, 100.0, 0.0),
                failure_rows=tuple(
                    row for row in loss_rows if row.probe_status is ProbeStatus.TIMEOUT
                ),
            )
        },
    )

    finding = rule_significant_packet_loss(entry, make_context(entry))

    assert finding is not None
    assert finding.statement_type is StatementType.OBSERVED_FACT
    assert "50" in finding.observed  # 5 of 10 probes lost packets
    assert finding.severity is IncidentSeverity.HIGH
    assert finding.evidence, "a statistical claim must cite the rows it came from"


def test_packet_loss_below_threshold_is_silent() -> None:
    device = make_device("laptop")
    entry = device_evidence(
        device,
        probes={ProbeType.ICMP: _icmp(successes=9, timeouts=1, losses=(0.0,) * 9 + (100.0,))},
    )
    assert rule_significant_packet_loss(entry, make_context(entry)) is None


def test_intermittent_connectivity_from_transitions() -> None:
    from diagnostics_helpers import make_event

    device = make_device("doorbell")
    events = tuple(
        make_event(
            device,
            EventType.DEVICE_UNREACHABLE if index % 2 == 0 else EventType.DEVICE_RECOVERED,
            at=T0.replace(minute=index * 5),
        )
        for index in range(5)
    )
    entry = device_evidence(
        device,
        probes={ProbeType.ICMP: _icmp(successes=6, timeouts=4, losses=(100.0,) * 4 + (0.0,) * 6)},
        events=events,
        transitions=len(events),
    )

    finding = rule_intermittent_connectivity(entry, make_context(entry))

    assert finding is not None
    assert finding.statement_type is StatementType.HYPOTHESIS
    assert finding.rule_id == RULE_INTERMITTENT_CONNECTIVITY
    assert finding.group_key.endswith(IncidentGroup.INTERMITTENT.value)
    assert "5" in finding.observed
    assert len(finding.evidence) == len(events)


def test_intermittent_requires_threshold_transitions() -> None:
    device = make_device("doorbell")
    entry = device_evidence(
        device, probes={ProbeType.ICMP: _icmp(successes=3)}, transitions=2
    )
    assert rule_intermittent_connectivity(entry, make_context(entry)) is None


# ---------------------------------------------------------------------------
# Service-level
# ---------------------------------------------------------------------------


def test_tcp_failures_are_service_scoped() -> None:
    device = make_device("nas")
    rows = tuple(
        make_metric(
            device,
            MetricType.TCP_CONNECT_MS,
            1000.0,
            ProbeStatus.TIMEOUT,
            details={"port": 445, "timeout_ms": 1000},
        )
        for _ in range(4)
    )
    entry = device_evidence(
        device,
        probes={
            ProbeType.TCP: probe_window(
                ProbeType.TCP, timeouts=4, failure_rows=rows
            )
        },
        conditions=(EventType.TCP_CHECK_FAILED.value,),
    )

    finding = rule_tcp_check_failed(entry, make_context(entry))

    assert finding is not None
    assert finding.category is FindingCategory.SERVICE
    assert finding.group_key.endswith(IncidentGroup.SERVICE.value)
    assert "445" in finding.evidence[0].summary
    assert "timed out" in finding.observed.lower()


def test_http_failures_report_status_code() -> None:
    device = make_device("hub")
    rows = tuple(
        make_metric(
            device,
            MetricType.HTTP_RESPONSE_MS,
            240.0,
            ProbeStatus.FAILURE,
            details={"url": "http://192.168.1.9/health", "status_code": 503},
        )
        for _ in range(3)
    )
    entry = device_evidence(
        device,
        probes={ProbeType.HTTP: probe_window(ProbeType.HTTP, failures=3, failure_rows=rows)},
        trailing_failures={ProbeType.HTTP: 3},
    )

    finding = rule_http_check_failed(entry, make_context(entry))

    assert finding is not None
    assert finding.rule_id == RULE_HTTP_CHECK_FAILED
    assert "503" in finding.evidence[0].summary


def test_recovered_service_failures_do_not_keep_firing() -> None:
    """Failures already followed by successes are history, not a live problem."""
    device = make_device("hub")
    rows = tuple(
        make_metric(
            device,
            MetricType.HTTP_RESPONSE_MS,
            240.0,
            ProbeStatus.FAILURE,
            details={"url": "http://192.168.1.9/health", "status_code": 503},
        )
        for _ in range(3)
    )
    entry = device_evidence(
        device,
        probes={
            ProbeType.HTTP: probe_window(
                ProbeType.HTTP, successes=4, failures=3, failure_rows=rows
            )
        },
        trailing_failures={ProbeType.HTTP: 0},
    )

    assert rule_http_check_failed(entry, make_context(entry)) is None
    assert rule_service_unavailable_device_up(entry, make_context(entry)) is None


def test_service_failure_needs_threshold_or_open_condition() -> None:
    device = make_device("hub")
    entry = device_evidence(
        device, probes={ProbeType.TCP: probe_window(ProbeType.TCP, failures=1)}
    )
    assert rule_tcp_check_failed(entry, make_context(entry)) is None


def test_service_unavailable_while_device_answers() -> None:
    """Scenario C: ICMP healthy, TCP and HTTP failing."""
    device = make_device("appliance")
    tcp_rows = tuple(
        make_metric(device, MetricType.TCP_CONNECT_MS, 5.0, ProbeStatus.FAILURE,
                    details={"port": 80, "error": "connection refused"})
        for _ in range(3)
    )
    http_rows = tuple(
        make_metric(device, MetricType.HTTP_RESPONSE_MS, 300.0, ProbeStatus.FAILURE,
                    details={"url": "http://192.168.1.10/", "status_code": 502})
        for _ in range(3)
    )
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(successes=10, latencies=(2.0,) * 10),
            ProbeType.TCP: probe_window(ProbeType.TCP, failures=3, failure_rows=tcp_rows),
            ProbeType.HTTP: probe_window(ProbeType.HTTP, failures=3, failure_rows=http_rows),
        },
        trailing_failures={ProbeType.TCP: 3, ProbeType.HTTP: 3},
    )

    finding = rule_service_unavailable_device_up(entry, make_context(entry))

    assert finding is not None
    assert finding.rule_id == RULE_SERVICE_UNAVAILABLE_DEVICE_UP
    assert finding.evidence_strength is EvidenceStrength.HIGH
    assert "ICMP" in finding.observed
    assert finding.statement_type is StatementType.HYPOTHESIS


def test_service_unavailable_requires_reachability_evidence() -> None:
    """Without ICMP data we cannot claim the device is up, so we stay silent."""
    device = make_device("appliance")
    entry = device_evidence(
        device,
        probes={ProbeType.TCP: probe_window(ProbeType.TCP, failures=5)},
        trailing_failures={ProbeType.TCP: 5},
    )
    assert rule_service_unavailable_device_up(entry, make_context(entry)) is None


def test_service_unavailable_requires_device_actually_up() -> None:
    device = make_device("appliance")
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(successes=1, timeouts=9, losses=(100.0,) * 9 + (0.0,)),
            ProbeType.TCP: probe_window(ProbeType.TCP, failures=5),
        },
        trailing_failures={ProbeType.TCP: 5},
    )
    assert rule_service_unavailable_device_up(entry, make_context(entry)) is None


def test_service_response_degradation() -> None:
    device = make_device("api")
    latencies = (500.0, 480.0, 520.0, 510.0, 495.0, 505.0)
    rows = tuple(make_metric(device, MetricType.HTTP_RESPONSE_MS, value) for value in latencies)
    entry = device_evidence(
        device,
        probes={
            ProbeType.HTTP: probe_window(
                ProbeType.HTTP, successes=6, latencies=latencies, success_rows=rows
            )
        },
    )

    finding = rule_service_response_degradation(entry, make_context(entry))

    assert finding is not None
    assert finding.rule_id == RULE_SERVICE_RESPONSE_DEGRADATION
    assert finding.statement_type is StatementType.OBSERVED_FACT


# ---------------------------------------------------------------------------
# Insufficient evidence and finding invariants
# ---------------------------------------------------------------------------


def test_no_measurements_yields_unknown_not_healthy() -> None:
    device = make_device("mystery")
    entry = device_evidence(device, probes={})

    finding = rule_insufficient_evidence(entry, make_context(entry))

    assert finding is not None
    assert finding.statement_type is StatementType.UNKNOWN
    assert finding.evidence_strength is EvidenceStrength.INSUFFICIENT
    assert finding.group_key is None
    assert finding.is_actionable is False
    assert "no monitoring measurements" in finding.observed.lower()


def test_unknown_finding_cannot_claim_evidence_strength() -> None:
    from app.diagnostics.types import EvidenceRef
    from app.models import EvidenceKind

    ref = EvidenceRef(kind=EvidenceKind.DEVICE, observed_at=T0, summary="x")
    with pytest.raises(ValueError, match="UNKNOWN"):
        Finding(
            rule_id="bad",
            category=FindingCategory.DEVICE,
            statement_type=StatementType.UNKNOWN,
            title="bad",
            observed="bad",
            severity=IncidentSeverity.INFO,
            evidence_strength=EvidenceStrength.HIGH,
            evidence=(ref,),
        )


def test_finding_requires_evidence() -> None:
    with pytest.raises(ValueError, match="no evidence"):
        Finding(
            rule_id="empty",
            category=FindingCategory.DEVICE,
            statement_type=StatementType.OBSERVED_FACT,
            title="empty",
            observed="empty",
            severity=IncidentSeverity.INFO,
            evidence_strength=EvidenceStrength.LOW,
        )


def test_custom_thresholds_are_respected() -> None:
    device = make_device("laptop")
    rows = tuple(
        make_metric(
            device, MetricType.PING_PACKET_LOSS_PCT, 100.0, ProbeStatus.TIMEOUT, unit="%"
        )
        for _ in range(6)
    )
    entry = device_evidence(
        device,
        probes={
            ProbeType.ICMP: _icmp(
                successes=4,
                timeouts=6,
                losses=(0.0,) * 4 + (100.0,) * 6,
                failure_rows=rows,
            )
        },
    )
    strict = DiagnosticThresholds(packet_loss_warning_pct=10.0)
    lenient = DiagnosticThresholds(packet_loss_warning_pct=90.0)

    assert rule_significant_packet_loss(entry, make_context(entry, thresholds=strict)) is not None
    assert rule_significant_packet_loss(entry, make_context(entry, thresholds=lenient)) is None


def test_investigation_is_deterministic() -> None:
    device = make_device("laptop")
    entry = device_evidence(
        device,
        probes={ProbeType.ICMP: _icmp(successes=4, timeouts=6, losses=(0.0,) * 4 + (100.0,) * 6)},
        trailing_failures={ProbeType.ICMP: 6},
    )
    ctx = make_context(entry)

    first = investigate(ctx)
    second = investigate(ctx)

    assert [(f.rule_id, f.title, f.evidence_strength) for f in first.findings] == [
        (f.rule_id, f.title, f.evidence_strength) for f in second.findings
    ]
    assert first.summary == second.summary
