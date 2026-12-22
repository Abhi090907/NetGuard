"""Diagnostic domain types.

`Finding` is deliberately not a SQLAlchemy model. Rules produce plain value
objects; persistence happens later, in `app/services/diagnostics.py`. That split
means the rules can be tested exhaustively without a database, and it keeps the
question "what does the evidence support?" separate from "how is it stored?".

Three ideas are encoded in the types rather than in prose:

* `StatementType` — observed fact vs hypothesis vs unknown.
* `EvidenceStrength` — how much the evidence can bear, including `INSUFFICIENT`.
* `EvidenceRef` — a *reference* to a row plus a snapshot of what was read there,
  so a finding stays auditable after retention deletes the source.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.models.enums import (
    EvidenceKind,
    EvidenceStrength,
    FindingCategory,
    IncidentSeverity,
    StatementType,
)

#: Version of the rule set. Stored on every report so that a report produced by
#: older rules can be recognised rather than silently compared to newer output.
RULES_VERSION = "1.0"


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """One row the rule actually read, with the values it read there."""

    kind: EvidenceKind
    observed_at: datetime
    summary: str
    device_id: uuid.UUID | None = None
    device_label: str | None = None
    event_id: uuid.UUID | None = None
    metric_id: uuid.UUID | None = None
    value: float | None = None
    unit: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Finding:
    """One rule's conclusion, with everything needed to judge it."""

    rule_id: str
    category: FindingCategory
    statement_type: StatementType
    title: str
    observed: str
    severity: IncidentSeverity
    evidence_strength: EvidenceStrength

    interpretation: str | None = None
    alternatives: tuple[str, ...] = ()
    next_checks: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

    device_id: uuid.UUID | None = None
    device_label: str | None = None
    group_key: str | None = None

    evidence: tuple[EvidenceRef, ...] = ()
    #: Number of observations the finding rests on. May exceed `len(evidence)`,
    #: because evidence references are capped to keep reports readable while the
    #: count still describes the whole population.
    observation_count: int = 0

    def __post_init__(self) -> None:
        # `observation_count` describes how many observations existed; it must
        # never stand in for evidence references. A finding that claims 10
        # observations and cites none is precisely the kind of unsupported claim
        # this engine exists to prevent.
        if not self.evidence:
            raise ValueError(f"finding {self.rule_id} has no evidence")
        if self.statement_type is StatementType.UNKNOWN and self.evidence_strength is not (
            EvidenceStrength.INSUFFICIENT
        ):
            raise ValueError("an UNKNOWN finding cannot claim evidence strength")

    @property
    def is_actionable(self) -> bool:
        """Whether this finding may open or reopen an incident."""
        return (
            self.statement_type is not StatementType.UNKNOWN
            and self.evidence_strength is not EvidenceStrength.INSUFFICIENT
            and self.group_key is not None
        )

    @property
    def first_observed_at(self) -> datetime | None:
        return min((ref.observed_at for ref in self.evidence), default=None)

    @property
    def last_observed_at(self) -> datetime | None:
        return max((ref.observed_at for ref in self.evidence), default=None)

    def effective_observation_count(self) -> int:
        return self.observation_count or len(self.evidence)
