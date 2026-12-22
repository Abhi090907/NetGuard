"""The evidence corpus an investigation reasons over.

One pass over the database produces an immutable `EvidenceContext`; every rule is
a pure function of it. Two consequences matter:

* **Determinism.** Given the same rows and thresholds, the same findings come out.
  Nothing reads the clock or the network inside a rule.
* **Testability.** A rule can be exercised by building a context directly, with
  no database at all.

Window boundaries: measurements and events are limited to
`[window_start, window_end]`, but *condition state* is not — whether
`DEVICE_UNREACHABLE` is currently open depends on the newest event of the pair
whenever it happened, so that question is answered by
`app.services.monitoring.open_conditions` rather than by the windowed slice.
Truncating state to the window would make a long outage look resolved.

Probe errors are loaded and counted, but never treated as evidence about the
device. `ProbeWindow.attempts` excludes them, exactly as Phase 3's availability
calculation does.

Two separate metric series are read per probe kind: the **spine** (one row per
execution, which carries the status) and the **duration** series. For ICMP these
are different metrics (`ping_packet_loss_pct` and `ping_latency_ms`), so reading
only the spine would make ICMP latency permanently unreportable.
"""

from __future__ import annotations

import statistics
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import as_aware_utc, as_naive_utc, utcnow
from app.diagnostics.thresholds import DiagnosticThresholds
from app.models import (
    CONDITION_EVENT_PAIRS,
    MONITORING_EVENT_TYPES,
    Device,
    Event,
    EventType,
    Metric,
    MetricType,
    ProbeStatus,
    ProbeType,
)
from app.monitoring.models import SPINE_METRIC
from app.services.monitoring import open_conditions

#: Metric that carries one row per probe execution, per probe kind.
SPINE = SPINE_METRIC

#: Metric that carries the duration of a successful probe, per probe kind.
LATENCY_METRIC: dict[ProbeType, MetricType] = {
    ProbeType.ICMP: MetricType.PING_LATENCY_MS,
    ProbeType.TCP: MetricType.TCP_CONNECT_MS,
    ProbeType.HTTP: MetricType.HTTP_RESPONSE_MS,
}

#: Every event type that marks a condition opening or closing.
CONDITION_TYPES: frozenset[EventType] = frozenset(
    {*CONDITION_EVENT_PAIRS.keys(), *CONDITION_EVENT_PAIRS.values()}
)

#: How many raw rows a window keeps for evidence references.
_EVIDENCE_ROW_CAP = 10


def percentile(values: Sequence[float], fraction: float) -> float:
    """Nearest-rank percentile.

    Same definition the monitoring summary uses (nearest-rank rather than
    interpolation), so a p95 in a report and a p95 in `/devices/{id}/monitoring`
    describe the same number. Kept local to the diagnostics package so the engine
    does not depend on the monitoring service module for arithmetic.
    """
    ordered = sorted(values)
    if not ordered:
        raise ValueError("empty sequence")
    index = int(round(fraction * (len(ordered) - 1)))
    return ordered[max(0, min(index, len(ordered) - 1))]


@dataclass(frozen=True, slots=True)
class ProbeWindow:
    """What the probes of one kind observed for one device in the window."""

    probe_type: ProbeType
    successes: int = 0
    failures: int = 0
    timeouts: int = 0
    errors: int = 0
    latencies: tuple[float, ...] = ()
    losses: tuple[float, ...] = ()
    first_at: datetime | None = None
    last_at: datetime | None = None
    #: Newest-first rows kept for evidence references, capped.
    failure_rows: tuple[Metric, ...] = ()
    success_rows: tuple[Metric, ...] = ()

    @property
    def attempts(self) -> int:
        """Executions that say something about the device (errors excluded)."""
        return self.successes + self.failures + self.timeouts

    @property
    def decided_failures(self) -> int:
        return self.failures + self.timeouts

    @property
    def total_executions(self) -> int:
        return self.attempts + self.errors

    @property
    def availability_pct(self) -> float | None:
        """Successful / attempted. `None` when nothing was actually attempted."""
        if self.attempts == 0:
            return None
        return round(self.successes / self.attempts * 100, 1)

    @property
    def failure_ratio(self) -> float:
        return 0.0 if self.attempts == 0 else self.decided_failures / self.attempts

    @property
    def avg_latency_ms(self) -> float | None:
        return round(statistics.fmean(self.latencies), 2) if self.latencies else None

    @property
    def median_latency_ms(self) -> float | None:
        return round(statistics.median(self.latencies), 2) if self.latencies else None

    @property
    def p95_latency_ms(self) -> float | None:
        return round(percentile(self.latencies, 0.95), 2) if self.latencies else None

    @property
    def max_latency_ms(self) -> float | None:
        return round(max(self.latencies), 2) if self.latencies else None

    @property
    def avg_loss_pct(self) -> float | None:
        return round(statistics.fmean(self.losses), 1) if self.losses else None

    @property
    def max_loss_pct(self) -> float | None:
        return round(max(self.losses), 1) if self.losses else None

    @property
    def has_device_evidence(self) -> bool:
        """True when at least one probe said something about the device."""
        return self.attempts > 0


@dataclass(frozen=True, slots=True)
class DeviceEvidence:
    """Everything known about one device inside the window."""

    device: Device
    label: str
    probes: dict[ProbeType, ProbeWindow] = field(default_factory=dict)
    events: tuple[Event, ...] = ()
    conditions: tuple[str, ...] = ()
    #: Consecutive non-success executions at the end of the window, per probe
    #: kind, ignoring monitor errors.
    trailing_failures: dict[ProbeType, int] = field(default_factory=dict)
    #: Number of condition open/close events in the window. Monitoring emits one
    #: per transition only, so this counts genuine flips, not repeated probes.
    transitions: int = 0

    @property
    def device_id(self) -> uuid.UUID:
        return self.device.id

    @property
    def is_gateway(self) -> bool:
        return self.device.is_gateway

    def window(self, probe_type: ProbeType) -> ProbeWindow:
        return self.probes.get(probe_type) or ProbeWindow(probe_type=probe_type)

    def condition_open(self, event_type: EventType) -> bool:
        return event_type.value in self.conditions

    def has_any_evidence(self) -> bool:
        return any(window.has_device_evidence for window in self.probes.values())

    def error_only(self) -> bool:
        """Every execution failed as a *monitor* error, so nothing is known."""
        windows = list(self.probes.values())
        return bool(windows) and all(
            window.attempts == 0 and window.errors > 0 for window in windows
        )

    def first_failure_at(self, probe_type: ProbeType) -> datetime | None:
        rows = self.window(probe_type).failure_rows
        if not rows:
            return None
        return min(as_aware_utc(row.recorded_at) for row in rows)


@dataclass(frozen=True, slots=True)
class EvidenceContext:
    """Immutable snapshot: the sole input to the rule set."""

    window_start: datetime
    window_end: datetime
    thresholds: DiagnosticThresholds
    devices: tuple[DeviceEvidence, ...] = ()
    events: tuple[Event, ...] = ()

    @property
    def device_count(self) -> int:
        return len(self.devices)

    def device(self, device_id: uuid.UUID) -> DeviceEvidence | None:
        return next((entry for entry in self.devices if entry.device_id == device_id), None)

    def labelled(self) -> dict[uuid.UUID, str]:
        return {entry.device_id: entry.label for entry in self.devices}

    def devices_with_evidence(self) -> tuple[DeviceEvidence, ...]:
        return tuple(entry for entry in self.devices if entry.has_any_evidence())

    def events_of(self, event_type: EventType) -> tuple[Event, ...]:
        return tuple(event for event in self.events if event.event_type is event_type)


def _count_transitions(
    events: Iterable[Event], open_type: EventType, close_type: EventType
) -> int:
    """How many times this condition actually changed state.

    Counting *events* would be wrong: two consecutive `DEVICE_UNREACHABLE` events
    are one continuous outage, not a flap. Only a change from open to closed, or
    closed to open, counts — and each condition pair is counted separately so
    that an unrelated latency event cannot manufacture alternation.
    """
    ordered = sorted(
        (event for event in events if event.event_type in (open_type, close_type)),
        key=lambda event: as_aware_utc(event.occurred_at),
    )
    changes = 0
    previous: bool | None = None
    for event in ordered:
        state = event.event_type is open_type
        if previous is not None and state != previous:
            changes += 1
        previous = state
    return changes


def _trailing_failures(rows: Iterable[Metric]) -> int:
    """Count the run of non-success executions at the end of the series.

    `rows` must be newest-first. Monitor errors are skipped rather than counted
    as failures *or* as a reset: an ERROR is silence about the device, so it
    neither proves nor disproves an outage.
    """
    count = 0
    for row in rows:
        if row.probe_status is ProbeStatus.ERROR:
            continue
        if row.probe_status is ProbeStatus.SUCCESS:
            break
        count += 1
    return count


def _build_window(
    probe_type: ProbeType,
    spine_rows: Sequence[Metric],
    duration_rows: Sequence[Metric],
) -> ProbeWindow:
    successes = sum(1 for row in spine_rows if row.probe_status is ProbeStatus.SUCCESS)
    failures = sum(1 for row in spine_rows if row.probe_status is ProbeStatus.FAILURE)
    timeouts = sum(1 for row in spine_rows if row.probe_status is ProbeStatus.TIMEOUT)
    errors = sum(1 for row in spine_rows if row.probe_status is ProbeStatus.ERROR)

    # Durations come from their own series; for TCP/HTTP that is the same metric
    # as the spine, for ICMP it is `ping_latency_ms`.
    latencies = tuple(
        float(row.value)
        for row in duration_rows
        if row.probe_status is ProbeStatus.SUCCESS
    )

    losses: tuple[float, ...] = ()
    if probe_type is ProbeType.ICMP:
        # Error rows say nothing about the device's loss, so they are excluded
        # here exactly as they are excluded from availability.
        losses = tuple(
            float(row.value) for row in spine_rows if row.probe_status is not ProbeStatus.ERROR
        )

    timed = [as_aware_utc(row.recorded_at) for row in spine_rows]
    newest_first = sorted(spine_rows, key=lambda row: as_aware_utc(row.recorded_at), reverse=True)

    return ProbeWindow(
        probe_type=probe_type,
        successes=successes,
        failures=failures,
        timeouts=timeouts,
        errors=errors,
        latencies=latencies,
        losses=losses,
        first_at=min(timed) if timed else None,
        last_at=max(timed) if timed else None,
        failure_rows=tuple(
            row
            for row in newest_first
            if row.probe_status in (ProbeStatus.FAILURE, ProbeStatus.TIMEOUT)
        )[:_EVIDENCE_ROW_CAP],
        success_rows=tuple(
            row for row in newest_first if row.probe_status is ProbeStatus.SUCCESS
        )[:_EVIDENCE_ROW_CAP],
    )


def load_context(
    session: Session,
    thresholds: DiagnosticThresholds,
    *,
    device_ids: Sequence[uuid.UUID] | None = None,
    window_end: datetime | None = None,
) -> EvidenceContext:
    """Load the windowed evidence for the requested devices.

    `device_ids=None` means "the whole inventory". An explicit list is respected
    exactly, including unknown ids: the caller validates them, and silently
    widening the scope would make a scoped report wrong rather than empty.
    """
    current = as_aware_utc(window_end) if window_end is not None else utcnow()
    start = current - timedelta(seconds=thresholds.window_seconds)

    device_query = select(Device).order_by(Device.ip_address, Device.id)
    if device_ids is not None:
        wanted = list(device_ids)
        if not wanted:
            return EvidenceContext(window_start=start, window_end=current, thresholds=thresholds)
        device_query = device_query.where(Device.id.in_(wanted))
    devices = list(session.scalars(device_query).all())

    if not devices:
        return EvidenceContext(window_start=start, window_end=current, thresholds=thresholds)

    scope_ids = [device.id for device in devices]

    metric_rows = session.scalars(
        select(Metric)
        .where(
            Metric.device_id.in_(scope_ids),
            Metric.recorded_at >= as_naive_utc(start),
            Metric.recorded_at <= as_naive_utc(current),
            Metric.metric_type.in_(
                [
                    MetricType.PING_PACKET_LOSS_PCT,
                    MetricType.PING_LATENCY_MS,
                    MetricType.TCP_CONNECT_MS,
                    MetricType.HTTP_RESPONSE_MS,
                ]
            ),
        )
        .order_by(Metric.recorded_at)
    ).all()

    event_rows = session.scalars(
        select(Event)
        .where(
            Event.device_id.in_(scope_ids),
            Event.occurred_at >= as_naive_utc(start),
            Event.occurred_at <= as_naive_utc(current),
            Event.event_type.in_(list(MONITORING_EVENT_TYPES)),
        )
        .order_by(Event.occurred_at, Event.created_at)
    ).all()

    by_device_type: dict[tuple[uuid.UUID, MetricType], list[Metric]] = {}
    for row in metric_rows:
        by_device_type.setdefault((row.device_id, row.metric_type), []).append(row)

    events_by_device: dict[uuid.UUID, list[Event]] = {device_id: [] for device_id in scope_ids}
    for event in event_rows:
        if event.device_id is not None:
            events_by_device[event.device_id].append(event)

    entries: list[DeviceEvidence] = []
    for device in devices:
        probes: dict[ProbeType, ProbeWindow] = {}
        trailing: dict[ProbeType, int] = {}

        for probe_type in (ProbeType.ICMP, ProbeType.TCP, ProbeType.HTTP):
            spine_rows = by_device_type.get((device.id, SPINE[probe_type]), [])
            if not spine_rows:
                # No executions of this kind: leave the probe type absent so
                # "never monitored" stays distinguishable from "monitored and
                # nothing came back".
                continue
            duration_rows = by_device_type.get((device.id, LATENCY_METRIC[probe_type]), [])
            probes[probe_type] = _build_window(probe_type, spine_rows, duration_rows)
            newest_first = sorted(
                spine_rows, key=lambda row: as_aware_utc(row.recorded_at), reverse=True
            )
            trailing[probe_type] = _trailing_failures(newest_first)

        device_events = events_by_device[device.id]
        entries.append(
            DeviceEvidence(
                device=device,
                label=device.display_name,
                probes=probes,
                events=tuple(device_events),
                conditions=tuple(open_conditions(session, device.id)),
                trailing_failures=trailing,
                transitions=sum(
                    _count_transitions(device_events, open_type, close_type)
                    for open_type, close_type in CONDITION_EVENT_PAIRS.items()
                ),
            )
        )

    return EvidenceContext(
        window_start=start,
        window_end=current,
        thresholds=thresholds,
        devices=tuple(entries),
        events=tuple(event_rows),
    )
