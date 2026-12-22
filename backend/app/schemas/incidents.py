"""Incident and evidence response models.

`FindingSummary` deliberately excludes evidence: an incident can reference dozens
of findings, each with dozens of evidence rows, and a list endpoint should not
ship that. The full evidence is one call away at
`GET /diagnostics/findings/{finding_id}`.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import (
    EvidenceKind,
    EvidenceStrength,
    FindingCategory,
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
    StatementType,
)
from app.schemas.common import UTCDateTime


class EvidenceRead(BaseModel):
    """One cited observation, with the values read at the time."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: EvidenceKind
    reference: str = Field(description="event:<id> | metric:<id> | device:<id>")
    event_id: uuid.UUID | None = None
    metric_id: uuid.UUID | None = None
    device_id: uuid.UUID | None = None
    device_label: str | None = None
    observed_at: UTCDateTime
    summary: str
    value: float | None = None
    unit: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class EvidenceListResponse(BaseModel):
    finding_id: uuid.UUID
    total: int
    count: int
    limit: int
    offset: int
    items: list[EvidenceRead]


class FindingSummary(BaseModel):
    """A finding without its evidence rows."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    report_id: uuid.UUID
    incident_id: uuid.UUID | None = None
    device_id: uuid.UUID | None = None
    device_label: str | None = None

    rule_id: str
    category: FindingCategory
    statement_type: StatementType = Field(
        description="observed_fact (measured), hypothesis (inferred) or unknown (insufficient)"
    )
    severity: IncidentSeverity
    evidence_strength: EvidenceStrength

    title: str
    observed: str
    interpretation: str | None = None
    alternatives: list[str] = Field(default_factory=list)
    next_checks: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    observation_count: int
    first_observed_at: UTCDateTime | None = None
    last_observed_at: UTCDateTime | None = None
    group_key: str | None = None


class FindingRead(FindingSummary):
    """A finding together with everything that supports it."""

    evidence: list[EvidenceRead] = Field(default_factory=list)


class FindingListResponse(BaseModel):
    total: int
    count: int
    limit: int
    offset: int
    items: list[FindingSummary]


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    group_key: str
    group_class: IncidentGroup
    title: str
    description: str
    severity: IncidentSeverity
    status: IncidentStatus

    device_id: uuid.UUID | None = None
    device_label: str | None = None
    device_ids: list[uuid.UUID] = Field(
        default_factory=list, description="Every device this incident concerns"
    )

    opened_at: UTCDateTime
    last_observed_at: UTCDateTime
    resolved_at: UTCDateTime | None = None
    resolution_notes: str | None = None
    duration_seconds: float | None = None
    investigation_count: int
    finding_count: int = 0


class IncidentDetail(IncidentRead):
    findings: list[FindingSummary] = Field(default_factory=list)
    findings_truncated: bool = Field(
        default=False,
        description="True when older findings were omitted; page them via /diagnostics/findings",
    )
    event_ids: list[uuid.UUID] = Field(
        default_factory=list, description="Monitoring events linked to this incident"
    )


class IncidentListResponse(BaseModel):
    total: int
    count: int
    limit: int
    offset: int
    items: list[IncidentRead]


class IncidentStatusUpdate(BaseModel):
    """Move an incident to another lifecycle status."""

    status: IncidentStatus
    notes: str | None = Field(
        default=None,
        max_length=2000,
        description="Context recorded on the incident's event trail",
    )


class IncidentResolveRequest(BaseModel):
    notes: str | None = Field(
        default=None,
        max_length=2000,
        description="What was done, or why the condition is considered over",
    )


class IncidentReopenRequest(BaseModel):
    reason: str = Field(
        min_length=3,
        max_length=2000,
        description="Justification for reopening; required so reopening is never silent",
    )


class IncidentSyncRead(BaseModel):
    """What an investigation did to the incident set."""

    created: list[uuid.UUID] = Field(default_factory=list)
    updated: list[uuid.UUID] = Field(default_factory=list)
    reopened: list[uuid.UUID] = Field(default_factory=list)
    resolved: list[uuid.UUID] = Field(default_factory=list)


__all__ = [
    "EvidenceListResponse",
    "EvidenceRead",
    "FindingListResponse",
    "FindingRead",
    "FindingSummary",
    "IncidentDetail",
    "IncidentListResponse",
    "IncidentRead",
    "IncidentReopenRequest",
    "IncidentResolveRequest",
    "IncidentStatusUpdate",
    "IncidentSyncRead",
]
