"""Discovery domain types.

These are deliberately plain dataclasses, independent of SQLAlchemy and of any
particular scanner. A parser produces `DiscoveredHost` values; the inventory
service consumes them. Nothing here knows how to talk to a network.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.models.enums import DeviceKind, ObservationSource


@dataclass(frozen=True, slots=True)
class DiscoveredHost:
    """One host observed by one scanner.

    `mac_address` is the strongest local identifier available without
    credentials. Where it is absent, the host is still reported — an ARP-less or
    firewalled device is not a non-existent device.
    """

    ip_address: str
    mac_address: str | None = None
    hostname: str | None = None
    vendor: str | None = None
    is_gateway: bool = False
    source: ObservationSource = ObservationSource.ARP
    open_ports: tuple[int, ...] = ()
    # Always an inference, never a fact. None means "no evidence to classify".
    inferred_kind: DeviceKind | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def identity(self) -> str:
        """Stable key for de-duplicating observations across scanners."""
        return self.mac_address or f"ip:{self.ip_address}"


@dataclass(frozen=True, slots=True)
class ScanReport:
    """The complete result of one scan, successful or empty.

    `mode` travels with the data so a consumer can never mistake fixture output
    for a real observation.
    """

    mode: str
    started_at: datetime
    finished_at: datetime
    hosts: tuple[DiscoveredHost, ...] = ()
    source_summary: dict[str, int] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    @property
    def duration_ms(self) -> float:
        return (self.finished_at - self.started_at).total_seconds() * 1000.0

    @property
    def is_simulated(self) -> bool:
        return self.mode == "simulated"


def _same_host(left: DiscoveredHost, right: DiscoveredHost) -> bool:
    """Decide whether two observations describe the same physical host.

    When both sides have a MAC, that is decisive: a different MAC means a
    different device even if the IP matches (DHCP reuse). Otherwise the IP is the
    only link available, and it is used with the caveat that it may be recycled.
    """
    if left.mac_address and right.mac_address:
        return left.mac_address == right.mac_address
    return left.ip_address == right.ip_address


def _combine(base: DiscoveredHost, refinement: DiscoveredHost) -> DiscoveredHost:
    """Fold a later observation into an earlier one without erasing facts.

    A scanner that knows less must not blank out what another scanner found, so
    every field prefers whichever side actually has a value.
    """
    return DiscoveredHost(
        ip_address=base.ip_address or refinement.ip_address,
        mac_address=base.mac_address or refinement.mac_address,
        hostname=base.hostname or refinement.hostname,
        vendor=base.vendor or refinement.vendor,
        is_gateway=base.is_gateway or refinement.is_gateway,
        source=refinement.source,
        open_ports=tuple(sorted({*base.open_ports, *refinement.open_ports})),
        inferred_kind=base.inferred_kind or refinement.inferred_kind,
        evidence={**base.evidence, **refinement.evidence},
    )


def merge_hosts(*groups: list[DiscoveredHost] | tuple[DiscoveredHost, ...]) -> list[DiscoveredHost]:
    """Merge observations of the same host across scanners.

    Groups are ordered from least to most authoritative: later observations
    refine earlier ones (Nmap hostnames on top of ARP hardware addresses) but
    never discard them.
    """
    pending = [host for group in groups for host in group]
    claimed = [False] * len(pending)
    merged: list[DiscoveredHost] = []

    for index, host in enumerate(pending):
        if claimed[index]:
            continue

        current = host
        claimed[index] = True

        # Keep absorbing matches: an ARP row and an Nmap row for the same host
        # may be linked only indirectly through a third observation.
        absorbed = True
        while absorbed:
            absorbed = False
            for other_index, other in enumerate(pending):
                if claimed[other_index]:
                    continue
                if _same_host(current, other):
                    current = _combine(current, other)
                    claimed[other_index] = True
                    absorbed = True

        merged.append(current)

    return merged
