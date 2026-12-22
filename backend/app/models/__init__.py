"""Model registry.

Importing this package registers every mapped class on `Base.metadata`, which
is what Alembic autogenerate and `Base.metadata.create_all()` rely on.
"""

from __future__ import annotations

from app.models.base import Base
from app.models.device import Device
from app.models.enums import (
    CONDITION_EVENT_PAIRS,
    MONITORING_EVENT_TYPES,
    SUPPORTED_PROBE_TYPES,
    DeviceKind,
    DeviceStatus,
    EventType,
    MetricType,
    ObservationSource,
    ProbeStatus,
    ProbeType,
    Severity,
)
from app.models.event import Event
from app.models.metric import Metric
from app.models.monitor_target import MonitorTarget

__all__ = [
    "CONDITION_EVENT_PAIRS",
    "MONITORING_EVENT_TYPES",
    "SUPPORTED_PROBE_TYPES",
    "Base",
    "Device",
    "DeviceKind",
    "DeviceStatus",
    "Event",
    "EventType",
    "Metric",
    "MetricType",
    "MonitorTarget",
    "ObservationSource",
    "ProbeStatus",
    "ProbeType",
    "Severity",
]
