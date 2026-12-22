"""Parsers for scanner output.

Pure functions: text in, `DiscoveredHost` values out. No subprocesses, no
sockets, no clocks. That makes every branch testable against recorded fixtures,
which is exactly what Phase 2 requires.

Note on trust: the inputs here are produced by tools running on the local
machine, not by remote peers. `xml.etree` is therefore adequate; if scanner
output ever comes from an untrusted source, switch to `defusedxml`.
"""

from __future__ import annotations

import ipaddress
import re
import xml.etree.ElementTree as ET

from app.discovery.errors import DiscoveryParseError
from app.discovery.models import DiscoveredHost
from app.models.enums import ObservationSource

_MAC_CLEAN_RE = re.compile(r"[^0-9a-fA-F]")

# Windows `arp -a` row:
#   192.168.1.1           a4-2b-b0-11-22-33     dynamic
_ARP_WINDOWS_RE = re.compile(
    r"^\s*(?P<ip>\d{1,3}(?:\.\d{1,3}){3})\s+"
    r"(?P<mac>(?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2})\s+"
    r"(?P<type>\S+)",
    re.MULTILINE,
)

# Linux `arp -a` / `arp -an` row:
#   ? (192.168.1.1) at a4:2b:b0:11:22:33 [ether] on eth0
_ARP_LINUX_RE = re.compile(
    r"^\s*\S*\s*\((?P<ip>\d{1,3}(?:\.\d{1,3}){3})\)\s+at\s+"
    r"(?P<mac>(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})",
    re.MULTILINE,
)

_BROADCAST_MAC = "ff:ff:ff:ff:ff:ff"


def normalize_mac(raw: str | None) -> str | None:
    """Return a canonical lower-case colon-separated MAC, or None.

    The database stores MACs as exactly 17 characters (`aa:bb:cc:dd:ee:ff`) and
    enforces that with a check constraint, so every producer must normalise.
    Formats accepted: `aa-bb-cc-dd-ee-ff`, `aa:bb:cc:dd:ee:ff`,
    `aabb.ccdd.eeff`, `aabbccddeeff`, any case.
    """
    if not raw:
        return None

    cleaned = _MAC_CLEAN_RE.sub("", raw).lower()
    if len(cleaned) != 12:
        return None

    return ":".join(cleaned[index : index + 2] for index in range(0, 12, 2))


def _is_ignorable_address(ip: str, mac: str | None) -> bool:
    """Filter ARP noise: multicast, broadcast and the unspecified address.

    An ARP cache is full of group addresses that are not devices. Counting them
    as inventory would inflate the device list and make the dashboard lie.
    """
    if mac == _BROADCAST_MAC:
        return True
    if mac is not None and mac.startswith("01:00:5e"):
        return True  # IPv4 multicast MAC range

    try:
        address = ipaddress.IPv4Address(ip)
    except ValueError:
        return True

    return address.is_multicast or address.is_unspecified


def parse_arp_table(text: str) -> list[DiscoveredHost]:
    """Parse Windows or Linux ARP output into hosts.

    Only `dynamic` entries are accepted on Windows: `static` rows are the
    inferred broadcast/multicast entries Windows keeps permanently.
    """
    hosts: dict[str, DiscoveredHost] = {}

    for match in _ARP_WINDOWS_RE.finditer(text):
        if match.group("type").lower() != "dynamic":
            continue
        ip = match.group("ip")
        mac = normalize_mac(match.group("mac"))
        if _is_ignorable_address(ip, mac):
            continue
        hosts[mac or f"ip:{ip}"] = DiscoveredHost(
            ip_address=ip,
            mac_address=mac,
            source=ObservationSource.ARP,
            evidence={"arp_type": "dynamic"},
        )

    for match in _ARP_LINUX_RE.finditer(text):
        ip = match.group("ip")
        mac = normalize_mac(match.group("mac"))
        if _is_ignorable_address(ip, mac):
            continue
        hosts.setdefault(
            mac or f"ip:{ip}",
            DiscoveredHost(
                ip_address=ip,
                mac_address=mac,
                source=ObservationSource.ARP,
                evidence={"arp_type": "dynamic"},
            ),
        )

    return list(hosts.values())


def parse_nmap_xml(xml_text: str) -> list[DiscoveredHost]:
    """Parse `nmap -sn -oX -` output into hosts.

    Only hosts whose `<status state="up">` is reported are returned: nmap
    reports the hosts it tried and failed to reach as well, and treating those
    as discovered devices would create inventory that does not exist.
    """
    if not xml_text or not xml_text.strip():
        raise DiscoveryParseError("empty nmap output")

    try:
        root = ET.fromstring(xml_text)  # noqa: S314 - see module docstring
    except ET.ParseError as exc:
        raise DiscoveryParseError(f"nmap XML is not well formed: {exc}") from exc

    hosts: list[DiscoveredHost] = []

    for host_element in root.findall("host"):
        status_element = host_element.find("status")
        if status_element is None or status_element.get("state") != "up":
            continue

        ip_address: str | None = None
        mac_address: str | None = None
        vendor: str | None = None

        for address_element in host_element.findall("address"):
            address_type = address_element.get("addrtype")
            if address_type == "ipv4":
                ip_address = address_element.get("addr")
            elif address_type == "mac":
                mac_address = normalize_mac(address_element.get("addr"))
                vendor = address_element.get("vendor") or None

        if ip_address is None:
            # A MAC-only host cannot be placed on the network; skip rather than
            # invent an address.
            continue
        if _is_ignorable_address(ip_address, mac_address):
            continue

        hostname: str | None = None
        hostnames_element = host_element.find("hostnames")
        if hostnames_element is not None:
            for hostname_element in hostnames_element.findall("hostname"):
                name = hostname_element.get("name")
                if name:
                    hostname = name
                    break

        open_ports: list[int] = []
        for port_element in host_element.findall("./ports/port"):
            state_element = port_element.find("state")
            if state_element is None or state_element.get("state") != "open":
                continue
            port_id = port_element.get("portid")
            if port_id and port_id.isdigit():
                open_ports.append(int(port_id))

        hosts.append(
            DiscoveredHost(
                ip_address=ip_address,
                mac_address=mac_address,
                hostname=hostname,
                vendor=vendor,
                source=ObservationSource.NMAP,
                open_ports=tuple(sorted(set(open_ports))),
                evidence={"nmap_status": "up"},
            )
        )

    return hosts
