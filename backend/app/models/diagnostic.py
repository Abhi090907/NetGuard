"""Diagnostic reports, findings and the evidence that supports them.

The three tables exist to keep three different claims apart:

* **DiagnosticReport** — when an investigation ran, over what window, with what
  parameters. Storing the parameters is what makes a report reproducible.
* **DiagnosticFinding** — one rule's conclusion, tagged `OBSERVED_FACT`,
  `HYPOTHESIS` or `UNKNOWN`, with its evidence strength.
* **FindingEvidence** — pointers to the rows the rule actually read.

Evidence rows deliberately reference `events`/`metrics` **and** snapshot the
salient value (`summary`, `value`, `unit`, `observed_at`). The foreign keys use
`ON DELETE SET NULL`, so retention policies or a device deletion can remove the
source row without erasing the fact that a finding was once supported. A finding
whose evidence has been purged still reads "5 consecutive ICMP failures at
12:04", which is the whole point of an evidence trail.

Because those foreign keys null themselves on delete, there is intentionally no
CHECK constraint tying `kind` to a non-null reference: such a constraint would
fire on the cascade and turn a retention delete into an error.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column
from app.models.enums import (
    EvidenceKind,
    EvidenceStrength,
    FindingCategory,
    IncidentSeverity,
    StatementType,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


#: Devices a report covered. Scope is recorded explicitly so a report can be
#: re-run against the same set even after the inventory changes.
report_devices = sa.Table(
    "report_devices",
    Base.metadata,
    sa.Column(
        "report_id",
        sa.Uuid(),
        sa.ForeignKey("diagnostic_reports.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column(
        "device_id",
        sa.Uuid(),
        sa.ForeignKey("devices.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class DiagnosticReport(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """The record of one investigation."""

    __tablename__ = "diagnostic_reports"
    __table_args__ = (
        sa.Index("ix_diagnostic_reports_generated", "generated_at"),
        sa.Index("ix_diagnostic_reports_incident", "incident_id"),
    )

    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("incidents.id", ondelete="SET NULL"),
        doc="The incident this investigation was scoped to, when there was one.",
    )

    generated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=sa.func.now(),
    )
    window_seconds: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    window_start: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)

    summary: Mapped[str] = mapped_column(sa.Text, nullable=False, default="")
    evidence_strength: Mapped[EvidenceStrength] = mapped_column(
        enum_column(EvidenceStrength, name="report_evidence_strength"),
        nullable=False,
        default=EvidenceStrength.INSUFFICIENT,
        server_default=EvidenceStrength.INSUFFICIENT.value,
        doc="Strength of the strongest finding, or insufficient when there is none.",
    )

    rules_version: Mapped[str] = mapped_column(
        sa.String(32),
        nullable=False,
        doc="Version of the rule set that produced this report.",
    )
    parameters: Mapped[dict[str, Any]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        # NOT NULL without a server default cannot be added to a populated table;
        # new tables do not have that problem, but keeping the default explicit
        # makes raw inserts safe too.
        server_default=sa.text("'{}'"),
        doc="Thresholds and scope used, so the report can be reproduced exactly.",
    )
    limitations: Mapped[list[str]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=list,
        server_default=sa.text("'[]'"),
        doc="What this report cannot tell you.",
    )

    findings: Mapped[list["DiagnosticFinding"]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by="DiagnosticFinding.rule_id",
    )
    devices: Mapped[list["Device"]] = relationship(  # noqa: F821
        secondary=report_devices,
        lazy="selectin",
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<DiagnosticReport {self.id} findings={len(self.findings)} "
            f"window={self.window_seconds}s>"
        )


class DiagnosticFinding(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One rule's conclusion about one scope, with its evidence strength."""

    __tablename__ = "diagnostic_findings"
    __table_args__ = (
        sa.Index("ix_diagnostic_findings_report", "report_id"),
        sa.Index("ix_diagnostic_findings_device", "device_id"),
        sa.Index("ix_diagnostic_findings_rule", "rule_id"),
        sa.Index("ix_diagnostic_findings_incident", "incident_id"),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("diagnostic_reports.id", ondelete="CASCADE"),
        nullable=False,
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("incidents.id", ondelete="SET NULL"),
    )

    device_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("devices.id", ondelete="SET NULL"),
        doc="Device the finding is about; NULL for network-level findings.",
    )
    device_label: Mapped[str | None] = mapped_column(
        sa.String(255),
        doc="Snapshot of the device name; survives device deletion.",
    )

    rule_id: Mapped[str] = mapped_column(
        sa.String(64),
        nullable=False,
        doc="Stable identifier of the rule that produced this finding.",
    )
    category: Mapped[FindingCategory] = mapped_column(
        enum_column(FindingCategory, name="finding_category"),
        nullable=False,
    )
    statement_type: Mapped[StatementType] = mapped_column(
        enum_column(StatementType, name="finding_statement_type"),
        nullable=False,
    )
    severity: Mapped[IncidentSeverity] = mapped_column(
        enum_column(IncidentSeverity, name="finding_severity"),
        nullable=False,
        default=IncidentSeverity.MEDIUM,
        server_default=IncidentSeverity.MEDIUM.value,
    )
    evidence_strength: Mapped[EvidenceStrength] = mapped_column(
        enum_column(EvidenceStrength, name="finding_evidence_strength"),
        nullable=False,
    )

    title: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    observed: Mapped[str] = mapped_column(
        sa.Text,
        nullable=False,
        doc="What was directly observed, in measurement terms.",
    )
    interpretation: Mapped[str | None] = mapped_column(
        sa.Text,
        doc="The hypothesis, when one is warranted. NULL for pure observations.",
    )

    alternatives: Mapped[list[str]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=list,
        server_default=sa.text("'[]'"),
        doc="Other explanations that fit the same evidence.",
    )
    next_checks: Mapped[list[str]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=list,
        server_default=sa.text("'[]'"),
        doc="What a human could check to confirm or eliminate the hypothesis.",
    )
    limitations: Mapped[list[str]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=list,
        server_default=sa.text("'[]'"),
    )

    observation_count: Mapped[int] = mapped_column(
        sa.Integer,
        nullable=False,
        default=0,
        server_default=sa.text("0"),
        doc="Number of measurements/events the finding rests on.",
    )
    first_observed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    last_observed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    group_key: Mapped[str | None] = mapped_column(
        sa.String(128),
        doc="Incident group this finding belongs to, when it is actionable.",
    )

    report: Mapped[DiagnosticReport] = relationship(back_populates="findings")
    incident: Mapped["Incident | None"] = relationship(  # noqa: F821
        back_populates="findings"
    )
    evidence: Mapped[list["FindingEvidence"]] = relationship(
        back_populates="finding",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by="FindingEvidence.observed_at",
    )

    @property
    def is_actionable(self) -> bool:
        """Only findings with real evidence and a claim may open an incident."""
        return (
            self.statement_type is not StatementType.UNKNOWN
            and self.evidence_strength is not EvidenceStrength.INSUFFICIENT
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<DiagnosticFinding {self.rule_id} {self.statement_type.value} "
            f"strength={self.evidence_strength.value}>"
        )


class FindingEvidence(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A pointer to one row a rule read, plus the values it read there."""

    __tablename__ = "finding_evidence"
    __table_args__ = (sa.Index("ix_finding_evidence_finding", "finding_id"),)

    finding_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("diagnostic_findings.id", ondelete="CASCADE"),
        nullable=False,
    )

    kind: Mapped[EvidenceKind] = mapped_column(
        enum_column(EvidenceKind, name="evidence_kind"),
        nullable=False,
    )
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("events.id", ondelete="SET NULL")
    )
    metric_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("metrics.id", ondelete="SET NULL")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(), sa.ForeignKey("devices.id", ondelete="SET NULL")
    )
    device_label: Mapped[str | None] = mapped_column(sa.String(255))

    observed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    summary: Mapped[str] = mapped_column(
        sa.Text,
        nullable=False,
        doc="Human-readable restatement, kept so the evidence survives deletion.",
    )
    value: Mapped[float | None] = mapped_column(
        sa.Float, doc="Numeric value at read time, when the evidence was a metric."
    )
    unit: Mapped[str | None] = mapped_column(sa.String(16))
    details: Mapped[dict[str, Any]] = mapped_column(
        sa.JSON,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
        doc="Probe status and other context needed to read the value correctly.",
    )

    finding: Mapped[DiagnosticFinding] = relationship(back_populates="evidence")

    @property
    def reference(self) -> str:
        """Stable textual reference, usable even after the source row is gone.

        The prefix comes from `kind`, not from whichever pointer is still
        non-null: once a metric has been purged, calling the row a "device"
        reference would misdescribe the evidence. `…:purged` says plainly that
        the source row no longer exists while the snapshot remains.
        """
        if self.kind is EvidenceKind.EVENT:
            return f"event:{self.event_id}" if self.event_id else "event:purged"
        if self.kind is EvidenceKind.METRIC:
            return f"metric:{self.metric_id}" if self.metric_id else "metric:purged"
        return f"device:{self.device_id}" if self.device_id else "device:purged"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<FindingEvidence {self.kind.value} at={self.observed_at}>"
