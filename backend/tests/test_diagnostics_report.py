"""Report-level tests: reproducibility, windowing and quiet modes.

Reproducibility is asserted at the evidence level, not just the findings level: a
report that reproduced the same conclusions from *different* rows would not be a
reproduction.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from diagnostics_helpers import T0, seed_icmp, seed_outage
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.diagnostics.thresholds import DiagnosticThresholds
from app.models import (
    DiagnosticReport,
    EvidenceStrength,
    Incident,
    StatementType,
)
from app.services.diagnostics import reproduce_report, run_investigation


def test_report_records_reproducible_parameters(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.90")
    seed_outage(db, device)
    db.commit()

    result = run_investigation(db, settings, window_seconds=1800, window_end=T0)
    db.commit()

    report = result.report
    parameters = report.parameters
    assert report.window_seconds == 1800
    assert parameters["window_seconds"] == 1800
    assert parameters["window_end"] == T0.isoformat()
    assert parameters["scope"] == "devices"
    assert str(device.id) in parameters["device_ids"]

    # Every threshold the rules read must be stored, or a replay could differ.
    for key in (
        "failure_threshold",
        "packet_loss_warning_pct",
        "latency_warning_ms",
        "min_observations",
        "flap_threshold",
        "correlation_window_seconds",
        "correlation_min_devices",
    ):
        assert key in parameters

    rebuilt = DiagnosticThresholds.from_parameters(parameters)
    assert rebuilt == DiagnosticThresholds.from_settings(settings, window_seconds=1800)


def test_reproduced_report_uses_the_same_evidence(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.91")
    seed_outage(db, device)
    db.commit()

    original = run_investigation(db, settings, window_end=T0)
    db.commit()

    # New evidence arriving later must not change a replay of the old window.
    seed_icmp(db, device, timeouts=4, end=T0 + timedelta(hours=2))
    db.commit()

    replay = reproduce_report(db, original.report)
    db.commit()

    def signature(report: DiagnosticReport) -> list[tuple]:
        rows = []
        for finding in report.findings:
            rows.append(
                (
                    finding.rule_id,
                    finding.statement_type,
                    finding.evidence_strength,
                    finding.observed,
                    tuple(
                        (evidence.reference, evidence.summary, evidence.observed_at)
                        for evidence in finding.evidence
                    ),
                )
            )
        return sorted(rows)

    assert replay.report.id != original.report.id
    assert signature(replay.report) == signature(original.report)
    assert replay.report.window_start == original.report.window_start
    assert replay.report.window_end == original.report.window_end
    assert replay.report.parameters["reproduces"] == str(original.report.id)


def test_reproduction_does_not_mutate_incidents(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.92")
    seed_outage(db, device)
    db.commit()

    original = run_investigation(db, settings, window_end=T0)
    db.commit()
    incident = db.scalars(select(Incident)).one()
    count_before = incident.investigation_count

    replay = reproduce_report(db, original.report)
    db.commit()

    assert replay.incident_sync.created == []
    assert replay.incident_sync.resolved == []
    assert db.scalar(select(func.count()).select_from(Incident)) == 1
    db.refresh(incident)
    assert incident.investigation_count == count_before


def test_evidence_outside_the_window_is_ignored(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.93")
    # An outage that finished long before the analysis window.
    seed_icmp(db, device, timeouts=5, end=T0 - timedelta(hours=5))
    seed_icmp(db, device, successes=6, end=T0)
    db.commit()

    result = run_investigation(db, settings, window_seconds=1800, window_end=T0)
    db.commit()

    rule_ids = {finding.rule_id for finding in result.findings}
    assert "device_unreachable" not in rule_ids
    assert db.scalar(select(func.count()).select_from(Incident)) == 0


def test_investigation_can_run_without_touching_incidents(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.94")
    seed_outage(db, device)
    db.commit()

    result = run_investigation(
        db, settings, window_end=T0, create_incidents=False, auto_resolve=False
    )
    db.commit()

    assert result.findings, "analysis still happens"
    assert db.scalar(select(func.count()).select_from(Incident)) == 0
    assert db.scalar(select(func.count()).select_from(DiagnosticReport)) == 1


def test_empty_inventory_produces_an_honest_unknown(db: Session, settings: Settings) -> None:
    result = run_investigation(db, settings, window_end=T0)
    db.commit()

    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.rule_id == "insufficient_evidence"
    assert finding.statement_type is StatementType.UNKNOWN
    assert finding.evidence_strength is EvidenceStrength.INSUFFICIENT
    assert result.report.evidence_strength is EvidenceStrength.INSUFFICIENT
    assert result.report.summary.startswith("No devices in scope")
    assert db.scalar(select(func.count()).select_from(Incident)) == 0


@pytest.mark.parametrize("window_seconds", [300, 1800, 604_800])
def test_window_size_is_accepted_within_bounds(
    db: Session, settings: Settings, make_device, window_seconds: int
) -> None:
    make_device(ip="192.168.1.95")
    db.commit()

    result = run_investigation(db, settings, window_seconds=window_seconds, window_end=T0)
    db.commit()

    assert result.report.window_seconds == window_seconds
    assert (result.report.window_end - result.report.window_start).total_seconds() == window_seconds


def test_report_summary_counts_match_findings(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.96")
    seed_outage(db, device)
    db.commit()

    result = run_investigation(db, settings, window_end=T0)
    db.commit()

    counts = result.report.summary
    facts = sum(1 for f in result.findings if f.statement_type is StatementType.OBSERVED_FACT)
    hypotheses = sum(1 for f in result.findings if f.statement_type is StatementType.HYPOTHESIS)
    assert f"{facts} observed fact(s)" in counts
    assert f"{hypotheses} hypothesis(es)" in counts
