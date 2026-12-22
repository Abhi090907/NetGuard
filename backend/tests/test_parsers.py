"""Parser tests.

Every input here is a synthetic fixture committed to the repository. No test in
this file touches a network, spawns nmap, or reads the real ARP cache.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.discovery.errors import DiscoveryParseError
from app.discovery.models import DiscoveredHost, merge_hosts
from app.discovery.parsers import normalize_mac, parse_arp_table, parse_nmap_xml
from app.models.enums import ObservationSource

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def nmap_xml() -> str:
    return (FIXTURES / "nmap_sample.xml").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def arp_text() -> str:
    return (FIXTURES / "arp_windows_sample.txt").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# MAC normalisation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("AA:BB:CC:DD:EE:FF", "aa:bb:cc:dd:ee:ff"),
        ("aa-bb-cc-dd-ee-ff", "aa:bb:cc:dd:ee:ff"),
        ("A4-2B-B0-11-22-33", "a4:2b:b0:11:22:33"),
        ("aabb.ccdd.eeff", "aa:bb:cc:dd:ee:ff"),
        ("aabbccddeeff", "aa:bb:cc:dd:ee:ff"),
        ("  aa:bb:cc:dd:ee:ff  ", "aa:bb:cc:dd:ee:ff"),
    ],
)
def test_normalize_mac_accepts_common_formats(raw: str, expected: str) -> None:
    assert normalize_mac(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [None, "", "   ", "not-a-mac", "aa:bb:cc:dd:ee", "zz:bb:cc:dd:ee:ff", "aa:bb:cc:dd:ee:ff:00"],
)
def test_normalize_mac_rejects_invalid_values(raw: str | None) -> None:
    """Invalid MACs must become None, never a malformed string.

    The database enforces a 17-character format, so a parser that passed junk
    through would fail at INSERT time with an opaque constraint error.
    """
    assert normalize_mac(raw) is None


# ---------------------------------------------------------------------------
# ARP table parsing
# ---------------------------------------------------------------------------


def test_arp_parse_extracts_real_devices(arp_text: str) -> None:
    hosts = parse_arp_table(arp_text)
    ips = {host.ip_address for host in hosts}

    assert ips == {"192.168.1.1", "192.168.1.24", "192.168.1.42", "192.168.192.1"}


def test_arp_parse_excludes_multicast_broadcast_and_invalid_rows(arp_text: str) -> None:
    """Multicast rows are not devices.

    Counting 224.0.0.22 and the broadcast address as inventory would inflate the
    device count and make the dashboard wrong.
    """
    hosts = parse_arp_table(arp_text)
    ips = {host.ip_address for host in hosts}

    assert "224.0.0.22" not in ips
    assert "224.0.0.251" not in ips
    assert "239.255.255.250" not in ips
    assert "192.168.1.255" not in ips
    assert "192.168.192.255" not in ips
    # Present with type 'invalid' and an all-zero MAC.
    assert "192.168.1.57" not in ips


def test_arp_parse_normalises_mac_to_lowercase_colon_form(arp_text: str) -> None:
    hosts = {host.ip_address: host for host in parse_arp_table(arp_text)}

    assert hosts["192.168.1.1"].mac_address == "a4:2b:b0:11:22:33"
    assert hosts["192.168.1.42"].mac_address == "44:07:0b:fe:dc:ba"


def test_arp_parse_marks_source_as_arp(arp_text: str) -> None:
    for host in parse_arp_table(arp_text):
        assert host.source is ObservationSource.ARP


def test_arp_parse_handles_empty_input() -> None:
    assert parse_arp_table("") == []


def test_arp_parse_supports_linux_format() -> None:
    text = (
        "? (192.168.1.1) at a4:2b:b0:11:22:33 [ether] on eth0\n"
        "? (192.168.1.9) at <incomplete> on eth0\n"
    )
    hosts = parse_arp_table(text)

    assert len(hosts) == 1
    assert hosts[0].ip_address == "192.168.1.1"
    assert hosts[0].mac_address == "a4:2b:b0:11:22:33"


# ---------------------------------------------------------------------------
# Nmap XML parsing
# ---------------------------------------------------------------------------


def test_nmap_parse_returns_only_hosts_that_are_up(nmap_xml: str) -> None:
    hosts = parse_nmap_xml(nmap_xml)
    ips = {host.ip_address for host in hosts}

    assert ips == {"192.168.1.1", "192.168.1.24", "192.168.1.57"}
    assert "192.168.1.99" not in ips, "a host nmap reports as down is not inventory"


def test_nmap_parse_extracts_mac_vendor_and_hostname(nmap_xml: str) -> None:
    hosts = {host.ip_address: host for host in parse_nmap_xml(nmap_xml)}
    router = hosts["192.168.1.1"]

    assert router.mac_address == "a4:2b:b0:11:22:33", "uppercase XML MAC must be normalised"
    assert router.vendor == "TP-Link"
    assert router.hostname == "router.lan"
    assert router.source is ObservationSource.NMAP


def test_nmap_parse_keeps_only_open_ports(nmap_xml: str) -> None:
    hosts = {host.ip_address: host for host in parse_nmap_xml(nmap_xml)}

    assert hosts["192.168.1.1"].open_ports == (80, 443)
    assert 8080 not in hosts["192.168.1.1"].open_ports, "closed ports are not open ports"


def test_nmap_parse_preserves_a_host_without_mac_or_hostname(nmap_xml: str) -> None:
    """A reachable host with no MAC and no hostname is still a host."""
    hosts = {host.ip_address: host for host in parse_nmap_xml(nmap_xml)}
    anonymous = hosts["192.168.1.57"]

    assert anonymous.mac_address is None
    assert anonymous.hostname is None
    assert anonymous.open_ports == ()


def test_nmap_parse_rejects_empty_output() -> None:
    with pytest.raises(DiscoveryParseError, match="empty nmap output"):
        parse_nmap_xml("")


def test_nmap_parse_rejects_malformed_xml() -> None:
    with pytest.raises(DiscoveryParseError, match="not well formed"):
        parse_nmap_xml("<nmaprun><host>")


def test_nmap_parse_handles_a_scan_with_no_hosts() -> None:
    xml = (
        '<?xml version="1.0"?><nmaprun>'
        '<runstats><hosts up="0" down="0" total="0"/></runstats>'
        "</nmaprun>"
    )
    assert parse_nmap_xml(xml) == []


# ---------------------------------------------------------------------------
# Cross-scanner merge
# ---------------------------------------------------------------------------


def test_merge_combines_arp_hardware_with_nmap_hostname() -> None:
    """ARP knows the MAC, Nmap knows the name; the result must know both."""
    arp = [
        DiscoveredHost(
            ip_address="192.168.1.1",
            mac_address="a4:2b:b0:11:22:33",
            source=ObservationSource.ARP,
        )
    ]
    nmap = [
        DiscoveredHost(
            ip_address="192.168.1.1",
            hostname="router.lan",
            open_ports=(80,),
            source=ObservationSource.NMAP,
        )
    ]

    merged = merge_hosts(arp, nmap)

    assert len(merged) == 1, "one host observed twice must not become two devices"
    assert merged[0].mac_address == "a4:2b:b0:11:22:33"
    assert merged[0].hostname == "router.lan"
    assert merged[0].open_ports == (80,)


def test_merge_does_not_erase_known_values() -> None:
    arp = [
        DiscoveredHost(
            ip_address="192.168.1.1",
            mac_address="a4:2b:b0:11:22:33",
            hostname="router.lan",
            source=ObservationSource.ARP,
        )
    ]
    nmap = [DiscoveredHost(ip_address="192.168.1.1", source=ObservationSource.NMAP)]

    merged = merge_hosts(arp, nmap)

    assert merged[0].mac_address == "a4:2b:b0:11:22:33"
    assert merged[0].hostname == "router.lan"


def test_merge_treats_different_macs_on_one_ip_as_different_devices() -> None:
    """DHCP reuse: the same address can belong to two devices over time."""
    arp = [
        DiscoveredHost(ip_address="192.168.1.50", mac_address="aa:aa:aa:aa:aa:aa"),
        DiscoveredHost(ip_address="192.168.1.50", mac_address="bb:bb:bb:bb:bb:bb"),
    ]

    assert len(merge_hosts(arp)) == 2


def test_merge_unions_open_ports() -> None:
    first = [
        DiscoveredHost(
            ip_address="192.168.1.2", open_ports=(22,), source=ObservationSource.NMAP
        )
    ]
    second = [
        DiscoveredHost(
            ip_address="192.168.1.2",
            open_ports=(80, 443),
            source=ObservationSource.NMAP,
        )
    ]

    assert merge_hosts(first, second)[0].open_ports == (22, 80, 443)


def test_merge_of_empty_groups_is_empty() -> None:
    assert merge_hosts([], []) == []
