"""Monitoring request and response models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import (
    EventType,
    MetricType,
    ObservationSource,
    ProbeStatus,
    ProbeType,
    Severity,
)

#: Outcomes the manual cycle endpoint accepts for simulation. Deliberately a
#: small closed set: an operator asks for a scenario, not for arbitrary values.
SimulationOutcome = Literal["ok", "slow", "lossy", "unreachable", "refused", "http_error"]


class MetricRead(BaseModel):
    """One stored measurement, with the probe status that produced it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    device_id: uuid.UUID
    metric_type: MetricType
    value: float
    unit: str
    source: ObservationSource | None = None
    probe_status: ProbeStatus
    details: dict[str, Any] = Field(default_factory=dict)
    recorded_at: datetime


class MetricListResponse(BaseModel):
    device_id: uuid.UUID
    total: int = Field(description="Total matching measurements, ignoring pagination")
    count: int
    limit: int
    offset: int
    items: list[MetricRead]


class LatencyStats(BaseModel):
    min: float
    max: float
    avg: float
    median: float
    p95: float
    samples: int


class PacketLossStats(BaseModel):
    avg: float
    max: float
    successful_probes: int
    failed_probes: int


class ProbeStats(BaseModel):
    probe_type: ProbeType
    probes_total: int
    counts: dict[str, int] = Field(description="Probe executions by status")
    availability_pct: float | None = Field(
        default=None,
        description="Successful / attempted, excluding errors; null when nothing was attempted",
    )
    latency_ms: LatencyStats | None = None
    packet_loss_pct: PacketLossStats | None = None
    last_probe_at: datetime | None = None


class ThresholdsRead(BaseModel):
    latency_warning_ms: float
    packet_loss_warning_pct: float
    failure_threshold: int
    recovery_threshold: int

    @classmethod
    def from_thresholds(cls, thresholds: Any) -> ThresholdsRead:
        """Build from the domain value object without exposing it to the API layer."""
        return cls(
            latency_warning_ms=thresholds.latency_warning_ms,
            packet_loss_warning_pct=thresholds.packet_loss_warning_pct,
            failure_threshold=thresholds.failure_threshold,
            recovery_threshold=thresholds.recovery_threshold,
        )


class DeviceMonitoringSummary(BaseModel):
    """Derived health for one device — evidence, not inventory state."""

    device_id: uuid.UUID
    display_name: str
    window_seconds: int
    since: datetime
    probes: dict[str, ProbeStats]
    open_conditions: list[str] = Field(
        description="Conditions currently open, e.g. DEVICE_UNREACHABLE"
    )
    thresholds: ThresholdsRead


class MonitoringTargetConfig(BaseModel):
    device_id: uuid.UUID
    display_name: str | None = None
    probe_type: ProbeType
    enabled: bool
    implicit: bool = Field(
        description="True when derived from inventory rather than a stored target row"
    )
    port: int | None = None
    url: str | None = None
    interval_seconds: int
    timeout_ms: int
    target_id: uuid.UUID | None = None


class MonitoringConfigResponse(BaseModel):
    mode: str
    simulated: bool
    enabled: bool
    blocker: str | None = None
    interval_seconds: int
    timeout_ms: int
    ping_count: int
    implicit_icmp: bool
    thresholds: ThresholdsRead
    targets: list[MonitoringTargetConfig]


class TargetUpdate(BaseModel):
    """One per-device monitoring target to create or update."""

    device_id: uuid.UUID
    probe_type: ProbeType
    enabled: bool = True
    port: int | None = Field(default=None, ge=1, le=65535)
    url: str | None = Field(default=None, max_length=2048)
    interval_seconds: int | None = Field(default=None, ge=5, le=86_400)
    timeout_ms: int | None = Field(default=None, ge=100, le=60_000)


class MonitoringConfigUpdate(BaseModel):
    targets: list[TargetUpdate] = Field(min_length=1, max_length=100)


class EventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    device_id: uuid.UUID | None = None
    event_type: EventType
    severity: Severity
    source: ObservationSource | None = None
    occurred_at: datetime
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class EventListResponse(BaseModel):
    total: int
    count: int
    limit: int
    offset: int
    items: list[EventRead]


class SchedulerState(BaseModel):
    enabled: bool = False
    running: bool = False
    interval_seconds: int | None = None
    cycles_completed: int = 0
    cycles_skipped: int = 0
    cycles_failed: int = 0
    last_cycle_at: datetime | None = None
    last_error: str | None = None


class MonitoringStatusResponse(BaseModel):
    mode: str
    enabled: bool
    blocker: str | None = None
    simulated: bool
    interval_seconds: int
    timeout_ms: int
    ping_count: int
    implicit_icmp: bool
    thresholds: ThresholdsRead
    targets: dict[str, int]
    open_conditions: int
    open_conditions_by_type: dict[str, int] = Field(
        default_factory=dict,
        description="Open conditions per event type across the whole inventory",
    )
    scheduler: SchedulerState
    last_cycle_at: datetime | None = None
    last_cycle_details: dict[str, Any] | None = None


class CycleRequest(BaseModel):
    """Optional scripted outcomes for a simulated cycle.

    Rejected in live mode: an API call must never be able to make real monitoring
    report fabricated results.
    """

    simulate: dict[str, SimulationOutcome] | None = Field(
        default=None,
        description=(
            "Map of IP address to scenario, applied to every probe targeting that IP. "
            "Simulated mode only."
        ),
        examples=[{"192.168.1.50": "unreachable"}],
    )


class CycleResponse(BaseModel):
    """Result of one cycle, executed synchronously within the request."""

    execution: Literal["synchronous"] = "synchronous"
    mode: str
    simulated: bool
    started_at: datetime
    finished_at: datetime
    duration_ms: float
    targets_total: int
    targets_probed: int
    targets_skipped: int
    probes_succeeded: int
    probes_failed: int
    probes_errored: int
    metrics_written: int
    events: list[EventRead]
    errors: list[str]
