"""Investigation orchestration.

`investigate()` is a pure function of an `EvidenceContext`: it runs the device
rules, then the correlation rules, orders the result deterministically and
describes it. Persistence, incident handling and HTTP live elsewhere.

Ordering is fixed (category, then device label, then rule id) so that two runs
over the same evidence produce byte-identical report content — the property the
reproducibility test asserts.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.diagnostics.context import EvidenceContext
from app.diagnostics.correlation import run_correlation_rules
from app.diagnostics.rules import network_unknown_finding, run_device_rules
from app.diagnostics.types import RULES_VERSION, Finding
from app.models import (
    EVIDENCE_STRENGTH_RANK,
    EvidenceStrength,
    FindingCategory,
    StatementType,
)

#: Fixed ordering for report content.
_CATEGORY_ORDER = {
    FindingCategory.DEVICE: 0,
    FindingCategory.SERVICE: 1,
    FindingCategory.NETWORK: 2,
}

#: Limitations that hold for every investigation, whatever it found.
GLOBAL_LIMITATIONS = (
    "Diagnostics are rule-based and deterministic; they explain recorded evidence "
    "and do not predict future behaviour.",
    "No new probes, scans or router interactions are performed by an investigation.",
    "Absence of a finding means the rules found nothing to report, not that the "
    "device is healthy.",
    "NetGuard has no topology, configuration or credential access; causes are "
    "inferred from reachability and timing only.",
)


@dataclass(frozen=True, slots=True)
class Investigation:
    """The complete, ordered result of one diagnostic pass."""

    context: EvidenceContext
    findings: tuple[Finding, ...]
    summary: str
    evidence_strength: EvidenceStrength
    limitations: tuple[str, ...]

    @property
    def rules_version(self) -> str:
        return RULES_VERSION

    @property
    def parameters(self) -> dict[str, object]:
        return self.context.thresholds.as_parameters()

    def by_rule(self, rule_id: str) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.rule_id == rule_id)

    def actionable(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.is_actionable)

    def counts(self) -> dict[str, int]:
        return {
            "observed_fact": sum(
                1
                for finding in self.findings
                if finding.statement_type is StatementType.OBSERVED_FACT
            ),
            "hypothesis": sum(
                1
                for finding in self.findings
                if finding.statement_type is StatementType.HYPOTHESIS
            ),
            "unknown": sum(
                1
                for finding in self.findings
                if finding.statement_type is StatementType.UNKNOWN
            ),
        }


def _sort_key(finding: Finding) -> tuple[int, str, str, str]:
    return (
        _CATEGORY_ORDER[finding.category],
        finding.device_label or "",
        finding.rule_id,
        finding.title,
    )


def _overall_strength(findings: tuple[Finding, ...]) -> EvidenceStrength:
    """Strongest strength among findings that actually make a claim."""
    ranked = [
        finding.evidence_strength
        for finding in findings
        if finding.statement_type is not StatementType.UNKNOWN
    ]
    if not ranked:
        return EvidenceStrength.INSUFFICIENT
    return max(ranked, key=lambda strength: EVIDENCE_STRENGTH_RANK[strength])


def _summary(ctx: EvidenceContext, findings: tuple[Finding, ...]) -> str:
    facts = sum(1 for f in findings if f.statement_type is StatementType.OBSERVED_FACT)
    hypotheses = sum(1 for f in findings if f.statement_type is StatementType.HYPOTHESIS)
    unknowns = sum(1 for f in findings if f.statement_type is StatementType.UNKNOWN)
    devices = ctx.device_count
    monitored = len(ctx.devices_with_evidence())

    if devices == 0:
        # "0 devices, 0 findings" would read like a clean bill of health. Say
        # plainly that there was nothing to examine.
        return (
            f"No devices in scope for this investigation "
            f"({ctx.window_start.isoformat()} to {ctx.window_end.isoformat()}). "
            "No conclusion can be drawn until the inventory is populated or the "
            "scope is widened."
        )

    head = (
        f"Investigated {devices} device(s) over {ctx.thresholds.window_seconds}s "
        f"({ctx.window_start.isoformat()} to {ctx.window_end.isoformat()}); "
        f"{monitored} had usable measurements."
    )

    if not findings:
        return (
            f"{head} No rule produced a finding: no condition in the window exceeded "
            "its threshold. This is not a statement that everything is healthy."
        )

    body = f"{facts} observed fact(s), {hypotheses} hypothesis(es), {unknowns} unknown(s)."

    strong = [f for f in findings if f.is_actionable]
    if strong:
        labels = sorted({f.device_label or "network" for f in strong})
        body += f" Attention warranted for: {', '.join(labels[:5])}"
        if len(labels) > 5:
            body += f" and {len(labels) - 5} more"
        body += "."

    return f"{head} {body}"


def investigate(ctx: EvidenceContext) -> Investigation:
    """Run every rule and assemble the ordered result."""
    findings = run_device_rules(ctx) + run_correlation_rules(ctx)

    unknown = network_unknown_finding(ctx)
    if unknown is not None:
        findings.append(unknown)

    ordered = tuple(sorted(findings, key=_sort_key))

    return Investigation(
        context=ctx,
        findings=ordered,
        summary=_summary(ctx, ordered),
        evidence_strength=_overall_strength(ordered),
        limitations=GLOBAL_LIMITATIONS,
    )


__all__ = ["GLOBAL_LIMITATIONS", "Investigation", "investigate"]
