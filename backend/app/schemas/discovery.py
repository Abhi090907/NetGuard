"""Discovery status and scan response models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.models.enums import ObservationSource


class DiscoveryStatusResponse(BaseModel):
    """Current discovery posture.

    `blocker` is a sentence, not a boolean, so an operator reading the API sees
    which setting to change instead of guessing why a scan refused to run.
    """

    mode: str
    enabled: bool
    blocker: str | None = None
    network_cidr: str | None = None
    simulated: bool
    fixture: str | None = None
    last_scan_at: datetime | None = None
    last_scan_details: dict[str, Any] | None = None


class ObservedHost(BaseModel):
    """One host as reported by the scanner, before inventory reconciliation."""

    ip_address: str
    mac_address: str | None = None
    hostname: str | None = None
    vendor: str | None = None
    is_gateway: bool = False
    source: ObservationSource
    open_ports: list[int] = Field(default_factory=list)


class ScanResponse(BaseModel):
    """Result of one scan, including what it changed.

    `mode` and `simulated` are part of the payload on purpose: a client must be
    able to tell fixture data from real observations without out-of-band
    knowledge.
    """

    mode: str
    simulated: bool
    started_at: datetime
    finished_at: datetime
    duration_ms: float
    hosts_found: int
    source_summary: dict[str, int] = Field(default_factory=dict)
    created: list[uuid.UUID] = Field(default_factory=list)
    updated: list[uuid.UUID] = Field(default_factory=list)
    disappeared: list[uuid.UUID] = Field(default_factory=list)
    hosts: list[ObservedHost] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
