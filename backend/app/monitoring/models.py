"""Monitoring domain types.

Deliberately independent of SQLAlchemy, HTTP and sockets: a probe returns a
`ProbeOutcome`, and the conversion from outcome to storable measurements happens
here, once, for every probe kind. That keeps "what counts as a measurement"
out of the probes and out of the routes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

from app.models.enums import MetricType, ProbeStatus, ProbeType

#: The metric that carries *one row per probe execution* for each probe kind.
#:
#: Availability and probe counts are derived from this series, so it must be
#: written even when the probe fails. Without a guaranteed row per execution the
#: denominator of an availability percentage would silently shrink exactly when
#: things go wrong.
SPINE_METRIC: dict[ProbeType, MetricType] = {
    ProbeType.ICMP: MetricType.PING_PACKET_LOSS_PCT,
    ProbeType.TCP: MetricType.TCP_CONNECT_MS,
    ProbeType.HTTP: MetricType.HTTP_RESPONSE_MS,
}

METRIC_UNITS: dict[MetricType, str] = {
    MetricType.PING_LATENCY_MS: "ms",
    MetricType.PING_PACKET_LOSS_PCT: "%",
    MetricType.TCP_CONNECT_MS: "ms",
    MetricType.HTTP_RESPONSE_MS: "ms",
    MetricType.SNMP_VALUE: "",
}


@dataclass(frozen=True, slots=True)
class ProbeTarget:
    """One check to perform: what, where, and how patient to be."""

    device_id: uuid.UUID
    probe_type: ProbeType
    ip_address: str | None = None
    port: int | None = None
    url: str | None = None
    timeout_ms: int = 1000
    packet_count: int = 3
    interval_seconds: int | None = None
    target_id: uuid.UUID | None = None
    implicit: bool = False

    @property
    def key(self) -> str:
        """Stable identifier used to script simulated responses.

        HTTP targets are keyed by URL (which already carries its scheme) so the
        same URL used in a scenario matches exactly; the other kinds are prefixed
        because an address alone does not say which check it belongs to.
        """
        if self.probe_type is ProbeType.HTTP:
            return self.url or "http:"
        if self.probe_type is ProbeType.TCP:
            return f"tcp:{self.ip_address}:{self.port}"
        return f"icmp:{self.ip_address}"

    @property
    def host(self) -> str | None:
        """The address this target points at, whatever kind of probe it is.

        HTTP targets carry no `ip_address` (the URL is authoritative), so without
        this an override keyed by IP would silently fail to match HTTP probes.
        """
        if self.ip_address:
            return self.ip_address
        if self.url:
            return urlparse(self.url).hostname
        return None

    @property
    def label(self) -> str:
        """Human-readable description for logs and messages."""
        if self.probe_type is ProbeType.HTTP:
            return f"HTTP {self.url}"
        if self.probe_type is ProbeType.TCP:
            return f"TCP {self.ip_address}:{self.port}"
        return f"ICMP {self.ip_address}"


@dataclass(frozen=True, slots=True)
class ProbeOutcome:
    """The result of one probe execution.

    `latency_ms` is the *observed duration of the attempt*, which is meaningful
    even when the attempt failed (a connection refused in 2 ms is different from
    one that timed out after 1000 ms). ICMP is the exception: a probe that got no
    reply has no round-trip time to report, so it stays None and the packet-loss
    metric carries the evidence instead.
    """

    probe_type: ProbeType
    status: ProbeStatus
    latency_ms: float | None = None
    packet_loss_pct: float | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    simulated: bool = False

    @property
    def succeeded(self) -> bool:
        return self.status is ProbeStatus.SUCCESS


@dataclass(frozen=True, slots=True)
class MetricSample:
    """A single numeric measurement ready to be persisted."""

    metric_type: MetricType
    value: float
    unit: str
    probe_status: ProbeStatus
    details: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Probe(Protocol):
    """A single-target check.

    Implementations must not raise for ordinary failures: a refused connection is
    an outcome, not an exception. They may raise only for programming errors,
    which the cycle treats as an error rather than a device condition.
    """

    probe_type: ProbeType
    simulated: bool

    def run(self, target: ProbeTarget) -> ProbeOutcome: ...


def samples_from_outcome(outcome: ProbeOutcome) -> list[MetricSample]:
    """Turn one probe outcome into the measurements it justifies.

    Rules, per probe kind:

    * **ICMP** always yields packet loss (the spine). Latency is added only when
      something answered, because inventing a round-trip time for silence would
      fabricate a measurement.
    * **TCP** and **HTTP** always yield their duration metric, successful or not.
      The duration of a failed attempt is real evidence.
    """
    details = dict(outcome.detail)

    if outcome.probe_type is ProbeType.ICMP:
        loss = outcome.packet_loss_pct
        if loss is None:
            if outcome.status is ProbeStatus.ERROR:
                # The probe itself broke, so nothing is known about loss.
                # Recording 100% here would blame the device for our bug.
                loss = 0.0
                details = {**details, "loss_unavailable": True}
            else:
                loss = 0.0 if outcome.succeeded else 100.0

        samples = [
            MetricSample(
                metric_type=MetricType.PING_PACKET_LOSS_PCT,
                value=max(0.0, min(100.0, loss)),
                unit=METRIC_UNITS[MetricType.PING_PACKET_LOSS_PCT],
                probe_status=outcome.status,
                details=details,
            )
        ]
        if outcome.latency_ms is not None:
            samples.append(
                MetricSample(
                    metric_type=MetricType.PING_LATENCY_MS,
                    value=max(0.0, outcome.latency_ms),
                    unit=METRIC_UNITS[MetricType.PING_LATENCY_MS],
                    probe_status=outcome.status,
                    details=details,
                )
            )
        return samples

    metric_type = (
        MetricType.TCP_CONNECT_MS
        if outcome.probe_type is ProbeType.TCP
        else MetricType.HTTP_RESPONSE_MS
    )

    # Defensive: a probe that reports no duration still has to produce its spine
    # row, otherwise the availability denominator loses an execution.
    duration = outcome.latency_ms
    if duration is None:
        details = {**details, "duration_unavailable": True}
        duration = 0.0

    return [
        MetricSample(
            metric_type=metric_type,
            value=max(0.0, duration),
            unit=METRIC_UNITS[metric_type],
            probe_status=outcome.status,
            details=details,
        )
    ]
