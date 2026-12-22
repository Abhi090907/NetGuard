"""Model-level tests for incidents, findings and evidence.

The behaviours asserted here are the ones Phase 4 depends on:

* `group_key` uniqueness is the deduplication mechanism, so it must be enforced
  by the database, not only by application code.
* Deleting a device must not destroy the record of what happened to it.
* Purging a metric must not blank the evidence that cited it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    DiagnosticFinding,
    DiagnosticReport,
    Event,
    EventType,
    EvidenceKind,
    EvidenceStrength,
    FindingCategory,
    FindingEvidence,
    Incident,
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
    Metric,
    MetricType,
    StatementType,
)


def _incident(**overrides: object) -> Incident:
    payload: dict[str, object] = {
        "group_key": "device:abc:reachability",
        "group_class": IncidentGroup.REACHABILITY,
        "title": "echo-bedroom unreachable",
        "description": "ICMP probes stopped being answered.",
    }
    payload.update(overrides)
    return Incident(**payload)  # type: ignore[arg-type]


def _report(**overrides: object) -> DiagnosticReport:
    now = datetime.now(UTC)
    payload: dict[str, object] = {
        "window_seconds": 3600,
        "window_start": now - timedelta(hours=1),
        "window_end": now,
        "rules_version": "test",
        "summary": "test report",
    }
    payload.update(overrides)
    return DiagnosticReport(**payload)  # type: ignore[arg-type]


def _finding(report_id: uuid.UUID, **overrides: object) -> DiagnosticFinding:
    payload: dict[str, object] = {
        "report_id": report_id,
        "rule_id": "device_unreachable",
        "category": FindingCategory.DEVICE,
        "statement_type": StatementType.HYPOTHESIS,
        "evidence_strength": EvidenceStrength.MEDIUM,
        "title": "Device appears unreachable",
        "observed": "3 consecutive ICMP probes failed",
    }
    payload.update(overrides)
    return DiagnosticFinding(**payload)  # type: ignore[arg-type]


def test_incident_defaults_are_open_and_medium(db: Session) -> None:
    db.add(_incident())
    db.commit()

    stored = db.scalars(select(Incident)).one()
    assert stored.status is IncidentStatus.OPEN
    assert stored.severity is IncidentSeverity.MEDIUM
    assert stored.is_active is True
    assert stored.opened_at is not None
    assert stored.investigation_count == 0


def test_group_key_is_unique(db: Session) -> None:
    """Duplicate suppression must be a database invariant, not a convention."""
    db.add(_incident())
    db.commit()

    db.add(_incident(title="second attempt at the same condition"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_deleting_a_device_preserves_the_incident(db: Session, make_device) -> None:
    device = make_device(ip="192.168.1.40", hostname="hallway-cam")
    db.add(
        _incident(
            device_id=device.id,
            device_label=device.display_name,
            group_key=f"device:{device.id}:reachability",
        )
    )
    db.commit()

    db.delete(device)
    db.commit()

    stored = db.scalars(select(Incident)).one()
    assert stored.device_id is None, "the reference is cleared, the record is not"
    assert stored.device_label == "hallway-cam", "the label snapshot must survive"
    assert stored.status is IncidentStatus.OPEN


def test_finding_without_report_is_rejected(db: Session) -> None:
    db.add(_finding(uuid.uuid4()))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_report_roundtrip_and_relationship(db: Session) -> None:
    report = _report()
    db.add(report)
    db.flush()

    db.add(_finding(report.id))
    db.commit()

    stored = db.scalars(select(DiagnosticReport)).one()
    assert len(stored.findings) == 1
    assert stored.findings[0].rule_id == "device_unreachable"
    assert stored.parameters == {}
    assert stored.limitations == []


def test_evidence_survives_deletion_of_its_metric(db: Session, make_device) -> None:
    """A retention purge must not erase the fact that a finding was supported."""
    device = make_device(ip="192.168.1.41")
    metric = Metric(
        device_id=device.id,
        metric_type=MetricType.PING_PACKET_LOSS_PCT,
        value=100.0,
        unit="%",
    )
    db.add(metric)
    report = _report()
    db.add(report)
    db.flush()
    finding = _finding(report.id, device_id=device.id, device_label=device.display_name)
    db.add(finding)
    db.flush()

    db.add(
        FindingEvidence(
            finding_id=finding.id,
            kind=EvidenceKind.METRIC,
            metric_id=metric.id,
            device_id=device.id,
            device_label=device.display_name,
            observed_at=datetime.now(UTC),
            summary="ICMP packet loss 100%",
            value=100.0,
            unit="%",
        )
    )
    db.commit()

    db.delete(metric)
    db.commit()

    evidence = db.scalars(select(FindingEvidence)).one()
    assert evidence.metric_id is None, "the pointer is cleared by ON DELETE SET NULL"
    assert evidence.value == pytest.approx(100.0), "the snapshot is what survives"
    assert evidence.summary == "ICMP packet loss 100%"
    # The reference stays honest about what kind of evidence it was, even though
    # the metric itself no longer exists.
    assert evidence.reference == "metric:purged"


def test_incident_event_link_does_not_copy_the_event(db: Session, make_device) -> None:
    device = make_device(ip="192.168.1.42")
    event = Event(
        device_id=device.id,
        event_type=EventType.DEVICE_UNREACHABLE,
        message="3 consecutive ICMP probes failed",
    )
    incident = _incident(device_id=device.id, device_label=device.display_name)
    db.add_all([event, incident])
    db.flush()

    incident.events.append(event)
    db.commit()

    stored = db.scalars(select(Incident)).one()
    assert len(stored.events) == 1
    assert stored.events[0].id == event.id
    assert db.scalars(select(Event)).one().message == "3 consecutive ICMP probes failed"


def test_is_actionable_requires_evidence_and_a_claim(db: Session) -> None:
    report = _report()
    db.add(report)
    db.flush()

    actionable = _finding(report.id)
    no_claim = _finding(
        report.id,
        rule_id="insufficient_evidence",
        statement_type=StatementType.UNKNOWN,
        evidence_strength=EvidenceStrength.INSUFFICIENT,
    )
    weak = _finding(
        report.id,
        rule_id="weak",
        evidence_strength=EvidenceStrength.INSUFFICIENT,
    )
    db.add_all([actionable, no_claim, weak])
    db.commit()

    assert actionable.is_actionable is True
    assert no_claim.is_actionable is False
    assert weak.is_actionable is False


def test_duration_uses_resolved_at_when_present(db: Session) -> None:
    opened = datetime.now(UTC) - timedelta(minutes=10)
    incident = _incident(
        opened_at=opened,
        resolved_at=opened + timedelta(minutes=5),
        status=IncidentStatus.RESOLVED,
    )
    db.add(incident)
    db.commit()

    assert incident.duration_seconds == pytest.approx(300, abs=1)
    assert incident.is_active is False
