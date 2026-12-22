"""Diagnostic report and investigation request/response models."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.enums import EvidenceStrength
from app.schemas.common import UTCDateTime
from app.schemas.incidents import FindingSummary, IncidentSyncRead


class ReportRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: uuid.UUID | None = Field(
        default=None, description="Set when the investigation was scoped to an incident"
    )
    generated_at: UTCDateTime
    window_seconds: int
    window_start: UTCDateTime
    window_end: UTCDateTime
    summary: str
    evidence_strength: EvidenceStrength
    rules_version: str
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Thresholds and scope used; re-running with these reproduces the report",
    )
    limitations: list[str] = Field(default_factory=list)
    device_ids: list[uuid.UUID] = Field(default_factory=list)
    finding_count: int = 0


class ReportDetail(ReportRead):
    findings: list[FindingSummary] = Field(default_factory=list)


class ReportListResponse(BaseModel):
    total: int
    count: int
    limit: int
    offset: int
    items: list[ReportRead]


class InvestigationRequest(BaseModel):
    """Parameters for a synchronous investigation.

    `window_end` is exposed so a report can be reproduced exactly: an
    investigation anchored to a fixed end time is deterministic, while one that
    always uses "now" is not.
    """

    device_ids: list[uuid.UUID] | None = Field(
        default=None,
        max_length=200,
        description="Restrict the investigation to these devices; omit for the whole inventory",
    )
    window_seconds: int | None = Field(default=None, ge=300, le=604_800)
    window_end: datetime | None = Field(
        default=None,
        description="End of the analysis window (UTC). Defaults to now.",
        examples=["2026-01-01T12:00:00Z"],
    )
    incident_id: uuid.UUID | None = Field(
        default=None,
        description="Scope the investigation to an incident's devices and attach the report to it",
    )
    create_incidents: bool | None = Field(
        default=None,
        description="Override whether actionable findings may open incidents",
    )
    auto_resolve: bool | None = Field(
        default=None,
        description="Override whether incidents with no remaining evidence are closed",
    )

    @model_validator(mode="after")
    def _check_scope(self) -> InvestigationRequest:
        if self.incident_id is not None and self.device_ids:
            raise ValueError(
                "device_ids and incident_id are mutually exclusive: an incident decides "
                "its own device scope"
            )
        return self

    def validated_window_end(self, *, now: datetime) -> datetime | None:
        """Reject a future window end, which would only ever produce empty reports."""
        if self.window_end is None:
            return None
        if self.window_end > now + timedelta(minutes=5):
            raise ValueError(
                "window_end must not be in the future; investigations analyse recorded evidence"
            )
        return self.window_end


class InvestigationResponse(BaseModel):
    """The finished report. Execution is synchronous and says so."""

    execution: Literal["synchronous"] = "synchronous"
    report: ReportDetail
    findings: list[FindingSummary] = Field(default_factory=list)
    incidents: IncidentSyncRead = Field(default_factory=IncidentSyncRead)


__all__ = [
    "InvestigationRequest",
    "InvestigationResponse",
    "ReportDetail",
    "ReportListResponse",
    "ReportRead",
]
