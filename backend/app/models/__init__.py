"""Model registry.

Importing this package registers every mapped class on `Base.metadata`, which
is what Alembic autogenerate and `Base.metadata.create_all()` rely on.
"""

from __future__ import annotations

from app.models.audit import AuditEvent
from app.models.automation import AutomationPolicy, AutomationRun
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
    AUDIT_OUTCOMES,
    CONDITION_EVENT_PAIRS,
    EVIDENCE_STRENGTH_RANK,
    INCIDENT_SEVERITY_RANK,
    INCIDENT_TRANSITIONS,
    MONITORING_EVENT_TYPES,
    RISK_NOTIFICATION_SEVERITY,
    RISK_RANK,
    RUN_ACTIVE_STATUSES,
    RUN_TERMINAL_STATUSES,
    RUN_TRANSITIONS,
    SEVERITY_RANK,
    SUPPORTED_PROBE_TYPES,
    AuditOutcome,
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
    NotificationCategory,
    ObservationSource,
    ProbeStatus,
    ProbeType,
    RiskLevel,
    RunStatus,
    Severity,
    StatementType,
    TriggerKind,
)
from app.models.event import Event
from app.models.incident import Incident, incident_devices, incident_events
from app.models.metric import Metric
from app.models.monitor_target import MonitorTarget
from app.models.notification import Notification

__all__ = [
    "ACTIVE_INCIDENT_STATUSES",
    "AUDIT_OUTCOMES",
    "AuditEvent",
    "AuditOutcome",
    "AutomationPolicy",
    "AutomationRun",
    "Base",
    "CONDITION_EVENT_PAIRS",
    "Device",
    "DeviceKind",
    "DeviceStatus",
    "DiagnosticFinding",
    "DiagnosticReport",
    "Event",
    "EventType",
    "EvidenceKind",
    "EvidenceStrength",
    "EVIDENCE_STRENGTH_RANK",
    "FindingCategory",
    "FindingEvidence",
    "Incident",
    "IncidentGroup",
    "IncidentSeverity",
    "INCIDENT_SEVERITY_RANK",
    "IncidentStatus",
    "INCIDENT_TRANSITIONS",
    "Metric",
    "MetricType",
    "MONITORING_EVENT_TYPES",
    "MonitorTarget",
    "Notification",
    "NotificationCategory",
    "ObservationSource",
    "ProbeStatus",
    "ProbeType",
    "RISK_NOTIFICATION_SEVERITY",
    "RISK_RANK",
    "RiskLevel",
    "RUN_ACTIVE_STATUSES",
    "RUN_TERMINAL_STATUSES",
    "RUN_TRANSITIONS",
    "RunStatus",
    "SEVERITY_RANK",
    "Severity",
    "SUPPORTED_PROBE_TYPES",
    "StatementType",
    "TriggerKind",
    "incident_devices",
    "incident_events",
    "report_devices",
]
