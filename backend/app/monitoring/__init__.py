"""Monitoring: probe interfaces, simulated probes, thresholds and the scheduler.

Nothing here runs automatically. `factory.build_probes` is the only place that can
create a probe that touches the network, and it does so only when
`MONITORING_MODE=live` with an authorised `NETWORK_CIDR`.
"""

from __future__ import annotations

from app.monitoring.errors import (
    InvalidTargetError,
    MonitoringDisabledError,
    MonitoringError,
    UnauthorisedTargetError,
)
from app.monitoring.models import (
    MetricSample,
    Probe,
    ProbeOutcome,
    ProbeTarget,
    samples_from_outcome,
)
from app.monitoring.thresholds import MonitoringThresholds

__all__ = [
    "InvalidTargetError",
    "MetricSample",
    "MonitoringDisabledError",
    "MonitoringError",
    "MonitoringThresholds",
    "Probe",
    "ProbeOutcome",
    "ProbeTarget",
    "UnauthorisedTargetError",
    "samples_from_outcome",
]
