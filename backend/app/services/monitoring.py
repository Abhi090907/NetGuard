"""Monitoring service.

Owns three things and nothing else:

1. **Target resolution** — which devices to probe, and with what settings.
2. **The cycle** — probe, persist measurements, evaluate thresholds, emit events.
3. **Read models** — metrics, availability statistics, conditions, configuration.

Two invariants are worth stating because everything else follows from them:

* Monitoring never mutates `devices`. Inventory records what discovery observed;
  monitoring records what probes measured. Merging them would destroy the ability
  to say "ARP saw it, ICMP did not answer" — the exact distinction this project
  exists to preserve.
* A probe that *errored* is not a device that failed. `ERROR` means the monitor
  itself could not complete the check, so it is excluded from availability and
  never opens a device condition.
"""

from __future__ import annotations

import statistics
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.timeutil import as_aware_utc, as_naive_utc, utcnow
from app.models import (
    CONDITION_EVENT_PAIRS,
    MONITORING_EVENT_TYPES,
    SUPPORTED_PROBE_TYPES,
    Device,
    Event,
    EventType,
    Metric,
    MetricType,
    MonitorTarget,
    ObservationSource,
    ProbeStatus,
    ProbeType,
    Severity,
)
from app.monitoring.errors import InvalidTargetError, MonitoringDisabledError, MonitoringError
from app.monitoring.factory import build_probes
from app.monitoring.models import (
    SPINE_METRIC,
    Probe,
    ProbeOutcome,
    ProbeTarget,
    samples_from_outcome,
)
from app.monitoring.simulated import SimulatedResponse
from app.monitoring.thresholds import MonitoringThresholds

logger = get_logger(__name__)

PROBE_SOURCES: dict[ProbeType, ObservationSource] = {
    ProbeType.ICMP: ObservationSource.ICMP,
    ProbeType.TCP: ObservationSource.TCP,
    ProbeType.HTTP: ObservationSource.HTTP,
}

#: Which condition pair a probe failure opens and closes.
FAILURE_CONDITIONS: dict[ProbeType, tuple[EventType, EventType]] = {
    ProbeType.ICMP: (EventType.DEVICE_UNREACHABLE, EventType.DEVICE_RECOVERED),
    ProbeType.TCP: (EventType.TCP_CHECK_FAILED, EventType.TCP_CHECK_RECOVERED),
    ProbeType.HTTP: (EventType.HTTP_CHECK_FAILED, EventType.HTTP_CHECK_RECOVERED),
}

#: Human labels used in event messages.
PROBE_LABELS: dict[ProbeType, str] = {
    ProbeType.ICMP: "ICMP",
    ProbeType.TCP: "TCP",
    ProbeType.HTTP: "HTTP",
}


@dataclass(slots=True)
class CycleResult:
    """Everything one monitoring cycle did."""

    started_at: datetime
    finished_at: datetime
    mode: str
    simulated: bool
    targets_total: int = 0
    targets_probed: int = 0
    targets_skipped: int = 0
    probes_succeeded: int = 0
    probes_failed: int = 0
    probes_errored: int = 0
    metrics_written: int = 0
    events: list[Event] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def duration_ms(self) -> float:
        return (self.finished_at - self.started_at).total_seconds() * 1000.0


# ---------------------------------------------------------------------------
# Target resolution
# ---------------------------------------------------------------------------


def resolve_targets(session: Session, settings: Settings) -> list[ProbeTarget]:
    """Build the probe plan for this cycle.

    Explicit `monitor_targets` rows win. A device with no rows gets an implicit
    ICMP target when `monitor_implicit_icmp` is on and it has an address —
    resolved at runtime and never written to the database, so the inventory is
    not edited as a side effect of monitoring.
    """
    rows = session.scalars(select(MonitorTarget)).all()
    by_device: dict[uuid.UUID, list[MonitorTarget]] = defaultdict(list)
    for row in rows:
        by_device[row.device_id].append(row)

    devices = session.scalars(select(Device).order_by(Device.first_seen)).all()
    targets: list[ProbeTarget] = []

    for device in devices:
        # Any stored row for this device — enabled or not — means the operator has
        # expressed an opinion. Falling back to implicit ICMP would overrule a
        # deliberate "monitor nothing here".
        explicit = by_device.get(device.id, [])
        if explicit:
            for row in explicit:
                if row.enabled:
                    targets.append(_target_from_row(device, row, settings))
            continue

        if settings.monitor_implicit_icmp and device.ip_address:
            targets.append(
                ProbeTarget(
                    device_id=device.id,
                    probe_type=ProbeType.ICMP,
                    ip_address=device.ip_address,
                    timeout_ms=settings.monitor_timeout_ms,
                    packet_count=settings.monitor_ping_count,
                    implicit=True,
                )
            )

    return targets


def _target_from_row(device: Device, row: MonitorTarget, settings: Settings) -> ProbeTarget:
    return ProbeTarget(
        device_id=device.id,
        probe_type=row.probe_type,
        ip_address=device.ip_address,
        port=row.port,
        url=row.url,
        timeout_ms=row.timeout_ms or settings.monitor_timeout_ms,
        packet_count=settings.monitor_ping_count,
        interval_seconds=row.interval_seconds,
        target_id=row.id,
    )


def _target_is_usable(target: ProbeTarget) -> tuple[bool, str | None]:
    """Reject targets that cannot be attempted, without pretending they passed."""
    if target.probe_type not in SUPPORTED_PROBE_TYPES:
        return False, f"{target.probe_type.value} probes are not implemented"
    if target.probe_type in (ProbeType.ICMP, ProbeType.TCP) and not target.ip_address:
        return False, "device has no IP address"
    if target.probe_type is ProbeType.TCP and not target.port:
        return False, "TCP target has no port"
    if target.probe_type is ProbeType.HTTP and not target.url:
        return False, "HTTP target has no URL"
    return True, None


def _is_due(session: Session, target: ProbeTarget, settings: Settings, now: datetime) -> bool:
    """Whether a target's own interval has elapsed since its last measurement."""
    interval = target.interval_seconds or settings.monitor_interval_seconds
    spine = SPINE_METRIC[target.probe_type]
    last = session.scalar(
        select(func.max(Metric.recorded_at)).where(
            Metric.device_id == target.device_id,
            Metric.metric_type == spine,
        )
    )
    if last is None:
        return True
    return (as_naive_utc(now) - as_naive_utc(last)).total_seconds() >= interval


# ---------------------------------------------------------------------------
# The cycle
# ---------------------------------------------------------------------------


def run_cycle(
    session: Session,
    settings: Settings,
    *,
    probes: dict[ProbeType, Probe] | None = None,
    thresholds: MonitoringThresholds | None = None,
    overrides: dict[str, SimulatedResponse] | None = None,
    now: datetime | None = None,
    respect_intervals: bool = False,
    evaluate_automations: bool = True,
) -> CycleResult:
    """Run one monitoring cycle and persist its evidence.

    Synchronous by design. The caller owns the transaction; the scheduler commits,
    the API route commits after a successful request.

    `evaluate_automations` lets an action that runs its own cycle (the
    `run_monitoring_cycle` automation) opt out of feeding the trigger engine:
    the action's probes are verification, not new trigger signals.
    """
    started_at = now or utcnow()
    active_probes = probes or build_probes(settings, overrides=overrides)
    active_thresholds = thresholds or MonitoringThresholds.from_settings(settings)

    targets = resolve_targets(session, settings)
    result = CycleResult(
        started_at=started_at,
        finished_at=started_at,
        mode=settings.monitoring_mode,
        simulated=settings.is_simulated_monitoring,
        targets_total=len(targets),
    )

    for target in targets:
        usable, reason = _target_is_usable(target)
        if not usable:
            result.targets_skipped += 1
            result.errors.append(f"{target.label}: {reason}")
            continue

        if respect_intervals and not _is_due(session, target, settings, started_at):
            result.targets_skipped += 1
            continue

        probe = active_probes.get(target.probe_type)
        if probe is None:
            result.targets_skipped += 1
            result.errors.append(f"{target.label}: no probe available for this type")
            continue

        outcome = _execute(probe, target, result)
        if outcome is None:
            continue

        result.targets_probed += 1
        if outcome.status is ProbeStatus.SUCCESS:
            result.probes_succeeded += 1
        elif outcome.status is ProbeStatus.ERROR:
            result.probes_errored += 1
        else:
            result.probes_failed += 1

        result.metrics_written += _persist_metrics(session, target, outcome, started_at)
        session.flush()  # make this cycle's rows visible to the evaluator

        # An ERROR is a broken monitor, not a broken device. Evaluating it would
        # blame the network for our own failure.
        if outcome.status is ProbeStatus.ERROR:
            continue

        result.events.extend(
            _evaluate(session, target, outcome, active_thresholds, started_at)
        )

    result.finished_at = utcnow() if now is None else started_at
    _record_cycle_event(session, result)
    session.flush()

    if evaluate_automations and result.events:
        # The automation subsystem proposes actions; it never modifies the
        # cycle's evidence. `evaluate_triggers` swallows its own errors so a
        # broken automation configuration can never fail a monitoring cycle.
        from app.automations.engine import evaluate_triggers

        evaluate_triggers(session, settings, monitoring_events=result.events)

    logger.info(
        "monitoring cycle finished",
        extra={
            "mode": result.mode,
            "targets": result.targets_total,
            "probed": result.targets_probed,
            "skipped": result.targets_skipped,
            "succeeded": result.probes_succeeded,
            "failed": result.probes_failed,
            "errored": result.probes_errored,
            "metrics": result.metrics_written,
            "events": len(result.events),
        },
    )
    return result


def _execute(probe: Probe, target: ProbeTarget, result: CycleResult) -> ProbeOutcome | None:
    """Run a probe, converting any exception into an explicit ERROR outcome."""
    try:
        return probe.run(target)
    except MonitoringError as exc:
        result.errors.append(f"{target.label}: {exc}")
        logger.error(
            "probe refused or failed",
            extra={"target": target.key, "probe": target.probe_type.value, "reason": str(exc)},
        )
    except Exception as exc:  # noqa: BLE001 - one bad probe must not abort the cycle
        result.errors.append(f"{target.label}: {type(exc).__name__}: {exc}")
        logger.exception("probe raised", extra={"target": target.key})

    return ProbeOutcome(
        probe_type=target.probe_type,
        status=ProbeStatus.ERROR,
        detail={"error": result.errors[-1] if result.errors else "probe failed"},
        simulated=probe.simulated,
    )


def _persist_metrics(
    session: Session, target: ProbeTarget, outcome: ProbeOutcome, recorded_at: datetime
) -> int:
    written = 0
    base_details = {
        "probe_type": target.probe_type.value,
        "target_key": target.key,
        "simulated": outcome.simulated,
    }

    for sample in samples_from_outcome(outcome):
        session.add(
            Metric(
                device_id=target.device_id,
                metric_type=sample.metric_type,
                value=sample.value,
                unit=sample.unit,
                source=PROBE_SOURCES.get(target.probe_type),
                probe_status=sample.probe_status,
                details={**base_details, **sample.details},
                recorded_at=recorded_at,
            )
        )
        written += 1

    return written


# ---------------------------------------------------------------------------
# Condition evaluation
# ---------------------------------------------------------------------------


def _trailing_count(
    session: Session, device_id: uuid.UUID, metric_type: MetricType, *, succeed: bool, limit: int
) -> int:
    """How many of the most recent measurements form a run of the given result."""
    statuses = session.scalars(
        select(Metric.probe_status)
        .where(Metric.device_id == device_id, Metric.metric_type == metric_type)
        .order_by(Metric.recorded_at.desc())
        .limit(limit)
    ).all()

    count = 0
    for status in statuses:
        if (status is ProbeStatus.SUCCESS) is succeed:
            count += 1
        else:
            break
    return count


def _condition_open(
    session: Session, device_id: uuid.UUID, open_type: EventType, close_type: EventType
) -> bool:
    """A condition is open when the newest event of its pair is the opening one.

    Deriving this from persisted events instead of an in-memory flag means a
    restart cannot cause a duplicate alert: the evidence is the state.
    """
    newest = session.scalars(
        select(Event.event_type)
        .where(
            Event.device_id == device_id,
            Event.event_type.in_([open_type, close_type]),
        )
        .order_by(Event.occurred_at.desc(), Event.created_at.desc())
        .limit(1)
    ).first()

    return newest is open_type


def _emit(
    session: Session,
    *,
    device: Device,
    event_type: EventType,
    severity: Severity,
    source: ObservationSource,
    message: str,
    details: dict[str, Any],
    occurred_at: datetime,
) -> Event:
    event = Event(
        device_id=device.id,
        event_type=event_type,
        severity=severity,
        source=source,
        message=message,
        details=details,
        occurred_at=occurred_at,
    )
    session.add(event)
    return event


def _evaluate(
    session: Session,
    target: ProbeTarget,
    outcome: ProbeOutcome,
    thresholds: MonitoringThresholds,
    now: datetime,
) -> list[Event]:
    device = session.get(Device, target.device_id)
    if device is None:  # device deleted mid-cycle
        return []

    events: list[Event] = []
    source = PROBE_SOURCES.get(target.probe_type, ObservationSource.ICMP)
    spine = SPINE_METRIC[target.probe_type]
    open_type, close_type = FAILURE_CONDITIONS[target.probe_type]
    is_open = _condition_open(session, device.id, open_type, close_type)

    if outcome.succeeded:
        if is_open:
            run = _trailing_count(
                session, device.id, spine, succeed=True, limit=thresholds.recovery_threshold
            )
            if run >= thresholds.recovery_threshold:
                events.append(
                    _emit(
                        session,
                        device=device,
                        event_type=close_type,
                        severity=Severity.INFO,
                        source=source,
                        message=(
                            f"{device.display_name} recovered: "
                            f"{PROBE_LABELS[target.probe_type]} probe succeeded "
                            f"after {thresholds.recovery_threshold} consecutive success(es)"
                        ),
                        details={
                            "probe_type": target.probe_type.value,
                            "target_key": target.key,
                            "recovery_threshold": thresholds.recovery_threshold,
                            "latency_ms": outcome.latency_ms,
                            **outcome.detail,
                        },
                        occurred_at=now,
                    )
                )
    else:
        failures = _trailing_count(
            session, device.id, spine, succeed=False, limit=thresholds.failure_threshold
        )
        if not is_open and failures >= thresholds.failure_threshold:
            events.append(
                _emit(
                    session,
                    device=device,
                    event_type=open_type,
                    # A dead gateway isolates the whole network; anything else is
                    # a problem, not an emergency.
                    severity=Severity.CRITICAL if device.is_gateway else Severity.WARNING,
                    source=source,
                    message=(
                        f"{device.display_name} failed {failures} consecutive "
                        f"{PROBE_LABELS[target.probe_type]} probe(s) "
                        f"({outcome.status.value})"
                    ),
                    details={
                        "probe_type": target.probe_type.value,
                        "target_key": target.key,
                        "consecutive_failures": failures,
                        "failure_threshold": thresholds.failure_threshold,
                        "probe_status": outcome.status.value,
                        # Evidence, not conclusion: a failed probe is not proof
                        # the device is powered off.
                        "confidence": "medium",
                        "limitation": (
                            "A failed probe proves this check failed, not that the device "
                            "is down; firewalls and power saving suppress probes."
                        ),
                        **outcome.detail,
                    },
                    occurred_at=now,
                )
            )

    # Latency and partial loss only make sense when something answered. Leaving
    # them untouched during an outage keeps the earlier finding open rather than
    # silently clearing it.
    if target.probe_type is ProbeType.ICMP and outcome.succeeded:
        events.extend(_evaluate_latency(session, device, target, outcome, thresholds, now, source))
        events.extend(_evaluate_loss(session, device, target, outcome, thresholds, now, source))

    return events


def _evaluate_latency(
    session: Session,
    device: Device,
    target: ProbeTarget,
    outcome: ProbeOutcome,
    thresholds: MonitoringThresholds,
    now: datetime,
    source: ObservationSource,
) -> list[Event]:
    latency = outcome.latency_ms
    if latency is None:
        return []

    is_open = _condition_open(
        session, device.id, EventType.HIGH_LATENCY, EventType.LATENCY_RECOVERED
    )

    if latency > thresholds.latency_warning_ms and not is_open:
        return [
            _emit(
                session,
                device=device,
                event_type=EventType.HIGH_LATENCY,
                severity=Severity.WARNING,
                source=source,
                message=(
                    f"{device.display_name} latency {latency:.0f} ms exceeds "
                    f"{thresholds.latency_warning_ms:.0f} ms"
                ),
                details={
                    "latency_ms": latency,
                    "threshold_ms": thresholds.latency_warning_ms,
                    **outcome.detail,
                },
                occurred_at=now,
            )
        ]

    if latency <= thresholds.latency_warning_ms and is_open:
        return [
            _emit(
                session,
                device=device,
                event_type=EventType.LATENCY_RECOVERED,
                severity=Severity.INFO,
                source=source,
                message=(
                    f"{device.display_name} latency back to {latency:.0f} ms "
                    f"(threshold {thresholds.latency_warning_ms:.0f} ms)"
                ),
                details={"latency_ms": latency, "threshold_ms": thresholds.latency_warning_ms},
                occurred_at=now,
            )
        ]

    return []


def _evaluate_loss(
    session: Session,
    device: Device,
    target: ProbeTarget,
    outcome: ProbeOutcome,
    thresholds: MonitoringThresholds,
    now: datetime,
    source: ObservationSource,
) -> list[Event]:
    loss = outcome.packet_loss_pct
    if loss is None:
        return []

    is_open = _condition_open(
        session, device.id, EventType.PACKET_LOSS_DETECTED, EventType.PACKET_LOSS_RECOVERED
    )

    if loss >= thresholds.packet_loss_warning_pct and not is_open:
        return [
            _emit(
                session,
                device=device,
                event_type=EventType.PACKET_LOSS_DETECTED,
                severity=Severity.WARNING,
                source=source,
                message=(
                    f"{device.display_name} losing {loss:.0f}% of packets "
                    f"(threshold {thresholds.packet_loss_warning_pct:.0f}%)"
                ),
                details={
                    "packet_loss_pct": loss,
                    "threshold_pct": thresholds.packet_loss_warning_pct,
                    **outcome.detail,
                },
                occurred_at=now,
            )
        ]

    if loss < thresholds.packet_loss_warning_pct and is_open:
        return [
            _emit(
                session,
                device=device,
                event_type=EventType.PACKET_LOSS_RECOVERED,
                severity=Severity.INFO,
                source=source,
                message=f"{device.display_name} packet loss back to {loss:.0f}%",
                details={"packet_loss_pct": loss, **outcome.detail},
                occurred_at=now,
            )
        ]

    return []


def _record_cycle_event(session: Session, result: CycleResult) -> None:
    failed = bool(result.errors) and result.probes_succeeded == 0 and result.targets_probed > 0
    event_type = (
        EventType.MONITORING_CYCLE_FAILED if failed else EventType.MONITORING_CYCLE_COMPLETED
    )

    session.add(
        Event(
            event_type=event_type,
            severity=Severity.CRITICAL if failed else Severity.INFO,
            message=(
                f"Monitoring cycle failed: {result.targets_probed} probe(s) attempted, "
                f"none succeeded"
                if failed
                else (
                    f"Monitoring cycle completed: {result.targets_probed} probe(s), "
                    f"{result.probes_failed} failed, {len(result.events)} event(s)"
                )
            ),
            details={
                "mode": result.mode,
                "simulated": result.simulated,
                "targets_total": result.targets_total,
                "targets_probed": result.targets_probed,
                "targets_skipped": result.targets_skipped,
                "probes_succeeded": result.probes_succeeded,
                "probes_failed": result.probes_failed,
                "probes_errored": result.probes_errored,
                "metrics_written": result.metrics_written,
                "events_emitted": len(result.events),
                "duration_ms": round(result.duration_ms, 1),
                "errors": result.errors[:20],
            },
            occurred_at=result.finished_at,
        )
    )


# ---------------------------------------------------------------------------
# Read models
# ---------------------------------------------------------------------------


def _percentile(values: Sequence[float], fraction: float) -> float:
    """Nearest-rank percentile; explicit so the number means what it says."""
    ordered = sorted(values)
    if not ordered:
        raise ValueError("empty sequence")
    index = int(round(fraction * (len(ordered) - 1)))
    return ordered[max(0, min(index, len(ordered) - 1))]


def _latency_metric(probe_type: ProbeType) -> MetricType:
    return (
        MetricType.PING_LATENCY_MS if probe_type is ProbeType.ICMP else SPINE_METRIC[probe_type]
    )


def _probe_stats(
    session: Session, device_id: uuid.UUID, probe_type: ProbeType, since: datetime
) -> dict[str, Any]:
    spine = SPINE_METRIC[probe_type]

    probe_rows = session.scalars(
        select(Metric).where(
            Metric.device_id == device_id,
            Metric.metric_type == spine,
            Metric.recorded_at >= since,
        )
    ).all()

    counts = {status.value: 0 for status in ProbeStatus}
    for row in probe_rows:
        counts[row.probe_status.value] += 1

    # Errors are excluded: availability describes the device's reachability, not
    # the monitor's health.
    attempted = (
        counts[ProbeStatus.SUCCESS.value]
        + counts[ProbeStatus.FAILURE.value]
        + counts[ProbeStatus.TIMEOUT.value]
    )
    availability = (
        round(counts[ProbeStatus.SUCCESS.value] / attempted * 100, 1) if attempted else None
    )

    latency_rows = session.scalars(
        select(Metric.value).where(
            Metric.device_id == device_id,
            Metric.metric_type == _latency_metric(probe_type),
            Metric.recorded_at >= since,
            Metric.probe_status == ProbeStatus.SUCCESS,
        )
    ).all()
    latencies = [float(value) for value in latency_rows]

    stats: dict[str, Any] = {
        "probe_type": probe_type.value,
        "probes_total": len(probe_rows),
        "counts": counts,
        "availability_pct": availability,
        "latency_ms": (
            {
                "min": round(min(latencies), 2),
                "max": round(max(latencies), 2),
                "avg": round(statistics.fmean(latencies), 2),
                "median": round(statistics.median(latencies), 2),
                "p95": round(_percentile(latencies, 0.95), 2),
                "samples": len(latencies),
            }
            if latencies
            else None
        ),
        "last_probe_at": (
            as_aware_utc(max(row.recorded_at for row in probe_rows)).isoformat()
            if probe_rows
            else None
        ),
    }

    if probe_type is ProbeType.ICMP:
        # Error rows say nothing about the device, so they are left out of loss
        # statistics for the same reason they are left out of availability.
        losses = [
            float(row.value)
            for row in probe_rows
            if row.probe_status is not ProbeStatus.ERROR
        ]
        stats["packet_loss_pct"] = (
            {
                "avg": round(statistics.fmean(losses), 1),
                "max": round(max(losses), 1),
                "failed_probes": counts[ProbeStatus.TIMEOUT.value]
                + counts[ProbeStatus.FAILURE.value],
                "successful_probes": counts[ProbeStatus.SUCCESS.value],
            }
            if losses
            else None
        )

    return stats


def open_conditions(session: Session, device_id: uuid.UUID) -> list[str]:
    """Condition names currently open for a device."""
    return [
        open_type.value
        for open_type, close_type in CONDITION_EVENT_PAIRS.items()
        if _condition_open(session, device_id, open_type, close_type)
    ]


def open_condition_counts(session: Session) -> dict[str, int]:
    """Open-condition counts across the whole inventory.

    One query per condition pair instead of one list per device: the status
    endpoint is polled, and an N-devices-times-5-queries cost would grow with the
    inventory for no reason. The window function picks each device's newest event
    of the pair, which is exactly what `_condition_open` does row by row.
    """
    counts: dict[str, int] = {}

    for open_type, close_type in CONDITION_EVENT_PAIRS.items():
        ranked = (
            select(
                Event.device_id,
                Event.event_type,
                func.row_number()
                .over(
                    partition_by=Event.device_id,
                    order_by=(Event.occurred_at.desc(), Event.created_at.desc()),
                )
                .label("rank"),
            )
            .where(Event.event_type.in_([open_type, close_type]))
            .subquery()
        )

        total = session.scalar(
            select(func.count())
            .select_from(ranked)
            .where(ranked.c.rank == 1, ranked.c.event_type == open_type.value)
        )
        counts[open_type.value] = int(total or 0)

    return counts


def device_monitoring_summary(
    session: Session,
    device: Device,
    *,
    window_seconds: int,
    thresholds: MonitoringThresholds,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Availability, latency and loss statistics over a window, per probe type."""
    current = now or utcnow()
    since = as_naive_utc(current) - timedelta(seconds=window_seconds)

    probe_types = [
        probe_type
        for probe_type in (ProbeType.ICMP, ProbeType.TCP, ProbeType.HTTP)
        if session.scalar(
            select(func.count())
            .select_from(Metric)
            .where(
                Metric.device_id == device.id,
                Metric.metric_type == SPINE_METRIC[probe_type],
                Metric.recorded_at >= since,
            )
        )
    ]

    return {
        "device_id": str(device.id),
        "display_name": device.display_name,
        "window_seconds": window_seconds,
        "since": as_aware_utc(since).isoformat(),
        "probes": {
            probe_type.value: _probe_stats(session, device.id, probe_type, since)
            for probe_type in probe_types
        },
        "open_conditions": open_conditions(session, device.id),
        "thresholds": {
            "latency_warning_ms": thresholds.latency_warning_ms,
            "packet_loss_warning_pct": thresholds.packet_loss_warning_pct,
            "failure_threshold": thresholds.failure_threshold,
            "recovery_threshold": thresholds.recovery_threshold,
        },
    }


def list_metrics(
    session: Session,
    device_id: uuid.UUID,
    *,
    metric_type: MetricType | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[Metric], int]:
    filters = [Metric.device_id == device_id]
    if metric_type is not None:
        filters.append(Metric.metric_type == metric_type)
    if since is not None:
        filters.append(Metric.recorded_at >= as_naive_utc(since))
    if until is not None:
        filters.append(Metric.recorded_at <= as_naive_utc(until))

    total = session.scalar(select(func.count()).select_from(Metric).where(*filters)) or 0
    rows = session.scalars(
        select(Metric)
        .where(*filters)
        .order_by(Metric.recorded_at.desc(), Metric.metric_type)
        .limit(limit)
        .offset(offset)
    ).all()

    return list(rows), int(total)


def list_monitoring_events(
    session: Session,
    *,
    device_id: uuid.UUID | None = None,
    event_type: EventType | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[Event], int]:
    filters: list[Any] = [Event.event_type.in_(list(MONITORING_EVENT_TYPES))]
    if event_type is not None:
        # An explicit type still has to be a monitoring type, otherwise this
        # endpoint would leak discovery events through a monitoring filter.
        filters.append(Event.event_type == event_type)
    if device_id is not None:
        filters.append(Event.device_id == device_id)
    if since is not None:
        filters.append(Event.occurred_at >= as_naive_utc(since))
    if until is not None:
        filters.append(Event.occurred_at <= as_naive_utc(until))

    total = session.scalar(select(func.count()).select_from(Event).where(*filters)) or 0
    rows = session.scalars(
        select(Event)
        .where(*filters)
        .order_by(Event.occurred_at.desc(), Event.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return list(rows), int(total)


def _monitoring_types() -> frozenset[EventType]:
    return MONITORING_EVENT_TYPES

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _validate_target_payload(payload: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Normalise and validate one target update.

    Validation is explicit rather than left to the database: a CHECK violation
    surfaces as a 500 with a driver message, which tells an operator nothing.
    """
    probe_raw = payload.get("probe_type")
    try:
        probe_type = ProbeType(probe_raw)
    except ValueError as exc:
        raise InvalidTargetError(f"unknown probe_type: {probe_raw!r}") from exc

    if probe_type not in SUPPORTED_PROBE_TYPES:
        raise InvalidTargetError(
            f"{probe_type.value} probes are not implemented yet; supported: "
            f"{sorted(t.value for t in SUPPORTED_PROBE_TYPES)}"
        )

    port = payload.get("port")
    if port is not None and not (1 <= int(port) <= 65535):
        raise InvalidTargetError("port must be between 1 and 65535")
    if probe_type is ProbeType.TCP and port is None:
        raise InvalidTargetError("TCP targets require a port")

    url = payload.get("url")
    if probe_type is ProbeType.HTTP:
        if not url:
            raise InvalidTargetError("HTTP targets require a url")
        if not str(url).startswith(("http://", "https://")):
            raise InvalidTargetError("url must start with http:// or https://")
        if settings.monitoring_mode == "live":
            host = str(url).split("://", 1)[1].split("/", 1)[0].split(":")[0]
            try:
                import ipaddress

                ipaddress.ip_address(host)
            except ValueError as exc:
                raise InvalidTargetError(
                    "live HTTP targets must use an IP literal, because a hostname can "
                    "resolve outside the authorised network"
                ) from exc

    interval = payload.get("interval_seconds")
    if interval is not None and int(interval) < 5:
        raise InvalidTargetError("interval_seconds must be at least 5")

    timeout = payload.get("timeout_ms")
    if timeout is not None and not (100 <= int(timeout) <= 60_000):
        raise InvalidTargetError("timeout_ms must be between 100 and 60000")

    return {
        "probe_type": probe_type,
        "port": None if port is None else int(port),
        "url": None if url is None else str(url),
        "interval_seconds": None if interval is None else int(interval),
        "timeout_ms": None if timeout is None else int(timeout),
        "enabled": bool(payload.get("enabled", True)),
    }


def upsert_targets(
    session: Session, configs: Sequence[dict[str, Any]], settings: Settings
) -> list[MonitorTarget]:
    """Create or update per-device monitoring targets.

    Idempotent per (device, probe type): repeating the same request updates the
    existing row instead of failing on the unique constraint.
    """
    updated: list[MonitorTarget] = []

    for config in configs:
        device_raw = config.get("device_id")
        try:
            device_id = uuid.UUID(str(device_raw))
        except (ValueError, AttributeError) as exc:
            raise InvalidTargetError(f"invalid device_id: {device_raw!r}") from exc

        device = session.get(Device, device_id)
        if device is None:
            raise InvalidTargetError(f"device {device_id} not found")

        values = _validate_target_payload(config, settings)

        row = session.scalars(
            select(MonitorTarget).where(
                MonitorTarget.device_id == device_id,
                MonitorTarget.probe_type == values["probe_type"],
            )
        ).first()

        if row is None:
            row = MonitorTarget(device_id=device_id, **values)
            session.add(row)
        else:
            for key, value in values.items():
                setattr(row, key, value)

        updated.append(row)

    session.flush()
    return updated


def monitoring_status(
    session: Session,
    settings: Settings,
    *,
    scheduler: dict[str, Any] | None = None,
    thresholds: MonitoringThresholds | None = None,
) -> dict[str, Any]:
    """Current monitoring posture, including why it is blocked if it is."""
    active_thresholds = thresholds or MonitoringThresholds.from_settings(settings)

    last_cycle = session.scalars(
        select(Event)
        .where(
            Event.event_type.in_(
                [EventType.MONITORING_CYCLE_COMPLETED, EventType.MONITORING_CYCLE_FAILED]
            )
        )
        .order_by(Event.occurred_at.desc())
        .limit(1)
    ).first()

    target_rows = session.scalar(select(func.count()).select_from(MonitorTarget)) or 0
    explicit_enabled = (
        session.scalar(
            select(func.count())
            .select_from(MonitorTarget)
            .where(MonitorTarget.enabled.is_(True))
        )
        or 0
    )
    devices = session.scalar(select(func.count()).select_from(Device)) or 0

    by_condition = open_condition_counts(session)
    open_total = sum(by_condition.values())

    return {
        "mode": settings.monitoring_mode,
        "enabled": settings.monitoring_allowed,
        "blocker": settings.monitoring_blocker,
        "simulated": settings.is_simulated_monitoring,
        "interval_seconds": settings.monitor_interval_seconds,
        "timeout_ms": settings.monitor_timeout_ms,
        "ping_count": settings.monitor_ping_count,
        "implicit_icmp": settings.monitor_implicit_icmp,
        "thresholds": {
            "latency_warning_ms": active_thresholds.latency_warning_ms,
            "packet_loss_warning_pct": active_thresholds.packet_loss_warning_pct,
            "failure_threshold": active_thresholds.failure_threshold,
            "recovery_threshold": active_thresholds.recovery_threshold,
        },
        "targets": {
            "configured": int(target_rows),
            "enabled": int(explicit_enabled),
            "devices": int(devices),
        },
        "open_conditions": open_total,
        "open_conditions_by_type": by_condition,
        "scheduler": scheduler
        or {
            "enabled": settings.monitoring_scheduler_enabled,
            "running": False,
            # Reported even without a scheduler instance, so a client can show the
            # interval that *would* be used instead of a null.
            "interval_seconds": settings.monitor_interval_seconds,
        },
        "last_cycle_at": (
            as_aware_utc(last_cycle.occurred_at) if last_cycle is not None else None
        ),
        "last_cycle_details": last_cycle.details if last_cycle is not None else None,
    }


def target_configs(session: Session, settings: Settings) -> list[dict[str, Any]]:
    """Effective per-device configuration, including implicit targets."""
    explicit = {
        (row.device_id, row.probe_type): row
        for row in session.scalars(select(MonitorTarget)).all()
    }

    configs: list[dict[str, Any]] = []
    for target in resolve_targets(session, settings):
        row = explicit.get((target.device_id, target.probe_type))
        device = session.get(Device, target.device_id)
        configs.append(
            {
                "device_id": str(target.device_id),
                "display_name": device.display_name if device else None,
                "probe_type": target.probe_type.value,
                "enabled": True,
                "implicit": target.implicit,
                "port": target.port,
                "url": target.url,
                "interval_seconds": target.interval_seconds
                or settings.monitor_interval_seconds,
                "timeout_ms": target.timeout_ms,
                "target_id": str(row.id) if row is not None else None,
            }
        )

    disabled = [
        row
        for row in session.scalars(select(MonitorTarget).where(MonitorTarget.enabled.is_(False)))
    ]
    for row in disabled:
        device = session.get(Device, row.device_id)
        configs.append(
            {
                "device_id": str(row.device_id),
                "display_name": device.display_name if device else None,
                "probe_type": row.probe_type.value,
                "enabled": False,
                "implicit": False,
                "port": row.port,
                "url": row.url,
                "interval_seconds": row.interval_seconds or settings.monitor_interval_seconds,
                "timeout_ms": row.timeout_ms or settings.monitor_timeout_ms,
                "target_id": str(row.id),
            }
        )

    return configs


__all__ = [
    "CycleResult",
    "MonitoringDisabledError",
    "device_monitoring_summary",
    "list_metrics",
    "list_monitoring_events",
    "monitoring_status",
    "open_conditions",
    "resolve_targets",
    "run_cycle",
    "target_configs",
    "upsert_targets",
]
