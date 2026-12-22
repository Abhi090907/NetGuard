"""Scanners: the only code in NetGuard that talks to a network.

Three implementations behind one interface:

* `SimulatedScanner` — reads a JSON fixture. Performs **zero** network I/O.
* `ArpScanner` — reads the local ARP cache (`arp -a`).
* `NmapScanner` — runs `nmap -sn` against an authorised CIDR.
* `LiveDiscoveryScanner` — runs both and merges the results.

Nothing in this module is invoked by the test suite against a real network; the
tests exercise `SimulatedScanner` and the parsers only.
"""

from __future__ import annotations

import ipaddress
import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.discovery.errors import DiscoveryDisabledError, DiscoveryParseError, ScanFailedError
from app.discovery.models import DiscoveredHost, ScanReport, merge_hosts
from app.discovery.parsers import normalize_mac, parse_arp_table, parse_nmap_xml
from app.models.enums import DeviceKind, ObservationSource

logger = get_logger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE = BACKEND_ROOT / "fixtures" / "simulated_scan.json"


@runtime_checkable
class Scanner(Protocol):
    """Anything that can produce a `ScanReport`."""

    mode: str

    def scan(self) -> ScanReport: ...


def _build_report(
    mode: str,
    started_at: datetime,
    hosts: list[DiscoveredHost],
    *,
    warnings: list[str] | None = None,
) -> ScanReport:
    summary: dict[str, int] = {}
    for host in hosts:
        summary[host.source.value] = summary.get(host.source.value, 0) + 1

    return ScanReport(
        mode=mode,
        started_at=started_at,
        finished_at=utcnow(),
        hosts=tuple(hosts),
        source_summary=summary,
        warnings=tuple(warnings or ()),
    )


class SimulatedScanner:
    """Loads a scan result from a fixture file.

    Exists so the inventory pipeline, API and (later) the dashboard can be built
    and demonstrated without touching a real network. Every report it produces
    is stamped `mode="simulated"`, and the API echoes that back, so simulated
    data can never be mistaken for a real observation.
    """

    mode = "simulated"

    def __init__(self, fixture_path: Path | None = None) -> None:
        self.fixture_path = fixture_path or DEFAULT_FIXTURE

    def scan(self) -> ScanReport:
        started_at = utcnow()

        if not self.fixture_path.exists():
            raise ScanFailedError(f"simulation fixture not found: {self.fixture_path}")

        try:
            payload = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DiscoveryParseError(f"simulation fixture is not valid JSON: {exc}") from exc

        raw_hosts = payload.get("hosts")
        if not isinstance(raw_hosts, list):
            raise DiscoveryParseError("simulation fixture must contain a 'hosts' array")

        hosts: list[DiscoveredHost] = []
        for index, entry in enumerate(raw_hosts):
            if not isinstance(entry, dict):
                raise DiscoveryParseError(f"host #{index} in fixture is not an object")

            ip_address = entry.get("ip_address")
            if not ip_address:
                raise DiscoveryParseError(f"host #{index} in fixture has no ip_address")

            try:
                ipaddress.IPv4Address(ip_address)
            except ValueError as exc:
                raise DiscoveryParseError(
                    f"host #{index} has an invalid ip_address: {ip_address!r}"
                ) from exc

            ports = entry.get("open_ports") or []

            inferred_kind: DeviceKind | None = None
            raw_kind = entry.get("device_kind")
            if raw_kind:
                try:
                    inferred_kind = DeviceKind(str(raw_kind))
                except ValueError as exc:
                    raise DiscoveryParseError(
                        f"host #{index} has an unknown device_kind: {raw_kind!r}"
                    ) from exc

            hosts.append(
                DiscoveredHost(
                    ip_address=ip_address,
                    mac_address=normalize_mac(entry.get("mac_address")),
                    hostname=entry.get("hostname") or None,
                    vendor=entry.get("vendor") or None,
                    is_gateway=bool(entry.get("is_gateway", False)),
                    source=ObservationSource.MANUAL,
                    open_ports=tuple(sorted(int(port) for port in ports)),
                    inferred_kind=inferred_kind,
                    evidence={"simulated": True, "fixture": self.fixture_path.name},
                )
            )

        warnings = ["simulated discovery: results come from a fixture, not the network"]
        warnings.extend(str(item) for item in payload.get("warnings", []))

        return _build_report(self.mode, started_at, hosts, warnings=warnings)


class ArpScanner:
    """Reads the operating system's ARP cache.

    Only ever invoked in `live` mode. The ARP cache reflects what this host has
    recently talked to on its own link, which is why it is a discovery source
    rather than network-wide truth.
    """

    mode = "live"

    def __init__(self, arp_path: str = "arp", timeout_seconds: int = 30) -> None:
        self.arp_path = arp_path
        self.timeout_seconds = timeout_seconds

    def scan(self) -> ScanReport:
        started_at = utcnow()

        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [self.arp_path, "-a"],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
                shell=False,
            )
        except FileNotFoundError as exc:
            raise ScanFailedError(f"'{self.arp_path}' is not available on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise ScanFailedError(f"'{self.arp_path} -a' timed out") from exc

        if completed.returncode != 0:
            raise ScanFailedError(
                f"'{self.arp_path} -a' exited {completed.returncode}: "
                f"{completed.stderr.strip()[:200]}"
            )

        hosts = parse_arp_table(completed.stdout)
        logger.info("arp scan complete", extra={"hosts": len(hosts)})
        return _build_report(self.mode, started_at, hosts)


class NmapScanner:
    """Runs `nmap -sn` (ping scan) against an authorised CIDR.

    `-sn` is used deliberately: host discovery without port scanning is the
    least intrusive way to learn which addresses are occupied.
    """

    mode = "live"

    def __init__(
        self,
        network_cidr: str,
        nmap_path: str = "nmap",
        timeout_seconds: int = 120,
        max_hosts: int = 1024,
    ) -> None:
        self.network_cidr = network_cidr
        self.nmap_path = nmap_path
        self.timeout_seconds = timeout_seconds
        self.max_hosts = max_hosts

    def _validate_scope(self) -> None:
        try:
            network = ipaddress.ip_network(self.network_cidr, strict=False)
        except ValueError as exc:
            raise ScanFailedError(f"invalid network_cidr: {self.network_cidr!r}") from exc

        if not network.is_private:
            raise ScanFailedError(f"refusing to scan a non-private range: {network}")
        if network.num_addresses > self.max_hosts:
            raise ScanFailedError(
                f"refusing to scan {network}: {network.num_addresses} addresses exceeds "
                f"discovery_max_hosts={self.max_hosts}"
            )

    def scan(self) -> ScanReport:
        self._validate_scope()
        started_at = utcnow()

        argv = [self.nmap_path, "-sn", "-oX", "-", str(self.network_cidr)]
        logger.info("nmap scan starting", extra={"argv": argv})

        try:
            completed = subprocess.run(  # noqa: S603 - argv list, shell=False
                argv,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
                shell=False,
            )
        except FileNotFoundError as exc:
            raise ScanFailedError(
                f"nmap not found at '{self.nmap_path}'; install it or set NMAP_PATH"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ScanFailedError(
                f"nmap scan of {self.network_cidr} exceeded {self.timeout_seconds}s"
            ) from exc

        if completed.returncode != 0:
            raise ScanFailedError(
                f"nmap exited {completed.returncode}: {completed.stderr.strip()[:200]}"
            )

        hosts = parse_nmap_xml(completed.stdout)
        logger.info("nmap scan complete", extra={"hosts": len(hosts)})
        return _build_report(self.mode, started_at, hosts)


class LiveDiscoveryScanner:
    """ARP plus Nmap, merged.

    ARP contributes hardware addresses (which Nmap often cannot resolve without
    privileges); Nmap contributes hostnames and liveness for hosts that do not
    answer ARP. Neither is complete on its own.
    """

    mode = "live"

    def __init__(self, arp_scanner: ArpScanner, nmap_scanner: NmapScanner) -> None:
        self.arp_scanner = arp_scanner
        self.nmap_scanner = nmap_scanner

    def scan(self) -> ScanReport:
        started_at = utcnow()
        hosts: list[DiscoveredHost] = []
        warnings: list[str] = []

        # A failure in one source must not discard the other's observations.
        try:
            arp_report = self.arp_scanner.scan()
            hosts.extend(arp_report.hosts)
        except ScanFailedError as exc:
            warnings.append(f"arp source unavailable: {exc}")

        try:
            nmap_report = self.nmap_scanner.scan()
            hosts.extend(nmap_report.hosts)
        except ScanFailedError as exc:
            warnings.append(f"nmap source unavailable: {exc}")

        if not hosts and len(warnings) == 2:
            raise ScanFailedError("; ".join(warnings))

        return _build_report(self.mode, started_at, merge_hosts(hosts), warnings=warnings)


def build_scanner(settings: Settings) -> Scanner:
    """Select a scanner for the configured mode.

    Raises `DiscoveryDisabledError` with an actionable reason rather than
    silently returning an empty report, so the API can answer 409 instead of
    implying "the network has no devices".
    """
    blocker = settings.discovery_blocker
    if blocker is not None:
        raise DiscoveryDisabledError(blocker)

    if settings.discovery_mode == "simulated":
        fixture = Path(settings.discovery_fixture) if settings.discovery_fixture else None
        return SimulatedScanner(fixture)

    arp_scanner = ArpScanner(settings.arp_path, timeout_seconds=settings.scan_timeout_seconds)
    nmap_scanner = NmapScanner(
        network_cidr=settings.network_cidr,
        nmap_path=settings.nmap_path,
        timeout_seconds=settings.scan_timeout_seconds,
        max_hosts=settings.discovery_max_hosts,
    )
    return LiveDiscoveryScanner(arp_scanner, nmap_scanner)
