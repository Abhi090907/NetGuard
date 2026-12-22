"""Device- and service-level diagnostic rules.

Every rule is a pure function of `(DeviceEvidence, EvidenceContext)`. Nothing
here reads the clock, the network or the database, so the same evidence always
yields the same finding and a rule can be unit-tested with no fixtures beyond a
hand-built context.

Three constraints run through the whole file:

1. **A failed probe is not a device state.** ICMP silence produces a hypothesis
   with named alternatives, never the fact "offline".
2. **Monitor errors are not device evidence.** `ProbeStatus.ERROR` is excluded
   from every count, and a device with only errors produces an `UNKNOWN` finding
   instead of a failure finding.
3. **Insufficient evidence is stated, not smoothed over.** Below
   `min_observations`, rules return nothing (or an `UNKNOWN` finding) rather than
   generalising from a single sample.
"""

from __future__ import annotations

from datetime import datetime

from app.core.timeutil import as_aware_utc
from app.diagnostics.context import DeviceEvidence, EvidenceContext, ProbeWindow
from app.diagnostics.grouping import device_group_key
from app.diagnostics.types import EvidenceRef, Finding
from app.models import (
    Event,
    EventType,
    EvidenceKind,
    EvidenceStrength,
    FindingCategory,
    IncidentGroup,
    IncidentSeverity,
    Metric,
    MetricType,
    ProbeStatus,
    ProbeType,
    StatementType,
)

#: Stable rule identifiers. Part of the report contract: they appear in stored
#: findings, so renaming one is a breaking change.
RULE_DEVICE_UNREACHABLE = "device_unreachable"
RULE_DEVICE_RECOVERED = "device_recovered"
RULE_SUSTAINED_HIGH_LATENCY = "sustained_high_latency"
RULE_SIGNIFICANT_PACKET_LOSS = "significant_packet_loss"
RULE_INTERMITTENT_CONNECTIVITY = "intermittent_connectivity"
RULE_TCP_CHECK_FAILED = "tcp_check_failed"
RULE_HTTP_CHECK_FAILED = "http_check_failed"
RULE_SERVICE_UNAVAILABLE_DEVICE_UP = "service_unavailable_device_up"
RULE_SERVICE_RESPONSE_DEGRADATION = "service_response_degradation"
RULE_INSUFFICIENT_EVIDENCE = "insufficient_evidence"

#: Rules that may *open* an incident. `device_recovered` is excluded on purpose:
#: a recovery annotates and closes an existing incident, and opening one because
#: something started working again would be noise.
INCIDENT_OPENING_RULES: frozenset[str] = frozenset(
    {
        RULE_DEVICE_UNREACHABLE,
        RULE_SUSTAINED_HIGH_LATENCY,
        RULE_SIGNIFICANT_PACKET_LOSS,
        RULE_INTERMITTENT_CONNECTIVITY,
        RULE_TCP_CHECK_FAILED,
        RULE_HTTP_CHECK_FAILED,
        RULE_SERVICE_UNAVAILABLE_DEVICE_UP,
        RULE_SERVICE_RESPONSE_DEGRADATION,
        "multi_device_shared_outage",
        "gateway_upstream_hypothesis",
    }
)

#: Limitations that apply to every finding derived from probes.
PROBE_LIMITATIONS = (
    "Diagnostics reason only over data already collected; no new probes are run.",
    "Probe failure is evidence about the probe path, not proof of device state.",
)


# ---------------------------------------------------------------------------
# Evidence helpers
# ---------------------------------------------------------------------------


def _probe_label(probe_type: ProbeType) -> str:
    return {"icmp": "ICMP", "tcp": "TCP", "http": "HTTP", "snmp": "SNMP"}[probe_type.value]


def _metric_summary(row: Metric) -> str:
    """Restate a stored measurement in words a human can check."""
    details = row.details or {}
    value = round(float(row.value), 2)

    if row.metric_type is MetricType.PING_PACKET_LOSS_PCT:
        return f"ICMP probe {row.probe_status.value}: packet loss {value}%"
    if row.metric_type is MetricType.PING_LATENCY_MS:
        return f"ICMP reply in {value} ms"
    if row.metric_type is MetricType.TCP_CONNECT_MS:
        port = details.get("port")
        target = f"port {port}" if port is not None else "target port"
        if row.probe_status is ProbeStatus.SUCCESS:
            return f"TCP connect to {target} succeeded in {value} ms"
        error = details.get("error")
        suffix = f" ({error})" if error else ""
        return f"TCP connect to {target} {row.probe_status.value} after {value} ms{suffix}"
    if row.metric_type is MetricType.HTTP_RESPONSE_MS:
        url = details.get("url")
        code = details.get("status_code")
        target = url or "endpoint"
        if row.probe_status is ProbeStatus.SUCCESS:
            return f"HTTP {target} returned {code} in {value} ms"
        error = details.get("error")
        suffix = f" ({error})" if error else ""
        if code is not None:
            # A 503 is evidence in its own right; the status code must survive
            # into the reference, not just the duration.
            return (
                f"HTTP {target} returned {code} after {value} ms "
                f"({row.probe_status.value}){suffix}"
            )
        return f"HTTP {target} {row.probe_status.value} after {value} ms{suffix}"
    return f"{row.metric_type.value} = {value} {row.unit}"


def _metric_ref(row: Metric, entry: DeviceEvidence) -> EvidenceRef:
    details = {k: v for k, v in (row.details or {}).items() if k in
               {"port", "url", "status_code", "error", "timeout_ms", "packets_sent"}}
    details["probe_status"] = row.probe_status.value
    return EvidenceRef(
        kind=EvidenceKind.METRIC,
        observed_at=row.recorded_at,
        summary=_metric_summary(row),
        device_id=entry.device_id,
        device_label=entry.label,
        metric_id=row.id,
        value=float(row.value),
        unit=row.unit,
        details=details,
    )


def _event_ref(event: Event, entry: DeviceEvidence) -> EvidenceRef:
    return EvidenceRef(
        kind=EvidenceKind.EVENT,
        observed_at=event.occurred_at,
        summary=event.message,
        device_id=entry.device_id,
        device_label=entry.label,
        event_id=event.id,
        details={
            "event_type": event.event_type.value,
            # Column default applies on flush, so a transient event has None here.
            "severity": event.severity.value if event.severity else "info",
        },
    )


def _device_ref(entry: DeviceEvidence, observed_at: datetime, summary: str) -> EvidenceRef:
    return EvidenceRef(
        kind=EvidenceKind.DEVICE,
        observed_at=observed_at,
        summary=summary,
        device_id=entry.device_id,
        device_label=entry.label,
        details={
            "ip_address": entry.device.ip_address,
            "mac_address": entry.device.mac_address,
            # Column defaults only materialise on flush; a device that has never
            # been persisted would otherwise raise here.
            "status": entry.device.status.value if entry.device.status else "unknown",
            "is_gateway": entry.device.is_gateway,
        },
    )


def _events_of(entry: DeviceEvidence, *types: EventType) -> list[Event]:
    """Events of the given types, newest first."""
    wanted = set(types)
    return sorted(
        (event for event in entry.events if event.event_type in wanted),
        key=lambda event: event.occurred_at,
        reverse=True,
    )


def _failure_refs(entry: DeviceEvidence, probe_type: ProbeType, cap: int = 5) -> list[EvidenceRef]:
    return [_metric_ref(row, entry) for row in entry.window(probe_type).failure_rows[:cap]]


def _success_refs(entry: DeviceEvidence, probe_type: ProbeType, cap: int = 3) -> list[EvidenceRef]:
    return [_metric_ref(row, entry) for row in entry.window(probe_type).success_rows[:cap]]


def _describe(entry: DeviceEvidence, probe_type: ProbeType) -> str:
    window = entry.window(probe_type)
    label = _probe_label(probe_type)
    return (
        f"{window.successes}/{window.attempts} {label} probes succeeded "
        f"({window.failures} failed, {window.timeouts} timed out, {window.errors} monitor errors)"
    )


def _reachability_active(entry: DeviceEvidence, ctx: EvidenceContext) -> bool:
    """True when the device is unreachable right now.

    Performance rules use this to stand down: 100% packet loss during a total
    outage is a *symptom* of the outage, not a second, separate problem, and
    reporting both would open two incidents for one condition.
    """
    return entry.condition_open(EventType.DEVICE_UNREACHABLE) or (
        entry.trailing_failures.get(ProbeType.ICMP, 0) >= ctx.thresholds.failure_threshold
    )


# ---------------------------------------------------------------------------
# Device-level rules
# ---------------------------------------------------------------------------


def rule_device_unreachable(entry: DeviceEvidence, ctx: EvidenceContext) -> Finding | None:
    """The device stopped answering a check often enough to matter."""
    window = entry.window(ProbeType.ICMP)
    threshold = ctx.thresholds.failure_threshold
    open_condition = entry.condition_open(EventType.DEVICE_UNREACHABLE)
    sustained = entry.trailing_failures.get(ProbeType.ICMP, 0) >= threshold

    if not open_condition and not sustained:
        return None
    if not window.has_device_evidence and not open_condition:
        return None

    evidence: list[EvidenceRef] = [
        _event_ref(event, entry)
        for event in _events_of(entry, EventType.DEVICE_UNREACHABLE)[:3]
    ]
    evidence.extend(_failure_refs(entry, ProbeType.ICMP))

    if not evidence:
        # Condition is open but every supporting row has aged out; the state is
        # still real, so reference the device itself rather than inventing proof.
        evidence.append(
            _device_ref(
                entry,
                ctx.window_end,
                f"{EventType.DEVICE_UNREACHABLE.value} condition is open for {entry.label}",
            )
        )

    if window.availability_pct is not None and window.availability_pct <= 0.0:
        strength = EvidenceStrength.HIGH
    elif open_condition:
        strength = EvidenceStrength.MEDIUM
    else:
        strength = EvidenceStrength.LOW

    observed = (
        f"{_describe(entry, ProbeType.ICMP)}"
        + (
            f"; ICMP availability {window.availability_pct}%"
            if window.availability_pct is not None
            else ""
        )
        + f"; {entry.trailing_failures.get(ProbeType.ICMP, 0)} consecutive failures at window end"
    )

    return Finding(
        rule_id=RULE_DEVICE_UNREACHABLE,
        category=FindingCategory.DEVICE,
        statement_type=StatementType.HYPOTHESIS,
        title=f"{entry.label} appears unreachable",
        observed=observed,
        interpretation=(
            "The ICMP check path from the monitor to this device is failing. That is "
            "consistent with the device being down, but also with the reply being "
            "blocked or dropped before it reaches the monitor."
        ),
        severity=(
            IncidentSeverity.CRITICAL if entry.is_gateway else IncidentSeverity.HIGH
        ),
        evidence_strength=strength,
        alternatives=(
            "The device is powered off or asleep.",
            "A host firewall or network policy drops ICMP while the device is up.",
            "The monitor's own network path (interface, route, upstream link) is broken.",
            "The device changed address and the inventory still points at the old one.",
        ),
        next_checks=(
            "Run a TCP check against a port the device is expected to serve.",
            "Compare the ARP/neighbour table entry for the device's address before and after.",
            "Check whether other devices on the same segment also lost their checks.",
            "Confirm from a second monitoring host to rule out the monitor's path.",
        ),
        limitations=PROBE_LIMITATIONS
        + ("ICMP is commonly filtered; silence alone cannot establish the device is offline.",),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.REACHABILITY),
        evidence=tuple(evidence),
        observation_count=max(window.decided_failures, len(evidence)),
    )


def rule_device_recovered(entry: DeviceEvidence, ctx: EvidenceContext) -> Finding | None:
    """A previously reported outage stopped. This one is a genuine fact."""
    closings = _events_of(entry, EventType.DEVICE_RECOVERED)
    if not closings:
        return None

    newest_close = closings[0]
    openings = _events_of(entry, EventType.DEVICE_UNREACHABLE)
    # A recovery only means something relative to an earlier failure.
    earlier = [
        event
        for event in openings
        if event.occurred_at <= newest_close.occurred_at
    ]
    if not earlier and not entry.condition_open(EventType.DEVICE_UNREACHABLE):
        if not openings:
            return None

    evidence: list[EvidenceRef] = [_event_ref(newest_close, entry)]
    evidence.extend(_success_refs(entry, ProbeType.ICMP))

    details = newest_close.details or {}
    latency = details.get("latency_ms")
    observed = f"{entry.label} answered ICMP again at {newest_close.occurred_at.isoformat()}"
    if latency is not None:
        observed += f" (first reply {round(float(latency), 2)} ms)"

    return Finding(
        rule_id=RULE_DEVICE_RECOVERED,
        category=FindingCategory.DEVICE,
        statement_type=StatementType.OBSERVED_FACT,
        title=f"{entry.label} recovered",
        observed=observed,
        interpretation=None,
        severity=IncidentSeverity.LOW,
        evidence_strength=EvidenceStrength.MEDIUM,
        alternatives=(),
        next_checks=(
            "Confirm the outage did not simply move to another check (TCP/HTTP).",
            "Check whether the device's address changed while it was unreachable.",
        ),
        limitations=(
            "Recovery is defined by this monitor's checks resuming, not by a human "
            "confirming the device's state.",
        ),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.REACHABILITY),
        evidence=tuple(evidence),
        observation_count=len(evidence),
    )


def rule_sustained_high_latency(entry: DeviceEvidence, ctx: EvidenceContext) -> Finding | None:
    if _reachability_active(entry, ctx):
        return None

    window = entry.window(ProbeType.ICMP)
    samples = len(window.latencies)
    if samples < ctx.thresholds.min_observations:
        return None

    median = window.median_latency_ms
    p95 = window.p95_latency_ms
    threshold = ctx.thresholds.latency_warning_ms
    if median is None or p95 is None:
        return None
    if median < threshold and p95 < threshold:
        return None

    sustained = median >= threshold
    evidence = _success_refs(entry, ProbeType.ICMP)
    if not evidence:
        # Statistics without the rows they came from cannot be cited. In practice
        # a window with latency samples always carries those rows; refusing here
        # keeps a hand-built or truncated context from yielding an unciteable claim.
        return None

    if sustained and samples >= ctx.thresholds.min_observations * 3:
        strength = EvidenceStrength.HIGH
    elif sustained:
        strength = EvidenceStrength.MEDIUM
    else:
        strength = EvidenceStrength.LOW

    observed = (
        f"ICMP latency over {samples} successful probes: median {median} ms, "
        f"p95 {p95} ms, max {window.max_latency_ms} ms (threshold {threshold} ms)"
    )

    return Finding(
        rule_id=RULE_SUSTAINED_HIGH_LATENCY,
        category=FindingCategory.DEVICE,
        statement_type=StatementType.OBSERVED_FACT,
        title=(
            f"{entry.label} shows {'sustained' if sustained else 'spiky'} high latency"
        ),
        observed=observed,
        interpretation=(
            "Response times are consistently above the configured threshold, which "
            "usually means queueing or a weak radio link on the path rather than a "
            "total loss of connectivity."
            if sustained
            else "Most replies are within budget but a minority are far above it, "
            "which is characteristic of intermittent contention or retries."
        ),
        severity=IncidentSeverity.MEDIUM if sustained else IncidentSeverity.LOW,
        evidence_strength=strength,
        alternatives=(
            "The link is congested by other traffic at these times.",
            "Wi-Fi interference or weak signal on a wireless segment.",
            "The device itself is busy and slow to answer.",
            "The monitor host is under load, inflating measured round-trip time.",
        ),
        next_checks=(
            "Compare with another device on the same segment at the same timestamps.",
            "Check whether the pattern follows a time of day (backups, streaming).",
            "Measure from a second host to separate path latency from monitor load.",
        ),
        limitations=PROBE_LIMITATIONS
        + ("Latency is measured from the monitor, so it includes the monitor's own path.",),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.PERFORMANCE),
        evidence=tuple(evidence),
        observation_count=samples,
    )


def rule_significant_packet_loss(entry: DeviceEvidence, ctx: EvidenceContext) -> Finding | None:
    # Total loss is the reachability rule's finding; reporting it twice would
    # create two incidents for one outage.
    if _reachability_active(entry, ctx):
        return None

    window = entry.window(ProbeType.ICMP)
    if window.attempts < ctx.thresholds.min_observations:
        return None

    average = window.avg_loss_pct
    if average is None or average < ctx.thresholds.packet_loss_warning_pct:
        return None

    evidence = _failure_refs(entry, ProbeType.ICMP)
    if not evidence:
        evidence = _success_refs(entry, ProbeType.ICMP)
    if not evidence:
        return None

    # Loss that happened entirely *before* a recovery is already explained by
    # the outage: leaving it uncorrected would open a performance incident for a
    # device that is currently healthy. So the claim requires loss in the most
    # recent probes, not just in the window average.
    recent = sorted(
        [*window.failure_rows, *window.success_rows],
        key=lambda row: as_aware_utc(row.recorded_at),
        reverse=True,
    )[: ctx.thresholds.min_observations]
    if recent and all(float(row.value) == 0.0 for row in recent):
        return None

    strength = (
        EvidenceStrength.HIGH
        if average >= 50 and window.attempts >= ctx.thresholds.min_observations * 2
        else EvidenceStrength.MEDIUM
    )

    return Finding(
        rule_id=RULE_SIGNIFICANT_PACKET_LOSS,
        category=FindingCategory.DEVICE,
        statement_type=StatementType.OBSERVED_FACT,
        title=f"{entry.label} is losing packets",
        observed=(
            f"Average packet loss {average}% over {window.attempts} ICMP probes "
            f"(peak {window.max_loss_pct}%; {window.decided_failures} of "
            f"{window.attempts} probes lost packets; threshold "
            f"{ctx.thresholds.packet_loss_warning_pct}%)"
        ),
        interpretation=(
            "A meaningful fraction of packets never completes the round trip, so "
            "connections to this device are likely to be slow or to stall."
        ),
        severity=IncidentSeverity.HIGH if average >= 50 else IncidentSeverity.MEDIUM,
        evidence_strength=strength,
        alternatives=(
            "Wireless interference or a weak signal on the path.",
            "A saturated or half-duplex link somewhere between monitor and device.",
            "ICMP rate limiting applied by the device itself.",
            "The device is entering and leaving a power-saving state.",
        ),
        next_checks=(
            "Check the same device over TCP: does connection time also degrade?",
            "Look for a correlated latency increase in the same window.",
            "Inspect switch port error/discard counters on the path.",
        ),
        limitations=PROBE_LIMITATIONS
        + ("Loss is measured per probe batch, so a single dropped packet may not appear.",),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.PERFORMANCE),
        evidence=tuple(evidence),
        observation_count=window.attempts,
    )


def rule_intermittent_connectivity(
    entry: DeviceEvidence, ctx: EvidenceContext
) -> Finding | None:
    """Alternating healthy/unhealthy, rather than a single steady state."""
    if entry.transitions < ctx.thresholds.flap_threshold:
        return None

    condition_events = sorted(entry.events, key=lambda event: event.occurred_at, reverse=True)
    condition_events = [
        event
        for event in condition_events
        if event.event_type
        in {
            EventType.DEVICE_UNREACHABLE,
            EventType.DEVICE_RECOVERED,
            EventType.TCP_CHECK_FAILED,
            EventType.TCP_CHECK_RECOVERED,
            EventType.HTTP_CHECK_FAILED,
            EventType.HTTP_CHECK_RECOVERED,
        }
    ]
    if not condition_events:
        return None

    evidence = [_event_ref(event, entry) for event in condition_events[:10]]
    strength = (
        EvidenceStrength.HIGH
        if entry.transitions >= ctx.thresholds.flap_threshold * 2
        else EvidenceStrength.MEDIUM
    )

    return Finding(
        rule_id=RULE_INTERMITTENT_CONNECTIVITY,
        category=FindingCategory.DEVICE,
        statement_type=StatementType.HYPOTHESIS,
        title=f"{entry.label} connectivity is intermittent",
        observed=(
            f"{entry.transitions} condition transitions recorded in the window "
            f"(threshold {ctx.thresholds.flap_threshold}); the checks repeatedly "
            f"failed and recovered instead of holding one state."
        ),
        interpretation=(
            "Alternating success and failure points at an unstable path or an "
            "unstable device rather than a device that is simply off."
        ),
        severity=IncidentSeverity.MEDIUM,
        evidence_strength=strength,
        alternatives=(
            "A marginal wireless link that reconnects repeatedly.",
            "The device reboots or cycles its network interface.",
            "Power saving powers the interface down between checks.",
            "The monitoring interval is shorter than the device's tolerance for probing.",
        ),
        next_checks=(
            "Inspect transition timestamps for a regular period (suggesting sleep or reboot).",
            "Check the device's uptime/lease history if it is administrable.",
            "Widen the probe interval and see whether flapping stops.",
        ),
        limitations=PROBE_LIMITATIONS
        + (
            "Transition counts depend on the monitoring interval; a shorter interval "
            "can reveal more flapping for the same physical problem.",
        ),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.INTERMITTENT),
        evidence=tuple(evidence),
        observation_count=entry.transitions,
    )


# ---------------------------------------------------------------------------
# Service-level rules
# ---------------------------------------------------------------------------


def _service_failure_finding(
    entry: DeviceEvidence,
    ctx: EvidenceContext,
    *,
    probe_type: ProbeType,
    rule_id: str,
    open_event: EventType,
    title_noun: str,
    extra_alternatives: tuple[str, ...],
    next_checks: tuple[str, ...],
) -> Finding | None:
    """Shared shape for the TCP and HTTP failure rules.

    The two differ only in vocabulary and follow-up advice, so the counting and
    evidence logic lives once.
    """
    window = entry.window(probe_type)
    threshold = ctx.thresholds.failure_threshold
    open_condition = entry.condition_open(open_event)
    # Failures that happened before a recovery are already explained; the check
    # must still be failing *now* for the finding to stand.
    trailing = entry.trailing_failures.get(probe_type, 0)
    sustained = trailing >= threshold

    if not open_condition and not sustained:
        return None

    evidence: list[EvidenceRef] = [
        _event_ref(event, entry) for event in _events_of(entry, open_event)[:3]
    ]
    evidence.extend(_failure_refs(entry, probe_type))
    if not evidence:
        return None

    timeout_ratio = window.timeouts / window.decided_failures if window.decided_failures else 0.0
    corroborated = open_condition and window.decided_failures >= threshold
    strength = EvidenceStrength.HIGH if corroborated else EvidenceStrength.MEDIUM

    detail = (
        f"{window.successes}/{window.attempts} {_probe_label(probe_type)} attempts succeeded "
        f"({window.failures} refused/failed, {window.timeouts} timed out); "
        f"{trailing} consecutive failures at window end"
    )
    if window.decided_failures and timeout_ratio >= 0.5:
        detail += "; most failures were timeouts, i.e. no response at all"

    return Finding(
        rule_id=rule_id,
        category=FindingCategory.SERVICE,
        statement_type=StatementType.HYPOTHESIS,
        title=f"{entry.label}: {title_noun} check failing",
        observed=detail,
        interpretation=(
            f"The {_probe_label(probe_type)} check consistently fails. That is evidence "
            "about one service or port on the device, which is weaker than evidence "
            "that the whole device is down."
        ),
        severity=IncidentSeverity.HIGH,
        evidence_strength=strength,
        alternatives=(
            "The service or application is stopped while the host is running.",
            f"A host firewall rejects {_probe_label(probe_type)} on that port.",
            "The device is unreachable on every check, not only this one.",
            *extra_alternatives,
        ),
        next_checks=next_checks,
        limitations=PROBE_LIMITATIONS
        + (
            "A closed port and a filtered port look different (refused vs timeout) but "
            "neither identifies the process behind it.",
        ),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.SERVICE),
        evidence=tuple(evidence),
        observation_count=max(window.decided_failures, len(evidence)),
    )


def rule_tcp_check_failed(entry: DeviceEvidence, ctx: EvidenceContext) -> Finding | None:
    return _service_failure_finding(
        entry,
        ctx,
        probe_type=ProbeType.TCP,
        rule_id=RULE_TCP_CHECK_FAILED,
        open_event=EventType.TCP_CHECK_FAILED,
        title_noun="TCP",
        extra_alternatives=(
            "The port is served only on a different interface address.",
            "The service moved to another port.",
        ),
        next_checks=(
            "Try another known-open port on the same device.",
            "Check whether ICMP to the device still succeeds at the same times.",
            "Review the service's logs or process state if the host is administrable.",
        ),
    )


def rule_http_check_failed(entry: DeviceEvidence, ctx: EvidenceContext) -> Finding | None:
    return _service_failure_finding(
        entry,
        ctx,
        probe_type=ProbeType.HTTP,
        rule_id=RULE_HTTP_CHECK_FAILED,
        open_event=EventType.HTTP_CHECK_FAILED,
        title_noun="HTTP",
        extra_alternatives=(
            "The endpoint returns an error status (5xx) while the port is open.",
            "TLS or an authentication redirect is failing.",
            "A reverse proxy in front of the service is unhealthy.",
        ),
        next_checks=(
            "Compare the HTTP status code with the TCP result on the same port.",
            "Fetch the endpoint from another host to confirm it is server-side.",
            "Check certificates/expiry if the failure is TLS-related.",
        ),
    )


def rule_service_unavailable_device_up(
    entry: DeviceEvidence, ctx: EvidenceContext
) -> Finding | None:
    """Scenario C: the service is down while the device demonstrably answers."""
    icmp = entry.window(ProbeType.ICMP)
    if icmp.attempts < ctx.thresholds.min_observations:
        # Without reachability evidence we cannot claim the device is up, so this
        # correlation must stay silent rather than guess.
        return None
    if icmp.availability_pct is None or icmp.availability_pct < 90.0:
        return None

    failing: list[tuple[ProbeType, ProbeWindow]] = [
        (probe_type, entry.window(probe_type))
        for probe_type in (ProbeType.TCP, ProbeType.HTTP)
        # Currently failing, not merely failing somewhere in the window.
        if entry.trailing_failures.get(probe_type, 0) >= ctx.thresholds.failure_threshold
    ]
    if not failing:
        return None

    evidence: list[EvidenceRef] = []
    for probe_type, _window in failing:
        evidence.extend(_failure_refs(entry, probe_type, cap=3))
    evidence.extend(_success_refs(entry, ProbeType.ICMP, cap=3))

    failing_names = ", ".join(_probe_label(probe_type) for probe_type, _ in failing)
    observed = (
        f"{failing_names} checks failing while ICMP succeeded "
        f"{icmp.successes}/{icmp.attempts} times ({icmp.availability_pct}% availability)"
    )

    return Finding(
        rule_id=RULE_SERVICE_UNAVAILABLE_DEVICE_UP,
        category=FindingCategory.SERVICE,
        statement_type=StatementType.HYPOTHESIS,
        title=f"{entry.label}: service unavailable while the device responds",
        observed=observed,
        interpretation=(
            "The device answers at the network layer while one or more services do "
            "not, which points at the service or its host configuration rather than "
            "at connectivity to the device."
        ),
        severity=IncidentSeverity.HIGH,
        evidence_strength=EvidenceStrength.HIGH,
        alternatives=(
            "The specific service is stopped or crashed.",
            "A host firewall allows ICMP but blocks the service port.",
            "The device limits concurrent connections or is rate limiting.",
            "The service depends on something further upstream that is failing.",
        ),
        next_checks=(
            "Attempt a different port on the same device to separate service from host.",
            "Check the service process/container state if the host is administrable.",
            "Compare with another device offering the same service.",
        ),
        limitations=PROBE_LIMITATIONS
        + (
            "Two independent checks agreeing is strong evidence about the checks, not "
            "proof of the cause inside the device.",
        ),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.SERVICE),
        evidence=tuple(evidence),
        observation_count=sum(window.decided_failures for _, window in failing)
        + icmp.successes,
    )


def rule_service_response_degradation(
    entry: DeviceEvidence, ctx: EvidenceContext
) -> Finding | None:
    """Repeated slow responses on a service check that otherwise works."""
    threshold = ctx.thresholds.latency_warning_ms

    slow_types: list[tuple[ProbeType, ProbeWindow]] = []
    for probe_type in (ProbeType.TCP, ProbeType.HTTP):
        window = entry.window(probe_type)
        if len(window.latencies) < ctx.thresholds.min_observations:
            continue
        median = window.median_latency_ms
        if median is not None and median >= threshold:
            slow_types.append((probe_type, window))

    if not slow_types:
        return None

    evidence: list[EvidenceRef] = []
    for probe_type, _window in slow_types:
        evidence.extend(_success_refs(entry, probe_type, cap=3))
    if not evidence:
        return None

    summary = "; ".join(
        f"{_probe_label(probe_type)} median {window.median_latency_ms} ms "
        f"over {len(window.latencies)} samples"
        for probe_type, window in slow_types
    )

    return Finding(
        rule_id=RULE_SERVICE_RESPONSE_DEGRADATION,
        category=FindingCategory.SERVICE,
        statement_type=StatementType.OBSERVED_FACT,
        title=f"{entry.label}: service response times repeatedly above threshold",
        observed=f"{summary} (threshold {threshold} ms)",
        interpretation=(
            "The service answers, but consistently slower than the threshold, which "
            "usually indicates load or a dependency rather than a network outage."
        ),
        severity=IncidentSeverity.MEDIUM,
        evidence_strength=EvidenceStrength.MEDIUM,
        alternatives=(
            "The service is overloaded or queueing requests.",
            "A dependency (database, upstream API) is slow.",
            "The device's link is saturated.",
            "The monitor's own load inflates connect/response time.",
        ),
        next_checks=(
            "Compare response time with the device's ICMP latency in the same window.",
            "Check whether slowness correlates with a time of day or a batch job.",
            "Measure the same endpoint from a second host.",
        ),
        limitations=PROBE_LIMITATIONS
        + ("Only successful probes contribute timings; failures are counted elsewhere.",),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=device_group_key(entry.device_id, IncidentGroup.SERVICE),
        evidence=tuple(evidence),
        observation_count=sum(len(window.latencies) for _, window in slow_types),
    )


# ---------------------------------------------------------------------------
# Honesty rule
# ---------------------------------------------------------------------------


def rule_insufficient_evidence(
    entry: DeviceEvidence, ctx: EvidenceContext
) -> Finding | None:
    """Say "I don't know" explicitly for devices with nothing to reason about."""
    if entry.has_any_evidence():
        return None

    if entry.error_only():
        errors = sum(window.errors for window in entry.probes.values())
        observed = (
            f"{errors} probe executions ended in monitor errors and none in a device "
            f"result, so the device's state is unknown."
        )
        summary = f"{errors} monitor errors, no usable measurements"
        checks = (
            "Check monitor permissions (raw socket/ICMP capability) and probe timeouts.",
            "Check the monitoring logs for the error text at these timestamps.",
        )
    elif entry.probes:
        observed = (
            "Probe executions exist in the window but none produced a device result "
            "(all were monitor errors)."
        )
        summary = "no usable measurements"
        checks = (
            "Verify the monitoring configuration for this device.",
            "Re-run a simulated cycle to confirm the pipeline is healthy.",
        )
    else:
        observed = (
            "No monitoring measurements at all in the window; this device has no "
            "active probe data."
        )
        summary = "no monitoring measurements in window"
        checks = (
            "Confirm the device has an enabled monitoring target.",
            "Confirm the scheduler is running and cycles are completing.",
            "Check that the device has an address that can be probed.",
        )

    return Finding(
        rule_id=RULE_INSUFFICIENT_EVIDENCE,
        category=FindingCategory.DEVICE,
        statement_type=StatementType.UNKNOWN,
        title=f"{entry.label}: insufficient evidence",
        observed=observed,
        interpretation=None,
        severity=IncidentSeverity.INFO,
        evidence_strength=EvidenceStrength.INSUFFICIENT,
        alternatives=(),
        next_checks=checks,
        limitations=(
            "No conclusion is drawn. Monitoring errors describe the monitor, not the device.",
        ),
        device_id=entry.device_id,
        device_label=entry.label,
        group_key=None,
        evidence=(_device_ref(entry, ctx.window_end, summary),),
        observation_count=0,
    )


#: Device-level rules, in the order they appear in a report.
DEVICE_RULES = (
    rule_device_unreachable,
    rule_device_recovered,
    rule_sustained_high_latency,
    rule_significant_packet_loss,
    rule_intermittent_connectivity,
    rule_tcp_check_failed,
    rule_http_check_failed,
    rule_service_unavailable_device_up,
    rule_service_response_degradation,
    rule_insufficient_evidence,
)


def run_device_rules(ctx: EvidenceContext) -> list[Finding]:
    """Run every device rule over every device, in a deterministic order."""
    findings: list[Finding] = []
    for entry in ctx.devices:
        for rule in DEVICE_RULES:
            finding = rule(entry, ctx)
            if finding is not None:
                findings.append(finding)
    return findings


def network_unknown_finding(ctx: EvidenceContext) -> Finding | None:
    """A report with no devices must say so rather than look clean."""
    if ctx.devices:
        return None

    ref = EvidenceRef(
        kind=EvidenceKind.DEVICE,
        observed_at=ctx.window_end,
        summary="no devices in scope",
        details={"scope": "empty"},
    )
    return Finding(
        rule_id=RULE_INSUFFICIENT_EVIDENCE,
        category=FindingCategory.NETWORK,
        statement_type=StatementType.UNKNOWN,
        title="No devices in scope",
        observed="The investigation window contains no devices to analyse.",
        interpretation=None,
        severity=IncidentSeverity.INFO,
        evidence_strength=EvidenceStrength.INSUFFICIENT,
        next_checks=(
            "Run discovery so the inventory is populated.",
            "Widen the scope or the window and investigate again.",
        ),
        limitations=("Nothing can be concluded about a network with no known devices.",),
        device_id=None,
        device_label=None,
        group_key=None,
        evidence=(ref,),
        observation_count=0,
    )


__all__ = [
    "DEVICE_RULES",
    "INCIDENT_OPENING_RULES",
    "RULE_DEVICE_RECOVERED",
    "RULE_DEVICE_UNREACHABLE",
    "RULE_HTTP_CHECK_FAILED",
    "RULE_INSUFFICIENT_EVIDENCE",
    "RULE_INTERMITTENT_CONNECTIVITY",
    "RULE_SERVICE_RESPONSE_DEGRADATION",
    "RULE_SERVICE_UNAVAILABLE_DEVICE_UP",
    "RULE_SIGNIFICANT_PACKET_LOSS",
    "RULE_SUSTAINED_HIGH_LATENCY",
    "RULE_TCP_CHECK_FAILED",
    "network_unknown_finding",
    "run_device_rules",
]
