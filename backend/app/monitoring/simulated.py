"""Simulated probes.

These classes exist so the entire monitoring pipeline — scheduling, persistence,
thresholds, events, recovery, API — can be developed and tested without a single
packet leaving the machine. They perform **no** network I/O: `socket`, `urllib`
and `subprocess` are not imported here, and there is no fallback path to a real
probe.

Results are scripted, not random:

* a *script* is a sequence of responses consumed one per execution and then
  repeated (sticky last), which is what makes "fails three times, then recovers"
  expressible;
* an *override* is a constant response, which is what the `simulate` field of the
  manual cycle endpoint uses;
* otherwise a deterministic healthy response is derived from the target address,
  so repeated runs of the same simulation produce the same numbers and a test
  asserting "latency looks plausible" stays stable.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.models.enums import ProbeStatus, ProbeType
from app.monitoring.models import Probe, ProbeOutcome, ProbeTarget


@dataclass(frozen=True, slots=True)
class SimulatedResponse:
    """A scripted probe result."""

    status: ProbeStatus
    latency_ms: float | None = None
    packet_loss_pct: float | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def succeeded(self) -> bool:
        return self.status is ProbeStatus.SUCCESS


def healthy(latency_ms: float = 8.0, *, loss_pct: float = 0.0) -> SimulatedResponse:
    return SimulatedResponse(ProbeStatus.SUCCESS, latency_ms=latency_ms, packet_loss_pct=loss_pct)


def slow(latency_ms: float = 400.0) -> SimulatedResponse:
    """Succeeds, but slowly: used to exercise latency thresholds."""
    return SimulatedResponse(ProbeStatus.SUCCESS, latency_ms=latency_ms, packet_loss_pct=0.0)


def lossy(loss_pct: float = 50.0, latency_ms: float = 20.0) -> SimulatedResponse:
    """Replies eventually, but drops packets: partial loss, not an outage."""
    return SimulatedResponse(ProbeStatus.SUCCESS, latency_ms=latency_ms, packet_loss_pct=loss_pct)


def unreachable() -> SimulatedResponse:
    """Total silence: no reply at all."""
    return SimulatedResponse(ProbeStatus.TIMEOUT, latency_ms=None, packet_loss_pct=100.0)


def refused() -> SimulatedResponse:
    """Actively refused (closed port, connection reset)."""
    return SimulatedResponse(
        ProbeStatus.FAILURE,
        latency_ms=2.0,
        packet_loss_pct=None,
        detail={"error": "connection refused"},
    )


def http_error(status_code: int = 503, latency_ms: float = 12.0) -> SimulatedResponse:
    return SimulatedResponse(
        ProbeStatus.FAILURE,
        latency_ms=latency_ms,
        detail={"status_code": status_code, "http_status": status_code},
    )


def _deterministic_latency(target: ProbeTarget) -> float:
    """A stable, obviously-synthetic latency derived from the address.

    Deterministic on purpose: a random value would make assertions flaky and
    would tempt someone into reading simulated numbers as measurements.
    """
    host = target.host or "0.0.0.0"
    octets = [int(part) for part in host.split(".") if part.isdigit()]
    seed = sum(octets[-2:]) if octets else 0
    return round(4.0 + (seed % 9) * 1.5, 1)


class SimulatedProbeEngine:
    """Shared script store behind the simulated probes."""

    def __init__(
        self,
        *,
        scripts: Mapping[str, Sequence[SimulatedResponse]] | None = None,
        overrides: Mapping[str, SimulatedResponse] | None = None,
    ) -> None:
        self._scripts: dict[str, list[SimulatedResponse]] = {
            key: list(values) for key, values in (scripts or {}).items() if values
        }
        self._overrides: dict[str, SimulatedResponse] = dict(overrides or {})
        self._cursors: dict[str, int] = {}
        self._lock = threading.Lock()

    def _next_scripted(self, key: str) -> SimulatedResponse | None:
        script = self._scripts.get(key)
        if not script:
            return None
        with self._lock:
            index = self._cursors.get(key, 0)
            self._cursors[key] = index + 1
        # Sticky last: after a script is exhausted the final response repeats,
        # so "stays down" needs no infinite script.
        return script[min(index, len(script) - 1)]

    def _lookup(self, target: ProbeTarget) -> SimulatedResponse | None:
        scripted = self._next_scripted(target.key)
        if scripted is not None:
            return scripted
        if target.key in self._overrides:
            return self._overrides[target.key]
        host = target.host
        if host and host in self._overrides:
            return self._overrides[host]
        return None

    def outcome(self, probe_type: ProbeType, target: ProbeTarget) -> ProbeOutcome:
        response = self._lookup(target)
        if response is None:
            latency = _deterministic_latency(target)
            response = SimulatedResponse(
                ProbeStatus.SUCCESS,
                latency_ms=latency,
                packet_loss_pct=0.0,
                detail={"baseline": "deterministic"},
            )

        detail: dict[str, Any] = {
            "simulated": True,
            "probe_type": probe_type.value,
            **response.detail,
        }

        if probe_type is ProbeType.ICMP:
            detail.setdefault("packets_sent", target.packet_count)
            if response.packet_loss_pct is not None:
                lost = round(target.packet_count * response.packet_loss_pct / 100)
                detail.setdefault("packets_received", target.packet_count - lost)
        elif probe_type is ProbeType.TCP:
            detail.setdefault("port", target.port)
        elif probe_type is ProbeType.HTTP:
            detail.setdefault("url", target.url)
            if response.succeeded:
                detail.setdefault("status_code", 200)

        return ProbeOutcome(
            probe_type=probe_type,
            status=response.status,
            latency_ms=response.latency_ms,
            packet_loss_pct=response.packet_loss_pct,
            detail=detail,
            simulated=True,
        )


class SimulatedProbe:
    """A single simulated probe bound to one probe type."""

    simulated = True

    def __init__(self, engine: SimulatedProbeEngine, probe_type: ProbeType) -> None:
        self._engine = engine
        self.probe_type = probe_type

    def run(self, target: ProbeTarget) -> ProbeOutcome:
        return self._engine.outcome(self.probe_type, target)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<SimulatedProbe {self.probe_type.value}>"


class SimulatedProbeSet:
    """Builds one simulated probe per probe type over a shared script store."""

    def __init__(
        self,
        *,
        scripts: Mapping[str, Sequence[SimulatedResponse]] | None = None,
        overrides: Mapping[str, SimulatedResponse] | None = None,
    ) -> None:
        self.engine = SimulatedProbeEngine(scripts=scripts, overrides=overrides)

    def probes(self) -> dict[ProbeType, Probe]:
        return {
            probe_type: SimulatedProbe(self.engine, probe_type)
            for probe_type in (ProbeType.ICMP, ProbeType.TCP, ProbeType.HTTP)
        }

    def probe(self, probe_type: ProbeType) -> Probe:
        return SimulatedProbe(self.engine, probe_type)
