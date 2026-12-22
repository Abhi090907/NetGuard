"""Probe selection.

The single place that decides whether monitoring touches the network. Callers ask
for "the probes" and never construct a real probe themselves, so there is no code
path in which a simulated configuration silently escalates to real traffic.
"""

from __future__ import annotations

import ipaddress

from app.core.config import Settings
from app.models.enums import ProbeType
from app.monitoring.errors import MonitoringDisabledError
from app.monitoring.models import Probe
from app.monitoring.probes import HttpProbe, IcmpProbe, TcpProbe
from app.monitoring.simulated import SimulatedProbeSet, SimulatedResponse


def build_probes(
    settings: Settings,
    *,
    overrides: dict[str, SimulatedResponse] | None = None,
) -> dict[ProbeType, Probe]:
    """Return the probes permitted by the current configuration.

    Raises `MonitoringDisabledError` rather than returning an empty mapping: an
    empty mapping would look like "there is nothing to monitor", which is a very
    different statement from "monitoring is switched off".
    """
    blocker = settings.monitoring_blocker
    if blocker is not None:
        raise MonitoringDisabledError(blocker)

    if settings.is_simulated_monitoring:
        # `overrides` is honoured only here, so a live deployment cannot be
        # steered into returning fabricated results through the API.
        return SimulatedProbeSet(overrides=overrides).probes()

    network = ipaddress.IPv4Network(settings.network_cidr, strict=False)
    return {
        ProbeType.ICMP: IcmpProbe(network, ping_path=settings.ping_path),
        ProbeType.TCP: TcpProbe(network),
        ProbeType.HTTP: HttpProbe(network),
    }


__all__ = ["build_probes"]
