"""Model registry.

Importing this package registers every mapped class on `Base.metadata`, which
is what Alembic autogenerate and `Base.metadata.create_all()` rely on.
"""

from __future__ import annotations

from app.models.base import Base
from app.models.device import Device
from app.models.diagnostic import (
    DiagnosticFinding,
    DiagnosticReport,
    FindingEvidence,
    report_devices,
)
from app.models.enums import (
    ACTIVE_INCIDENT_STATUSES,
    CONDITION_EVENT_PAIRS,
    EVIDENCE_STRENGTH_RANK,
    INCIDENT_SEVERITY_RANK,
    INCIDENT_TRANSITIONS,
    MONITORING_EVENT_TYPES,
    SUPPORTED_PROBE_TYPES,
    DeviceKind,
    DeviceStatus,
    EventType,
    EvidenceKind,
    EvidenceStrength,
    FindingCategory,
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
    MetricType,
    ObservationSource,
    ProbeStatus,
    ProbeType,
    Severity,
    StatementType,
)
from app.models.event import Event
from app.models.incident import Incident, incident_devices, incident_events
from app.models.metric import Metric
from app.models.monitor_target import MonitorTarget

__all__ = [
    "ACTIVE_INCIDENT_STATUSES",
    "CONDITION_EVENT_PAIRS",
    "EVIDENCE_STRENGTH_RANK",
    "INCIDENT_SEVERITY_RANK",
    "INCIDENT_TRANSITIONS",
    "MONITORING_EVENT_TYPES",
    "SUPPORTED_PROBE_TYPES",
    "Base",
    "Device",
    "DeviceKind",
    "DeviceStatus",
    "DiagnosticFinding",
    "DiagnosticReport",
    "Event",
    "EventType",
    "EvidenceKind",
    "EvidenceStrength",
    "FindingCategory",
    "FindingEvidence",
    "Incident",
    "IncidentGroup",
    "IncidentSeverity",
    "IncidentStatus",
    "Metric",
    "MetricType",
    "MonitorTarget",
    "ObservationSource",
    "ProbeStatus",
    "ProbeType",
    "Severity",
    "StatementType",
    "incident_devices",
    "incident_events",
    "report_devices",
]
