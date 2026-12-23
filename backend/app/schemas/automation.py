"""Automation and approval API models.

Reads mirror the ORM rows 1:1 (`from_attributes=True`); requests carry only
what the operator may set. Every read exposes the approval/execution metadata
who/when/comment because that is the point of the subsystem: the queue must
answer "what does it want to do, why, who said yes, and what happened".
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import (
    RiskLevel,
    RunStatus,
    TriggerKind,
)
from app.schemas.common import UTCDateTime

# ---------------------------------------------------------------------------
# Status / catalogue
# ---------------------------------------------------------------------------


class AutomationStatusResponse(BaseModel):
    engine_enabled: bool
    engine_blocker: str | None = None
    approval_ttl_seconds: int
    actions_registered: int
    policies_total: int
    policies_enabled: int
    pending_approvals: int
    awaiting_execution: int
    runs_by_status: dict[str, int]
    recently_expired: int = 0


class ActionFieldRead(BaseModel):
    type: str
    required: bool
    default: Any = None


class ActionCatalogEntry(BaseModel):
    action_type: str
    label: str
    description: str
    expected_effect: str
    default_risk: RiskLevel
    allowed_risks: list[RiskLevel]
    config_fields: dict[str, ActionFieldRead]


class ActionCatalogResponse(BaseModel):
    """The registry as a policy may use it. Nothing else can be executed."""

    actions: list[ActionCatalogEntry]
    note: str = (
        "Every automation action is predefined and simulated in Phase 6. "
        "There is no arbitrary command execution; a future action type must be "
        "registered in code with its own validated parameters and risk level."
    )


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


class PolicyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    description: str = Field(default="", max_length=4000)
    trigger_kind: TriggerKind
    trigger_config: dict[str, Any] = Field(
        default_factory=dict,
        examples=[
            {"group_classes": ["reachability"], "min_severity": "high"},
            {"event_types": ["TCP_CHECK_FAILED", "HTTP_CHECK_FAILED"]},
        ],
    )
    action_type: str
    action_config: dict[str, Any] = Field(default_factory=dict)
    risk_level: RiskLevel = RiskLevel.LOW
    # Accepted for forward compatibility; Phase 6 always stores True.
    requires_approval: bool = True


class PolicyUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    description: str = Field(default="", max_length=4000)
    trigger_kind: TriggerKind
    trigger_config: dict[str, Any] = Field(default_factory=dict)
    action_type: str
    action_config: dict[str, Any] = Field(default_factory=dict)
    risk_level: RiskLevel = RiskLevel.LOW


class PolicyEnabledUpdate(BaseModel):
    enabled: bool


class PolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str
    enabled: bool
    trigger_kind: TriggerKind
    trigger_config: dict[str, Any]
    action_type: str
    action_config: dict[str, Any]
    risk_level: RiskLevel
    requires_approval: bool
    created_at: UTCDateTime
    updated_at: UTCDateTime


class PolicyListResponse(BaseModel):
    total: int
    count: int
    limit: int
    offset: int
    items: list[PolicyRead]


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


class RunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    policy_id: uuid.UUID | None
    policy_name: str
    status: RunStatus
    trigger_kind: TriggerKind
    trigger_ref: str
    trigger_summary: str
    action_type: str
    action_config: dict[str, Any]
    risk_level: RiskLevel
    reason: str
    expected_effect: str
    requested_at: UTCDateTime
    expires_at: UTCDateTime
    approved_by: str | None = None
    approved_at: UTCDateTime | None = None
    approval_comment: str | None = None
    rejected_by: str | None = None
    rejected_at: UTCDateTime | None = None
    rejection_comment: str | None = None
    executed_by: str | None = None
    executed_at: UTCDateTime | None = None
    finished_at: UTCDateTime | None = None
    duration_ms: float | None = None
    result: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    error: str | None = None
    cancelled_by: str | None = None
    cancelled_at: UTCDateTime | None = None
    cancellation_reason: str | None = None
    device_id: uuid.UUID | None = None
    incident_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None


class RunListResponse(BaseModel):
    total: int
    count: int
    limit: int
    offset: int
    items: list[RunRead]


class ApprovalDecision(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


class ApprovalDecisionRead(RunRead):
    """A decision plus what the approver needed to decide it."""

    pass


class ApprovalQueueResponse(BaseModel):
    """Pending approvals, soonest-expiring first."""

    count: int
    items: list[ApprovalDecisionRead]


class ManualTriggerRequest(BaseModel):
    reason: str = Field(default="", max_length=1000)


class CancelRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    occurred_at: UTCDateTime
    created_at: UTCDateTime
    event_type: str
    action: str
    actor: str
    entity_type: str
    entity_id: str | None = None
    outcome: str
    details: dict[str, Any]
    correlation_id: str | None = None


class AuditListResponse(BaseModel):
    """Read-only history. There is no API that edits or deletes these rows."""

    total: int
    count: int
    limit: int
    offset: int
    items: list[AuditEventRead]


class AuditEventTypeCatalog(BaseModel):
    """The closed vocabulary of audit event types, for building filters."""

    event_types: list[str]
    outcomes: list[str]
    entity_types: list[str]
