"""Portable enum-ish vocabularies shared across models, schemas and services.

These are stored as non-native VARCHAR columns with a CHECK constraint (see
model definitions) so the same migrations work on PostgreSQL and on SQLite
used by the test suite.
"""

from __future__ import annotations

from enum import StrEnum


class DeviceStatus(StrEnum):
    """Observed reachability state of a device.

    `UNREACHABLE` is deliberately distinct from `OFFLINE`: a device that fails
    ICMP may still be answering ARP or a TCP port, and conflating "did not
    answer ping" with "is off" is the mistake this project exists to avoid.
    """

    ONLINE = "online"
    UNREACHABLE = "unreachable"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


class DeviceKind(StrEnum):
    """Inferred device class. Always inferred, never authoritative."""

    ROUTER = "router"
    COMPUTER = "computer"
    PHONE = "phone"
    SMART_SPEAKER = "smart_speaker"
    PRINTER = "printer"
    MEDIA = "media"
    IOT = "iot"
    UNKNOWN = "unknown"


class EventType(StrEnum):
    DEVICE_DISCOVERED = "DEVICE_DISCOVERED"
    DEVICE_SEEN_AGAIN = "DEVICE_SEEN_AGAIN"
    DEVICE_ONLINE = "DEVICE_ONLINE"
    DEVICE_UNREACHABLE = "DEVICE_UNREACHABLE"
    DEVICE_RECOVERED = "DEVICE_RECOVERED"
    DEVICE_OFFLINE = "DEVICE_OFFLINE"
    DEVICE_DISAPPEARED = "DEVICE_DISAPPEARED"
    DEVICE_ADDRESS_CHANGED = "DEVICE_ADDRESS_CHANGED"
    HIGH_LATENCY = "HIGH_LATENCY"
    LATENCY_RECOVERED = "LATENCY_RECOVERED"
    PACKET_LOSS_DETECTED = "PACKET_LOSS_DETECTED"
    PACKET_LOSS_RECOVERED = "PACKET_LOSS_RECOVERED"
    TCP_CHECK_FAILED = "TCP_CHECK_FAILED"
    TCP_CHECK_RECOVERED = "TCP_CHECK_RECOVERED"
    HTTP_CHECK_FAILED = "HTTP_CHECK_FAILED"
    HTTP_CHECK_RECOVERED = "HTTP_CHECK_RECOVERED"
    SCAN_STARTED = "SCAN_STARTED"
    SCAN_COMPLETED = "SCAN_COMPLETED"
    SCAN_FAILED = "SCAN_FAILED"
    MONITORING_CYCLE_COMPLETED = "MONITORING_CYCLE_COMPLETED"
    MONITORING_CYCLE_FAILED = "MONITORING_CYCLE_FAILED"
    INCIDENT_OPENED = "INCIDENT_OPENED"
    INCIDENT_RESOLVED = "INCIDENT_RESOLVED"
    AUTOMATION_REQUESTED = "AUTOMATION_REQUESTED"
    AUTOMATION_EXECUTED = "AUTOMATION_EXECUTED"


#: Every condition that has an opening and a closing event.
#:
#: Used to decide whether a condition is already reported: the newest event of
#: the pair tells us, so a condition is "open" exactly when the newest of the two
#: is the opening one. This keeps duplicate suppression stateless and therefore
#: safe across restarts.
CONDITION_EVENT_PAIRS: dict[EventType, EventType] = {
    EventType.DEVICE_UNREACHABLE: EventType.DEVICE_RECOVERED,
    EventType.HIGH_LATENCY: EventType.LATENCY_RECOVERED,
    EventType.PACKET_LOSS_DETECTED: EventType.PACKET_LOSS_RECOVERED,
    EventType.TCP_CHECK_FAILED: EventType.TCP_CHECK_RECOVERED,
    EventType.HTTP_CHECK_FAILED: EventType.HTTP_CHECK_RECOVERED,
}

#: Event types produced by the monitoring subsystem, for scoped queries.
MONITORING_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        *CONDITION_EVENT_PAIRS.keys(),
        *CONDITION_EVENT_PAIRS.values(),
        EventType.MONITORING_CYCLE_COMPLETED,
        EventType.MONITORING_CYCLE_FAILED,
    }
)


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class MetricType(StrEnum):
    PING_LATENCY_MS = "ping_latency_ms"
    PING_PACKET_LOSS_PCT = "ping_packet_loss_pct"
    TCP_CONNECT_MS = "tcp_connect_ms"
    HTTP_RESPONSE_MS = "http_response_ms"
    SNMP_VALUE = "snmp_value"


class ProbeType(StrEnum):
    """Kind of check performed against a target."""

    ICMP = "icmp"
    TCP = "tcp"
    HTTP = "http"
    SNMP = "snmp"


class ProbeStatus(StrEnum):
    """How a single probe execution ended.

    `TIMEOUT` and `FAILURE` are kept apart because they mean different things: a
    timeout is silence, a failure is an active refusal (connection reset, port
    closed, HTTP 500). Collapsing them would throw away exactly the distinction a
    later diagnostic rule needs.
    """

    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    ERROR = "error"


#: Probe kinds that a monitoring target may use today.
SUPPORTED_PROBE_TYPES: frozenset[ProbeType] = frozenset(
    {ProbeType.ICMP, ProbeType.TCP, ProbeType.HTTP}
)


class ObservationSource(StrEnum):
    """Where a piece of data came from. Used to keep evidence attributable."""

    ARP = "arp"
    ICMP = "icmp"
    NMAP = "nmap"
    MDNS = "mdns"
    TCP = "tcp"
    HTTP = "http"
    SNMP = "snmp"
    MANUAL = "manual"


class IncidentStatus(StrEnum):
    """Where an incident sits in its lifecycle."""

    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    REOPENED = "reopened"


#: Transitions the API is allowed to perform.
#:
#: Deliberately explicit rather than "anything goes": a resolved incident that
#: silently returns to `open` would destroy the record of it having been closed,
#: and `reopened` exists precisely so that recurrence stays visible as a new
#: chapter rather than an overwritten one.
INCIDENT_TRANSITIONS: dict[IncidentStatus, frozenset[IncidentStatus]] = {
    IncidentStatus.OPEN: frozenset({IncidentStatus.INVESTIGATING, IncidentStatus.RESOLVED}),
    IncidentStatus.INVESTIGATING: frozenset(
        {IncidentStatus.OPEN, IncidentStatus.RESOLVED}
    ),
    IncidentStatus.RESOLVED: frozenset({IncidentStatus.REOPENED}),
    IncidentStatus.REOPENED: frozenset(
        {IncidentStatus.INVESTIGATING, IncidentStatus.RESOLVED}
    ),
}

#: Statuses that mean "this incident is still live". Used for deduplication:
#: new evidence joins a live incident instead of creating a second one.
ACTIVE_INCIDENT_STATUSES: frozenset[IncidentStatus] = frozenset(
    {IncidentStatus.OPEN, IncidentStatus.INVESTIGATING, IncidentStatus.REOPENED}
)


class IncidentSeverity(StrEnum):
    """Five-level severity for incidents.

    Separate from `Severity` on purpose: events use a coarse three-level scale
    (info/warning/critical) because they describe a single observation, while an
    incident aggregates evidence and needs the extra resolution to be triaged.
    """

    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


#: Numeric rank so severities can be compared and sorted deterministically.
INCIDENT_SEVERITY_RANK: dict[IncidentSeverity, int] = {
    IncidentSeverity.INFO: 0,
    IncidentSeverity.LOW: 1,
    IncidentSeverity.MEDIUM: 2,
    IncidentSeverity.HIGH: 3,
    IncidentSeverity.CRITICAL: 4,
}


class IncidentGroup(StrEnum):
    """The class of condition an incident groups.

    The grouping key is `(scope, group)` — see `app/services/incidents.py`. Two
    different rules that describe the same underlying condition share a group on
    purpose: TCP and HTTP failures on one device both land in `service`, and
    latency and packet loss both land in `performance`, because splitting them
    would produce several incidents for one problem.
    """

    REACHABILITY = "reachability"
    PERFORMANCE = "performance"
    SERVICE = "service"
    INTERMITTENT = "intermittent"
    NETWORK = "network"


class FindingCategory(StrEnum):
    """What the finding is about."""

    DEVICE = "device"
    SERVICE = "service"
    NETWORK = "network"


class StatementType(StrEnum):
    """How much the finding claims.

    This is the evidence-honesty axis of NetGuard, so it is stored explicitly:

    * `OBSERVED_FACT` — directly supported by recorded measurements.
    * `HYPOTHESIS` — an explanation inferred from several observations.
    * `UNKNOWN` — the system does not have enough evidence to say anything.

    A failed ICMP probe is never a `OBSERVED_FACT` that a device is offline.
    """

    OBSERVED_FACT = "observed_fact"
    HYPOTHESIS = "hypothesis"
    UNKNOWN = "unknown"


class EvidenceStrength(StrEnum):
    """How strong the evidence behind a finding is.

    `INSUFFICIENT` is a first-class value, not an error: it is how the engine
    says "do not act on this" without pretending the question was answered.
    """

    INSUFFICIENT = "insufficient"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


#: Ordering so a report can be summarised by its weakest link when needed.
EVIDENCE_STRENGTH_RANK: dict[EvidenceStrength, int] = {
    EvidenceStrength.INSUFFICIENT: 0,
    EvidenceStrength.LOW: 1,
    EvidenceStrength.MEDIUM: 2,
    EvidenceStrength.HIGH: 3,
}


class EvidenceKind(StrEnum):
    """What an evidence reference points at."""

    EVENT = "event"
    METRIC = "metric"
    DEVICE = "device"


# ---------------------------------------------------------------------------
# Phase 6: automations, approvals, notifications, audit
# ---------------------------------------------------------------------------


class RiskLevel(StrEnum):
    """How much damage an approved action could do if it misbehaves.

    Phase 6 actions are all simulated, so every risk here is *design* risk:
    what the action would mean when a real implementation replaces the
    simulation. The level drives notification severity and the urgency an
    approver should bring.
    """

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


RISK_RANK: dict[RiskLevel, int] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
}


#: Severity attached to the notification about a pending approval, by risk.
RISK_NOTIFICATION_SEVERITY: dict[RiskLevel, Severity] = {
    RiskLevel.LOW: Severity.INFO,
    RiskLevel.MEDIUM: Severity.WARNING,
    RiskLevel.HIGH: Severity.CRITICAL,
}


class TriggerKind(StrEnum):
    """What kind of signal a policy reacts to."""

    INCIDENT_OPENED = "incident_opened"
    MONITORING_EVENT = "monitoring_event"


class RunStatus(StrEnum):
    """Where an automation run sits in its lifecycle.

    The full lifecycle:

        PENDING_APPROVAL -> APPROVED -> EXECUTING -> SUCCEEDED / FAILED

    with the three terminal branches that stop a run without executing it:

        PENDING_APPROVAL -> REJECTED   (a human said no)
        PENDING_APPROVAL -> EXPIRED    (no decision before the TTL ran out)
        PENDING_APPROVAL|APPROVED|EXECUTING -> CANCELLED (human abort)

    `APPROVED` is deliberately not terminal: approval grants the *right* to
    execute, but a separate explicit step performs the execution. Nothing in
    the system moves a run from `APPROVED` to `EXECUTING` on its own.
    """

    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


#: Transitions the approval/execution service is allowed to perform.
#:
#: Anything not listed here is refused, which is what makes duplicate
#: approvals, double execution and "execute an expired request" impossible by
#: construction rather than by convention.
RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING_APPROVAL: frozenset(
        {RunStatus.APPROVED, RunStatus.REJECTED, RunStatus.EXPIRED, RunStatus.CANCELLED}
    ),
    RunStatus.APPROVED: frozenset({RunStatus.EXECUTING, RunStatus.CANCELLED}),
    RunStatus.EXECUTING: frozenset(
        {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.REJECTED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
    RunStatus.EXPIRED: frozenset(),
}

#: Statuses in which a run is still going to be decided or executed. Used for
#: duplicate-trigger suppression: while one of these exists for a policy and a
#: trigger reference, a new signal for the same pair does not create a second
#: run (it would only produce a duplicate approval queue entry).
RUN_ACTIVE_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.PENDING_APPROVAL, RunStatus.APPROVED, RunStatus.EXECUTING}
)

#: Statuses from which nothing ever happens again. A run in a terminal status
#: can be read, but no transition, approval or execution will ever touch it.
RUN_TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.REJECTED,
        RunStatus.CANCELLED,
        RunStatus.EXPIRED,
    }
)


class NotificationCategory(StrEnum):
    """What a notification is about."""

    AUTOMATION = "automation"
    APPROVAL = "approval"
    INCIDENT = "incident"
    MONITORING = "monitoring"
    SYSTEM = "system"


class AuditOutcome(StrEnum):
    """How the audited operation ended."""

    OK = "ok"
    ERROR = "error"
    DENIED = "denied"


#: The complete outcome vocabulary, used by the API to validate filters.
AUDIT_OUTCOMES: frozenset[AuditOutcome] = frozenset(
    {AuditOutcome.OK, AuditOutcome.ERROR, AuditOutcome.DENIED}
)


#: Three-level severity ordering for events (info < warning < critical).
SEVERITY_RANK: dict[Severity, int] = {
    Severity.INFO: 0,
    Severity.WARNING: 1,
    Severity.CRITICAL: 2,
}
