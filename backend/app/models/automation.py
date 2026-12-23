"""Automation policies and runs.

The two tables split the *definition* from the *occurrence*:

* `AutomationPolicy` is what an operator configures: "when X happens, propose
  action Y". A policy never executes anything by itself.
* `AutomationRun` is one concrete occurrence: a specific incident or event
  matched a specific policy, and a proposed action now sits somewhere in the
  lifecycle `PENDING_APPROVAL -> APPROVED -> EXECUTING -> SUCCEEDED / FAILED`
  (or a terminal branch: REJECTED / CANCELLED / EXPIRED).

Durability choices, matching the rest of the codebase:

* Snapshots (`policy_name`, `risk_level`, `action_type`, `action_config`,
  `trigger_config`, `trigger_ref`) are copied from the policy and the trigger
  into the run at creation time. A later policy edit must not rewrite history;
  a run must still say what it was.
* The idempotency key is unique at the database level. Duplicate suppression is
  therefore a property of the data, not of any in-memory flag a restart would
  forget.
* References to devices/incidents/events are `SET NULL` on delete, so the
  execution record survives cleanup of the entities it was about.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import RiskLevel, RunStatus, TriggerKind


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AutomationPolicy(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A configured rule: trigger -> proposed action."""

    __tablename__ = "automation_policies"
    __table_args__ = (
        # Case-insensitive uniqueness, matching the engine's comparison:
        # "Policy" and "policy" must not coexist.
        sa.Index("uq_automation_policies_name", sa.text("lower(name)"), unique=True),
        sa.Index("ix_automation_policies_enabled", "enabled"),
    )

    name: Mapped[str] = mapped_column(
        sa.String(128),
        nullable=False,
        doc="Operator-facing, unique name of the policy.",
    )
    description: Mapped[str] = mapped_column(
        sa.Text,
        nullable=False,
        default="",
        server_default=sa.text("''"),
    )

    enabled: Mapped[bool] = mapped_column(
        sa.Boolean,
        nullable=False,
        default=False,
        server_default=sa.text("0"),
        doc="Disabled by default: creating a policy must not activate it.",
    )

    trigger_kind: Mapped[TriggerKind] = mapped_column(
        enum_column(TriggerKind, name="trigger_kind"),
        nullable=False,
    )
    trigger_config: Mapped[dict] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
        doc=(
            "Validated trigger parameters, e.g. "
            '{"group_classes": ["reachability"], "min_severity": "high"} or '
            '{"event_types": ["TCP_CHECK_FAILED"]}'
        ),
    )

    action_type: Mapped[str] = mapped_column(
        sa.String(64),
        nullable=False,
        doc="Key into the action registry (app.automations.actions).",
    )
    action_config: Mapped[dict] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
        doc="Validated action parameters (registry-enforced).",
    )

    risk_level: Mapped[RiskLevel] = mapped_column(
        enum_column(RiskLevel, name="automation_risk"),
        nullable=False,
        default=RiskLevel.LOW,
        server_default=RiskLevel.LOW.value,
    )
    requires_approval: Mapped[bool] = mapped_column(
        sa.Boolean,
        nullable=False,
        default=True,
        server_default=sa.text("1"),
        doc=(
            "Phase 6 accepts only True: every action goes through the approval "
            "gate. The column exists so a future phase can model exceptions "
            "without a schema change, but the API refuses to store False."
        ),
    )

    runs: Mapped[list["AutomationRun"]] = relationship(
        back_populates="policy",
        passive_deletes=True,
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<AutomationPolicy {self.name} enabled={self.enabled}>"


class AutomationRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One occurrence of a policy: a proposed action and its full lifecycle."""

    __tablename__ = "automation_runs"
    __table_args__ = (
        # Idempotency: the same (policy, trigger reference, attempt) can never
        # be written twice, no matter how many times the trigger fires.
        sa.UniqueConstraint("idempotency_key", name="uq_automation_runs_idempotency"),
        sa.Index("ix_automation_runs_status", "status"),
        sa.Index("ix_automation_runs_requested", "requested_at"),
        sa.Index("ix_automation_runs_policy", "policy_id"),
        sa.Index("ix_automation_runs_expires", "expires_at"),
        sa.Index("ix_automation_runs_policy_trigger", "policy_id", "trigger_ref"),
    )

    policy_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("automation_policies.id", ondelete="SET NULL"),
        doc="SET NULL so the run record outlives a deleted policy.",
    )
    policy: Mapped["AutomationPolicy | None"] = relationship(
        back_populates="runs",
    )
    policy_name: Mapped[str] = mapped_column(
        sa.String(128),
        nullable=False,
        doc="Snapshot of the policy name at trigger time.",
    )

    status: Mapped[RunStatus] = mapped_column(
        enum_column(RunStatus, name="automation_run_status"),
        nullable=False,
        default=RunStatus.PENDING_APPROVAL,
        server_default=RunStatus.PENDING_APPROVAL.value,
    )

    # -- trigger snapshot ----------------------------------------------------
    trigger_kind: Mapped[TriggerKind] = mapped_column(
        enum_column(TriggerKind, name="run_trigger_kind"),
        nullable=False,
    )
    trigger_ref: Mapped[str] = mapped_column(
        sa.String(160),
        nullable=False,
        doc=(
            "Stable identity of the trigger: 'incident:<id>' or "
            "'<device_id>:<event_type>'. The duplicate-suppression key."
        ),
    )
    trigger_summary: Mapped[str] = mapped_column(
        sa.Text,
        nullable=False,
        doc="One human-readable line: what happened that caused this run.",
    )
    trigger_config: Mapped[dict] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
        doc="Snapshot of the policy's trigger config at trigger time.",
    )

    # -- action snapshot -------------------------------------------------------
    action_type: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    action_config: Mapped[dict] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
    )
    risk_level: Mapped[RiskLevel] = mapped_column(
        enum_column(RiskLevel, name="run_risk"),
        nullable=False,
        default=RiskLevel.LOW,
        server_default=RiskLevel.LOW.value,
    )

    # -- proposal ----------------------------------------------------------------
    reason: Mapped[str] = mapped_column(
        sa.Text,
        nullable=False,
        doc="Why this action is proposed for this trigger (shown to approvers).",
    )
    expected_effect: Mapped[str] = mapped_column(
        sa.Text,
        nullable=False,
        doc="What will happen when the action runs (shown to approvers).",
    )

    idempotency_key: Mapped[str] = mapped_column(
        sa.String(255),
        nullable=False,
        doc="Unique per (policy, trigger reference, attempt).",
    )

    requested_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        doc="Approvals after this moment are refused; the run becomes EXPIRED.",
    )

    # -- approval decision -------------------------------------------------------
    approved_by: Mapped[str | None] = mapped_column(sa.String(128))
    approved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    approval_comment: Mapped[str | None] = mapped_column(sa.Text)
    rejected_by: Mapped[str | None] = mapped_column(sa.String(128))
    rejected_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    rejection_comment: Mapped[str | None] = mapped_column(sa.Text)

    # -- execution -----------------------------------------------------------------
    executed_by: Mapped[str | None] = mapped_column(sa.String(128))
    executed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    duration_ms: Mapped[float | None] = mapped_column(sa.Float)
    result: Mapped[dict | None] = mapped_column(
        sa.JSON,
        doc="Structured output of the action (never secrets).",
    )
    verification: Mapped[dict | None] = mapped_column(
        sa.JSON,
        doc="Post-action verification: did the expected effect materialise?",
    )
    error: Mapped[str | None] = mapped_column(
        sa.Text,
        doc="Human-readable failure reason when status is FAILED.",
    )

    # -- cancellation ---------------------------------------------------------------
    cancelled_by: Mapped[str | None] = mapped_column(sa.String(128))
    cancelled_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(sa.Text)

    # -- entity references (survive deletion) ---------------------------------------
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("devices.id", ondelete="SET NULL")
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="SET NULL")
    )
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("events.id", ondelete="SET NULL")
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<AutomationRun {self.idempotency_key} {self.status.value}>"
