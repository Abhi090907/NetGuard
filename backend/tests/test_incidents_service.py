"""Incident lifecycle tests against a real database.

These exercise the service layer the API sits on: grouping, deduplication,
automatic recovery, reopening and the transition guards.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from diagnostics_helpers import T0, seed_event, seed_icmp, seed_service
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import (
    Device,
    DiagnosticFinding,
    DiagnosticReport,
    EventType,
    Incident,
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
    ProbeType,
    StatementType,
)
from app.services.diagnostics import run_investigation
from app.services.incidents import (
    IncidentTransitionError,
    reopen,
    resolve,
)


def _unreachable(session: Session, device: Device, *, at=T0) -> None:
    """Five consecutive ICMP timeouts, with the condition open."""
    seed_icmp(session, device, timeouts=5, end=at)
    seed_event(session, device, EventType.DEVICE_UNREACHABLE, at=at - timedelta(seconds=30))


def _recovered(session: Session, device: Device, *, at=T0) -> None:
    seed_icmp(session, device, successes=5, end=at)
    seed_event(session, device, EventType.DEVICE_UNREACHABLE, at=at - timedelta(minutes=10))
    seed_event(session, device, EventType.DEVICE_RECOVERED, at=at - timedelta(seconds=10))


def test_first_investigation_creates_one_incident(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.50", hostname="hallway-cam")
    _unreachable(db, device)
    db.commit()

    result = run_investigation(db, settings, window_end=T0)
    db.commit()

    incidents = db.scalars(select(Incident)).all()
    assert len(incidents) == 1
    incident = incidents[0]
    assert incident.status is IncidentStatus.OPEN
    assert incident.group_class is IncidentGroup.REACHABILITY
    assert incident.severity is IncidentSeverity.HIGH
    assert incident.device_id == device.id
    assert incident.device_label == "hallway-cam"
    assert incident.group_key == f"device:{device.id}:reachability"
    assert len(incident.devices) == 1
    assert incident.events, "the monitoring event that opened it must be linked"
    assert incident.findings, "findings must be attached to the incident"
    assert incident.investigation_count == 1

    report = result.report
    assert report.incident_id is None
    assert len(report.findings) == len(result.findings)
    assert all(finding.report_id == report.id for finding in report.findings)


def test_repeated_investigation_does_not_duplicate_the_incident(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.51")
    _unreachable(db, device)
    db.commit()

    first = run_investigation(db, settings, window_end=T0)
    db.commit()
    incident_id = first.incident_sync.created[0].id

    # A second cycle 5 minutes later: still failing, no new condition event.
    seed_icmp(db, device, timeouts=3, end=T0 + timedelta(minutes=5))
    db.commit()
    second = run_investigation(db, settings, window_end=T0 + timedelta(minutes=5))
    db.commit()

    incidents = db.scalars(select(Incident)).all()
    assert len(incidents) == 1, "one condition must never produce two incidents"
    assert incidents[0].id == incident_id
    assert second.incident_sync.created == []
    assert incidents[0].investigation_count == 2
    assert incidents[0].last_observed_at >= T0


def test_recovery_resolves_the_incident_automatically(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.52")
    _unreachable(db, device)
    db.commit()
    run_investigation(db, settings, window_end=T0)
    db.commit()

    _recovered(db, device, at=T0 + timedelta(minutes=10))
    db.commit()

    result = run_investigation(db, settings, window_end=T0 + timedelta(minutes=10))
    db.commit()

    incident = db.scalars(select(Incident)).one()
    assert incident.status is IncidentStatus.RESOLVED
    assert incident.resolved_at is not None
    assert incident.resolution_notes and "[automatic]" in incident.resolution_notes
    assert len(result.incident_sync.resolved) == 1
    assert db.scalar(select(func.count()).select_from(Incident)) == 1


def test_recurrence_reopens_the_same_incident(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.53")
    _unreachable(db, device)
    db.commit()
    run_investigation(db, settings, window_end=T0)
    db.commit()

    _recovered(db, device, at=T0 + timedelta(minutes=10))
    db.commit()
    run_investigation(db, settings, window_end=T0 + timedelta(minutes=10))
    db.commit()

    # Fails again later.
    later = T0 + timedelta(minutes=30)
    seed_icmp(db, device, timeouts=5, end=later)
    seed_event(db, device, EventType.DEVICE_UNREACHABLE, at=later - timedelta(seconds=20))
    db.commit()

    result = run_investigation(db, settings, window_end=later)
    db.commit()

    incident = db.scalars(select(Incident)).one()
    assert incident.status is IncidentStatus.REOPENED
    assert incident.resolved_at is None
    assert len(result.incident_sync.reopened) == 1
    assert db.scalar(select(func.count()).select_from(Incident)) == 1
    # The reopen is on the audit trail, with the previous resolution preserved.
    reopened_events = [
        event
        for event in incident.events
        if event.details.get("reopened") and event.details.get("previous_resolution_at")
    ]
    assert reopened_events


def test_manual_resolve_and_reopen(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.54")
    _unreachable(db, device)
    db.commit()
    run_investigation(db, settings, window_end=T0)
    db.commit()

    incident = db.scalars(select(Incident)).one()
    resolve(db, incident, notes="Checked: camera was unplugged for cleaning.")
    db.commit()
    assert incident.status is IncidentStatus.RESOLVED
    assert incident.resolution_notes == "Checked: camera was unplugged for cleaning."

    reopen(db, incident, reason="Device dropped again after 3 minutes.")
    db.commit()
    assert incident.status is IncidentStatus.REOPENED
    assert incident.resolved_at is None

    resolve(db, incident, notes="Replaced the power supply.")
    db.commit()
    assert incident.status is IncidentStatus.RESOLVED


def test_invalid_transitions_are_refused(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.55")
    _unreachable(db, device)
    db.commit()
    run_investigation(db, settings, window_end=T0)
    db.commit()

    incident = db.scalars(select(Incident)).one()

    with pytest.raises(IncidentTransitionError, match="cannot move"):
        reopen(db, incident, reason="not resolved yet")

    resolve(db, incident, notes="done")
    with pytest.raises(IncidentTransitionError, match="already resolved"):
        resolve(db, incident, notes="done again")


def test_reopen_requires_a_reason(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.56")
    _unreachable(db, device)
    db.commit()
    run_investigation(db, settings, window_end=T0)
    db.commit()

    incident = db.scalars(select(Incident)).one()
    resolve(db, incident, notes="closed")
    with pytest.raises(ValueError, match="reason is required"):
        reopen(db, incident, reason="   ")


def test_scoped_investigation_does_not_resolve_other_incidents(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    failing = make_device(ip="192.168.1.57", hostname="cam-a")
    healthy = make_device(ip="192.168.1.58", hostname="cam-b")
    _unreachable(db, failing)
    seed_icmp(db, healthy, successes=10, end=T0)
    db.commit()

    run_investigation(db, settings, window_end=T0)
    db.commit()
    assert db.scalars(select(Incident)).one().status is IncidentStatus.OPEN

    # Investigate only the healthy device: the other incident is out of scope.
    run_investigation(db, settings, device_ids=[healthy.id], window_end=T0 + timedelta(minutes=1))
    db.commit()

    incident = db.scalars(select(Incident)).one()
    assert incident.status is IncidentStatus.OPEN, "out-of-scope incidents must not be touched"


def test_silence_is_not_recovery(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    """A device that stopped being monitored keeps its incident open."""
    from app.models import Event, Metric

    device = make_device(ip="192.168.1.59")
    _unreachable(db, device)
    db.commit()
    run_investigation(db, settings, window_end=T0)
    db.commit()

    # Monitoring stops entirely: no metrics, and the condition events are gone
    # (as if the target was deleted).
    for row in db.scalars(select(Metric).where(Metric.device_id == device.id)).all():
        db.delete(row)
    for row in db.scalars(select(Event).where(Event.device_id == device.id)).all():
        db.delete(row)
    db.commit()

    run_investigation(db, settings, window_end=T0 + timedelta(minutes=5))
    db.commit()

    incident = db.scalars(select(Incident)).one()
    assert incident.status is IncidentStatus.OPEN
    assert incident.resolved_at is None


def test_insufficient_evidence_creates_no_incident(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    make_device(ip="192.168.1.60", hostname="mystery")
    db.commit()

    result = run_investigation(db, settings, window_end=T0)
    db.commit()

    assert db.scalar(select(func.count()).select_from(Incident)) == 0
    unknown = [
        finding
        for finding in result.findings
        if finding.statement_type is StatementType.UNKNOWN
    ]
    assert unknown, "the report must say it does not know"
    assert all(finding.group_key is None for finding in unknown)


def test_monitor_errors_do_not_open_an_incident(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.61", hostname="flaky-monitor")
    seed_icmp(db, device, errors=8, end=T0)
    db.commit()

    result = run_investigation(db, settings, window_end=T0)
    db.commit()

    assert db.scalar(select(func.count()).select_from(Incident)) == 0
    rules = {finding.rule_id for finding in result.findings}
    assert "insufficient_evidence" in rules
    assert "device_unreachable" not in rules


def test_service_and_http_failures_share_one_incident(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.62", hostname="appliance")
    seed_service(db, device, probe_type=ProbeType.TCP, failures=4, end=T0)
    seed_service(db, device, probe_type=ProbeType.HTTP, failures=4, end=T0)
    db.commit()

    run_investigation(db, settings, window_end=T0)
    db.commit()

    incidents = db.scalars(select(Incident)).all()
    assert len(incidents) == 1, "TCP and HTTP failures on one device are one service incident"
    assert incidents[0].group_class is IncidentGroup.SERVICE


def test_report_persists_parameters_and_evidence(
    db: Session,
    settings: Settings,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.63")
    _unreachable(db, device)
    db.commit()

    result = run_investigation(db, settings, window_end=T0)
    db.commit()

    report = db.get(DiagnosticReport, result.report.id)
    assert report is not None
    assert report.rules_version
    assert report.parameters["window_seconds"] == report.window_seconds
    assert str(device.id) in report.parameters["device_ids"]

    findings = db.scalars(
        select(DiagnosticFinding).where(DiagnosticFinding.report_id == report.id)
    ).all()
    assert findings
    for finding in findings:
        assert finding.evidence, f"{finding.rule_id} has no evidence rows"
        for evidence in finding.evidence:
            assert evidence.observed_at is not None
            assert evidence.summary
            assert evidence.reference
