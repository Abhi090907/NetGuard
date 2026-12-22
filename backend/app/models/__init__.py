"""Model registry.

Importing this package registers every mapped class on `Base.metadata`, which
is what Alembic autogenerate and `Base.metadata.create_all()` rely on.
"""

from __future__ import annotations

from app.models.base import Base
from app.models.device import Device
from app.models.enums import (
    DeviceKind,
    DeviceStatus,
    EventType,
    MetricType,
    ObservationSource,
    Severity,
)
from app.models.event import Event
from app.models.metric import Metric

__all__ = [
    "Base",
    "Device",
    "DeviceKind",
    "DeviceStatus",
    "Event",
    "EventType",
    "Metric",
    "MetricType",
    "ObservationSource",
    "Severity",
]
