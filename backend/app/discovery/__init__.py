"""Network discovery.

Public surface of the package: domain types, exceptions, parsers and scanners.
Deliberately does not export a singleton scanner — construction depends on
configuration, which belongs to the caller.
"""

from __future__ import annotations

from app.discovery.errors import (
    DiscoveryDisabledError,
    DiscoveryError,
    DiscoveryParseError,
    ScanFailedError,
)
from app.discovery.models import DiscoveredHost, ScanReport, merge_hosts
from app.discovery.parsers import normalize_mac, parse_arp_table, parse_nmap_xml
from app.discovery.scanners import (
    ArpScanner,
    LiveDiscoveryScanner,
    NmapScanner,
    Scanner,
    SimulatedScanner,
    build_scanner,
)

__all__ = [
    "ArpScanner",
    "DiscoveredHost",
    "DiscoveryDisabledError",
    "DiscoveryError",
    "DiscoveryParseError",
    "LiveDiscoveryScanner",
    "NmapScanner",
    "ScanFailedError",
    "ScanReport",
    "Scanner",
    "SimulatedScanner",
    "build_scanner",
    "merge_hosts",
    "normalize_mac",
    "parse_arp_table",
    "parse_nmap_xml",
]
