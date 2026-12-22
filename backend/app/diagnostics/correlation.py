"""Network-level correlation.

Device rules answer "what is wrong with this device". Correlation answers the
harder question: "is this several devices failing for one shared reason?".

The bar for a network-level hypothesis is deliberately high, because it is the
claim most likely to mislead: a shared cause is only suggested when several
devices fail *close together in time*. Devices that have been failing for
different lengths of time are not evidence of one event, and the rules below
refuse to treat them as such.

Nothing here claims the router or the internet connection is broken. The gateway
rule produces a hypothesis with named alternatives, and it explicitly reports the
case where the gateway is *healthy* while others are not — because that is
evidence against an upstream cause, and omitting it would bias the conclusion.
"""

from __future__ import annotations

from datetime import datetime

from app.diagnostics.context import DeviceEvidence, EvidenceContext
from app.diagnostics.grouping import NETWORK_GROUP_KEY
from app.diagnostics.rules import (
    PROBE_LIMITATIONS,
    _event_ref,
    _metric_ref,
)
from app.diagnostics.types import EvidenceRef, Finding
from app.models import (
    EventType,
    EvidenceStrength,
    FindingCategory,
    IncidentSeverity,
    ProbeType,
    StatementType,
)

RULE_MULTI_DEVICE_OUTAGE = "multi_device_shared_outage"
RULE_GATEWAY_HYPOTHESIS = "gateway_upstream_hypothesis"


def _failure_start(entry: DeviceEvidence) -> datetime | None:
    """When this device's current trouble appears to have started."""
    starts = [
        entry.first_failure_at(probe_type)
        for probe_type in entry.probes
        if entry.window(probe_type).decided_failures > 0
    ]
    starts = [start for start in starts if start is not None]
    return min(starts) if starts else None


def _currently_failing(entry: DeviceEvidence, ctx: EvidenceContext) -> bool:
    """A device counts as failing now if a condition is open or failures persist."""
    if entry.condition_open(EventType.DEVICE_UNREACHABLE):
        return True
    threshold = ctx.thresholds.failure_threshold
    return any(
        entry.trailing_failures.get(probe_type, 0) >= threshold
        for probe_type in (ProbeType.ICMP, ProbeType.TCP, ProbeType.HTTP)
    )


def _unreachable_evidence(entry: DeviceEvidence) -> list[EvidenceRef]:
    refs = [
        _event_ref(event, entry)
        for event in entry.events
        if event.event_type is EventType.DEVICE_UNREACHABLE
    ][:1]
    refs.extend(
        _metric_ref(row, entry) for row in entry.window(ProbeType.ICMP).failure_rows[:1]
    )
    return refs


def cluster_failures(
    ctx: EvidenceContext,
) -> list[tuple[DeviceEvidence, datetime]]:
    """Devices failing now, with the start time of their current trouble.

    A cluster is a set of these whose start times fall inside
    `correlation_window_seconds` of each other. Returns the largest such cluster
    found, deterministically: devices are considered in a stable order, and the
    cluster is anchored on the earliest start.
    """
    candidates: list[tuple[DeviceEvidence, datetime]] = []
    for entry in ctx.devices:
        if not _currently_failing(entry, ctx):
            continue
        start = _failure_start(entry)
        if start is None:
            continue
        candidates.append((entry, start))

    if len(candidates) < ctx.thresholds.correlation_min_devices:
        return []

    candidates.sort(key=lambda item: (item[1], item[0].label))

    best: list[tuple[DeviceEvidence, datetime]] = []
    for anchor_index, (_anchor_entry, anchor_start) in enumerate(candidates):
        cluster = [
            (entry, start)
            for entry, start in candidates[anchor_index:]
            if (start - anchor_start).total_seconds()
            <= ctx.thresholds.correlation_window_seconds
        ]
        if len(cluster) > len(best):
            best = cluster

    if len(best) < ctx.thresholds.correlation_min_devices:
        return []
    return best


def rule_multi_device_shared_outage(ctx: EvidenceContext) -> Finding | None:
    """Scenario B: several devices failing at the same time."""
    cluster = cluster_failures(ctx)
    if not cluster:
        return None

    evidence: list[EvidenceRef] = []
    for entry, _start in cluster:
        evidence.extend(_unreachable_evidence(entry))

    labels = ", ".join(entry.label for entry, _ in cluster)
    earliest = min(start for _, start in cluster)
    latest = max(start for _, start in cluster)
    offset = round((latest - earliest).total_seconds(), 1)

    strength = (
        EvidenceStrength.HIGH
        if len(cluster) >= max(3, ctx.thresholds.correlation_min_devices)
        else EvidenceStrength.MEDIUM
    )

    return Finding(
        rule_id=RULE_MULTI_DEVICE_OUTAGE,
        category=FindingCategory.NETWORK,
        statement_type=StatementType.HYPOTHESIS,
        title=f"{len(cluster)} devices failing within {offset:g}s of each other",
        observed=(
            f"{len(cluster)} devices ({labels}) are failing now, with current trouble "
            f"starting between {earliest.isoformat()} and {latest.isoformat()} "
            f"({offset:g}s apart; correlation window "
            f"{ctx.thresholds.correlation_window_seconds}s)."
        ),
        interpretation=(
            "Simultaneous failure of independent devices is more consistent with a "
            "shared dependency (a switch, an access point, a gateway or an upstream "
            "link) than with several unrelated device faults."
        ),
        severity=IncidentSeverity.HIGH,
        evidence_strength=strength,
        alternatives=(
            "A shared network segment, switch or access point failed.",
            "The gateway or the upstream link is down.",
            "The monitor's own host or network path lost connectivity to that segment.",
            "A deliberate network change (VLAN, firewall, power) affected them together.",
        ),
        next_checks=(
            "Check whether the affected devices share a switch, access point or VLAN.",
            "Check the gateway's own reachability at the same timestamps.",
            "Look for a maintenance window or configuration change at that time.",
            "Confirm from a second monitoring host on a different segment.",
        ),
        limitations=PROBE_LIMITATIONS
        + (
            "Correlation is temporal, not topological: NetGuard does not know the "
            "physical path between devices, so a shared cause is inferred from timing "
            "alone.",
        ),
        device_id=None,
        device_label=None,
        group_key=NETWORK_GROUP_KEY,
        evidence=tuple(evidence),
        observation_count=len(cluster),
    )


def rule_gateway_upstream_hypothesis(ctx: EvidenceContext) -> Finding | None:
    """Scenario B follow-up: does the evidence point at the gateway or upstream?

    Only produced when a genuine cluster exists. Reports both directions:

    * gateway also failing -> a gateway/upstream cause is plausible;
    * gateway healthy while others fail -> that is evidence *against* upstream,
      and the finding says so instead of leaving the question open.
    """
    cluster = cluster_failures(ctx)
    if not cluster:
        return None

    gateways = [entry for entry in ctx.devices if entry.is_gateway]
    if not gateways:
        return None

    gateway = gateways[0]
    cluster_ids = {entry.device_id for entry, _ in cluster}
    gateway_in_cluster = gateway.device_id in cluster_ids

    icmp = gateway.window(ProbeType.ICMP)
    gateway_healthy = (
        icmp.attempts >= ctx.thresholds.min_observations
        and (icmp.availability_pct or 0.0) >= 90.0
    )

    evidence: list[EvidenceRef] = []
    if gateway_in_cluster:
        evidence.extend(_unreachable_evidence(gateway))
    else:
        evidence.extend(_metric_ref(row, gateway) for row in icmp.success_rows[:2])
    if not evidence:
        return None

    others = [entry for entry, _ in cluster if entry.device_id != gateway.device_id]

    if gateway_in_cluster:
        observed = (
            f"The gateway ({gateway.label}) is itself failing at the same time as "
            f"{len(others)} other device(s)."
        )
        interpretation = (
            "A failing gateway is consistent with an upstream or gateway-level cause, "
            "but a gateway also stops answering when it is overloaded or when ICMP to "
            "it is filtered."
        )
        alternatives = (
            "The gateway is down, rebooting or overloaded.",
            "The upstream link (WAN) is down while the LAN is intact.",
            "The gateway drops ICMP under load even though it forwards traffic.",
            "The monitor's own path to the gateway is broken.",
        )
        checks = (
            "Check the gateway's WAN status page or logs if administrable.",
            "Check whether internet reachability is also affected.",
            "Ping the gateway from a second host on the same LAN.",
        )
        strength = EvidenceStrength.HIGH
        severity = IncidentSeverity.CRITICAL
    elif gateway_healthy:
        observed = (
            f"The gateway ({gateway.label}) answered {icmp.successes}/{icmp.attempts} "
            f"ICMP probes ({icmp.availability_pct}% availability) while {len(others)} "
            f"other device(s) were failing."
        )
        interpretation = (
            "The gateway answering while other devices fail is evidence against a "
            "gateway or upstream cause. It points instead at something between the "
            "gateway and those devices, or at the devices themselves."
        )
        alternatives = (
            "A downstream switch, access point or segment failed.",
            "Those devices share a power source or a wireless access point.",
            "Those devices genuinely failed independently.",
        )
        checks = (
            "Check the shared infrastructure between gateway and affected devices.",
            "Check whether the affected devices are all on one access point or switch.",
            "Check power/UPS state for the affected area.",
        )
        strength = EvidenceStrength.MEDIUM
        severity = IncidentSeverity.MEDIUM
    else:
        # No usable gateway measurements: say nothing rather than speculate.
        return None

    return Finding(
        rule_id=RULE_GATEWAY_HYPOTHESIS,
        category=FindingCategory.NETWORK,
        statement_type=StatementType.HYPOTHESIS,
        title=(
            "Gateway is part of the failing set"
            if gateway_in_cluster
            else "Gateway is healthy while others fail"
        ),
        observed=observed,
        interpretation=interpretation,
        severity=severity,
        evidence_strength=strength,
        alternatives=alternatives,
        next_checks=checks,
        limitations=PROBE_LIMITATIONS
        + (
            "NetGuard has no view of the gateway's configuration, routing table or WAN "
            "state; this is an inference from reachability alone.",
        ),
        device_id=None if not gateway_in_cluster else gateway.device_id,
        device_label=None if not gateway_in_cluster else gateway.label,
        group_key=NETWORK_GROUP_KEY,
        evidence=tuple(evidence),
        observation_count=len(cluster),
    )


CORRELATION_RULES = (rule_multi_device_shared_outage, rule_gateway_upstream_hypothesis)


def run_correlation_rules(ctx: EvidenceContext) -> list[Finding]:
    findings: list[Finding] = []
    for rule in CORRELATION_RULES:
        finding = rule(ctx)
        if finding is not None:
            findings.append(finding)
    return findings


__all__ = [
    "CORRELATION_RULES",
    "RULE_GATEWAY_HYPOTHESIS",
    "RULE_MULTI_DEVICE_OUTAGE",
    "cluster_failures",
    "rule_gateway_upstream_hypothesis",
    "rule_multi_device_shared_outage",
    "run_correlation_rules",
]
