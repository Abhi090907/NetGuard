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
    DEVICE_OFFLINE = "DEVICE_OFFLINE"
    DEVICE_DISAPPEARED = "DEVICE_DISAPPEARED"
    DEVICE_ADDRESS_CHANGED = "DEVICE_ADDRESS_CHANGED"
    SCAN_STARTED = "SCAN_STARTED"
    SCAN_COMPLETED = "SCAN_COMPLETED"
    SCAN_FAILED = "SCAN_FAILED"
    INCIDENT_OPENED = "INCIDENT_OPENED"
    INCIDENT_RESOLVED = "INCIDENT_RESOLVED"
    AUTOMATION_REQUESTED = "AUTOMATION_REQUESTED"
    AUTOMATION_EXECUTED = "AUTOMATION_EXECUTED"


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
