"""Engine and service-level tests: trigger evaluation, duplicate suppression,
expiry sweep, notification deduplication.

These call the engine and notification services directly (not through HTTP) to
cover behaviour the API cannot express: the same trigger firing repeatedly, the
engine failing to break its feeding pipeline, and dedup at the service level.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.automations import engine as automation_engine
from app.automations.audit import record
from app.automations.errors import (
    AutomationEngineDisabledError,
    AutomationValidationError,
    RunTransitionError,
)
from app.automations.notifications import notify
from app.core.config import Settings
from app.models import (
    AutomationPolicy,
    AutomationRun,
    Device,
    Event,
    EventType,
    Incident,
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
    NotificationCategory,
    RiskLevel,
    RunStatus,
    Severity,
    TriggerKind,
)

# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------


def _make_policy(
    session,
    *,
    name: str = "policy A",
    trigger_kind: TriggerKind = TriggerKind.INCIDENT_OPENED,
    trigger_config: dict | None = None,
    action_type: str = "run_monitoring_cycle",
    action_config: dict | None = None,
    enabled: bool = True,
    risk_level: RiskLevel = RiskLevel.LOW,
) -> AutomationPolicy:
    policy = AutomationPolicy(
        name=name,
        description="",
        enabled=enabled,
        trigger_kind=trigger_kind,
        trigger_config=trigger_config or (
            {"group_classes": ["reachability"]}
            if trigger_kind is TriggerKind.INCIDENT_OPENED
            else {"event_types": ["DEVICE_UNREACHABLE"]}
        ),
        action_type=action_type,
        action_config=action_config or {},
        risk_level=risk_level,
        requires_approval=True,
    )
    session.add(policy)
    session.commit()
    return policy


def _make_incident(session, device, *, severity=IncidentSeverity.HIGH) -> Incident:
    incident = Incident(
        group_key=f"device:{device.id}:reachability",
        group_class=IncidentGroup.REACHABILITY,
        title=f"{device.display_name} unreachable",
        description="simulated",
        severity=severity,
        status=IncidentStatus.OPEN,
        device_id=device.id,
        device_label=device.display_name,
    )
    session.add(incident)
    session.commit()
    return incident


def _make_event(session, device, event_type: EventType) -> Event:
    event = Event(
        device_id=device.id,
        event_type=event_type,
        severity=Severity.CRITICAL,
        message=f"simulated {event_type.value}",
    )
    session.add(event)
    session.commit()
    return event


def _engine_settings(settings: Settings, **overrides: object) -> Settings:
    return settings.model_copy(
        update={"automation_engine_enabled": True, **overrides}
    )


@pytest.fixture()
def enabled_settings(settings: Settings) -> Settings:
    return _engine_settings(settings)


# ---------------------------------------------------------------------------
# Trigger evaluation: incident_opened
# ---------------------------------------------------------------------------


def test_engine_disabled_creates_nothing(db, settings, enabled_settings):
    _make_policy(db, enabled=True)
    device = Device(mac_address="aa:bb:cc:00:00:01", ip_address="192.168.1.101", is_gateway=False)
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)

    created = automation_engine.evaluate_triggers(
        db, settings, incident_opened=incident  # engine OFF (default)
    )
    assert created == []
    assert db.query(AutomationRun).count() == 0


def test_incident_trigger_creates_pending_approval_run(db, enabled_settings):
    policy = _make_policy(db)
    device = Device(mac_address="aa:bb:cc:00:00:02", ip_address="192.168.1.102")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)

    created = automation_engine.evaluate_triggers(
        db, enabled_settings, incident_opened=incident
    )
    db.commit()
    assert len(created) == 1
    run = created[0]
    assert run.status is RunStatus.PENDING_APPROVAL
    assert run.policy_id == policy.id
    assert run.policy_name == policy.name
    assert run.trigger_ref == f"incident:{incident.id}"
    assert run.incident_id == incident.id
    assert run.device_id == device.id
    assert run.idempotency_key.startswith(f"{policy.id}:incident:{incident.id}:a1")
    assert run.expires_at > run.requested_at
    # A pending-approval notification exists and references the run.
    from sqlalchemy import select

    from app.models import Notification

    note = db.scalar(
        select(Notification).where(Notification.automation_run_id == run.id)
    )
    assert note is not None
    assert note.category is NotificationCategory.APPROVAL
    assert note.read_at is None


def test_incident_trigger_severity_filter(db, enabled_settings):
    _make_policy(db, trigger_config={"min_severity": "critical"})
    device = Device(mac_address="aa:bb:cc:00:00:03", ip_address="192.168.1.103")
    db.add(device)
    db.commit()
    low_incident = _make_incident(db, device, severity=IncidentSeverity.HIGH)

    created = automation_engine.evaluate_triggers(
        db, enabled_settings, incident_opened=low_incident
    )
    assert created == [], "high severity must not satisfy a critical minimum"


def test_incident_trigger_group_class_filter(db, enabled_settings):
    _make_policy(db, trigger_config={"group_classes": ["performance"]})
    device = Device(mac_address="aa:bb:cc:00:00:04", ip_address="192.168.1.104")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)  # reachability group

    created = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    assert created == []


def test_disabled_policy_never_triggers(db, enabled_settings):
    _make_policy(db, enabled=False)
    device = Device(mac_address="aa:bb:cc:00:00:05", ip_address="192.168.1.105")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)

    created = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    assert created == []


def test_duplicate_trigger_is_suppressed_while_a_run_is_active(db, enabled_settings):
    _make_policy(db)
    device = Device(mac_address="aa:bb:cc:00:00:06", ip_address="192.168.1.106")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)

    first = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    assert len(first) == 1
    # The same incident signal arrives again (retry, scheduler overlap...).
    second = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    assert second == []
    assert db.query(AutomationRun).count() == 1


def test_duplicate_is_allowed_after_the_run_reaches_a_terminal_state(db, enabled_settings):
    _make_policy(db)
    device = Device(mac_address="aa:bb:cc:00:00:07", ip_address="192.168.1.107")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)

    first = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    # A rejected run is terminal; the same condition may be proposed again.
    automation_engine.reject_run(db, first[0].id, actor="tester", comment="not now")
    db.commit()

    second = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    assert len(second) == 1
    assert second[0].idempotency_key.endswith(":a2")
    db.commit()


def test_idempotency_keys_are_unique_even_across_policies(db, enabled_settings):
    _make_policy(db, name="policy A")
    _make_policy(db, name="policy B")
    device = Device(mac_address="aa:bb:cc:00:00:08", ip_address="192.168.1.108")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)

    created = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    assert len(created) == 2
    keys = {run.idempotency_key for run in created}
    assert len(keys) == 2
    db.commit()


# ---------------------------------------------------------------------------
# Trigger evaluation: monitoring events
# ---------------------------------------------------------------------------


def test_monitoring_event_trigger_matches_configured_types(db, enabled_settings):
    _make_policy(
        db,
        name="tcp watcher",
        trigger_kind=TriggerKind.MONITORING_EVENT,
        trigger_config={"event_types": ["TCP_CHECK_FAILED"]},
        action_type="re_evaluate_monitoring_condition",
    )
    device = Device(mac_address="aa:bb:cc:00:00:09", ip_address="192.168.1.109")
    db.add(device)
    db.commit()
    matched = _make_event(db, device, EventType.TCP_CHECK_FAILED)
    ignored = _make_event(db, device, EventType.DEVICE_UNREACHABLE)

    created = automation_engine.evaluate_triggers(
        db, enabled_settings, monitoring_events=[matched, ignored]
    )
    assert len(created) == 1
    run = created[0]
    assert run.event_id == matched.id
    assert run.device_id == device.id
    assert run.trigger_ref == f"{device.id}:TCP_CHECK_FAILED"
    db.commit()


def test_monitoring_event_duplicate_suppression(db, enabled_settings):
    _make_policy(
        db,
        name="icmp watcher",
        trigger_kind=TriggerKind.MONITORING_EVENT,
        trigger_config={"event_types": ["DEVICE_UNREACHABLE"]},
    )
    device = Device(mac_address="aa:bb:cc:00:00:0a", ip_address="192.168.1.110")
    db.add(device)
    db.commit()

    first_event = _make_event(db, device, EventType.DEVICE_UNREACHABLE)
    second_event = _make_event(db, device, EventType.DEVICE_UNREACHABLE)

    first = automation_engine.evaluate_triggers(
        db, enabled_settings, monitoring_events=[first_event]
    )
    second = automation_engine.evaluate_triggers(
        db, enabled_settings, monitoring_events=[second_event]
    )
    assert len(first) == 1
    assert second == [], "an active run for the same device+event suppresses duplicates"
    db.commit()


def test_engine_errors_never_break_the_feeding_pipeline(db, enabled_settings, monkeypatch):
    """An unexpected error inside evaluation returns [] and never raises.

    A broken policy or a registry bug must not be able to fail the monitoring
    cycle or investigation that is feeding the trigger engine.
    """
    _make_policy(db)
    device = Device(mac_address="aa:bb:cc:00:00:0b", ip_address="192.168.1.111")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)

    import app.automations.engine as engine_module

    def _boom(*args, **kwargs):
        raise RuntimeError("automation subsystem exploded")

    monkeypatch.setattr(engine_module, "_create_run", _boom)
    created = engine_module.evaluate_triggers(db, enabled_settings, incident_opened=incident)
    assert created == [], "a failure inside evaluation degrades to no proposals, not an exception"


# ---------------------------------------------------------------------------
# Expiry sweep
# ---------------------------------------------------------------------------


def test_expire_stale_runs_marks_only_expired_pending_runs(db, enabled_settings):
    policy = _make_policy(db)
    from app.core.timeutil import utcnow

    current = utcnow()
    expired_run = AutomationRun(
        policy_id=policy.id,
        policy_name=policy.name,
        status=RunStatus.PENDING_APPROVAL,
        trigger_kind=TriggerKind.INCIDENT_OPENED,
        trigger_ref=f"manual:{uuid.uuid4().hex}",
        trigger_summary="expired pending",
        action_type=policy.action_type,
        action_config={},
        risk_level=RiskLevel.LOW,
        reason="r",
        expected_effect="e",
        idempotency_key=f"{policy.id}:x1",
        requested_at=current - timedelta(hours=2),
        expires_at=current - timedelta(hours=1),
    )
    fresh_run = AutomationRun(
        policy_id=policy.id,
        policy_name=policy.name,
        status=RunStatus.PENDING_APPROVAL,
        trigger_kind=TriggerKind.INCIDENT_OPENED,
        trigger_ref=f"manual:{uuid.uuid4().hex}",
        trigger_summary="fresh pending",
        action_type=policy.action_type,
        action_config={},
        risk_level=RiskLevel.LOW,
        reason="r",
        expected_effect="e",
        idempotency_key=f"{policy.id}:x2",
        requested_at=current,
        expires_at=current + timedelta(hours=1),
    )
    approved_old = AutomationRun(
        policy_id=policy.id,
        policy_name=policy.name,
        status=RunStatus.APPROVED,
        trigger_kind=TriggerKind.INCIDENT_OPENED,
        trigger_ref=f"manual:{uuid.uuid4().hex}",
        trigger_summary="approved (sweep must not touch it)",
        action_type=policy.action_type,
        action_config={},
        risk_level=RiskLevel.LOW,
        reason="r",
        expected_effect="e",
        idempotency_key=f"{policy.id}:x3",
        requested_at=current - timedelta(hours=3),
        expires_at=current - timedelta(hours=2),
    )
    db.add_all([expired_run, fresh_run, approved_old])
    db.commit()

    swept = automation_engine.expire_stale_runs(db)
    db.commit()
    assert [run.id for run in swept] == [expired_run.id]
    db.expire_all()
    assert db.get(AutomationRun, expired_run.id).status is RunStatus.EXPIRED
    assert db.get(AutomationRun, fresh_run.id).status is RunStatus.PENDING_APPROVAL
    assert db.get(AutomationRun, approved_old.id).status is RunStatus.APPROVED


# ---------------------------------------------------------------------------
# Lifecycle invariants
# ---------------------------------------------------------------------------


def test_lifecycle_rejects_illegal_moves(db, enabled_settings):
    _make_policy(db, action_type="notify_in_app", action_config={"message": "x"})
    device = Device(mac_address="aa:bb:cc:00:00:0c", ip_address="192.168.1.112")
    db.add(device)
    db.commit()
    incident = _make_incident(db, device)
    run = automation_engine.evaluate_triggers(db, enabled_settings, incident_opened=incident)[0]

    # Execute before approval -> 409-class error.
    with pytest.raises(RunTransitionError):
        automation_engine.execute_run(db, enabled_settings, run.id, actor="tester")

    # Reject, then approve -> refused.
    automation_engine.reject_run(db, run.id, actor="tester")
    with pytest.raises(RunTransitionError):
        automation_engine.approve_run(db, run.id, actor="tester")
    with pytest.raises(RunTransitionError):
        automation_engine.execute_run(db, enabled_settings, run.id, actor="tester")
    with pytest.raises(RunTransitionError):
        automation_engine.cancel_run(db, run.id, actor="tester")
    db.commit()


def test_cancelled_run_cannot_be_approved_or_executed(db, enabled_settings):
    policy = _make_policy(db, action_type="notify_in_app", action_config={"message": "x"})
    run = automation_engine.trigger_manual(
        db, enabled_settings, policy=policy, actor="tester"
    )
    automation_engine.cancel_run(db, run.id, actor="tester", reason="abort")
    with pytest.raises(RunTransitionError):
        automation_engine.approve_run(db, run.id, actor="tester")
    with pytest.raises(RunTransitionError):
        automation_engine.execute_run(db, enabled_settings, run.id, actor="tester")
    db.commit()


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_policy_creation_refuses_unknown_action(db, enabled_settings):
    with pytest.raises(Exception) as excinfo:
        automation_engine.create_policy(
            db,
            enabled_settings,
            name="bad action",
            trigger_kind=TriggerKind.INCIDENT_OPENED,
            trigger_config={},
            action_type="rm_rf_root",
            action_config={},
        )
    assert "rm_rf_root" in str(excinfo.value)


def test_policy_creation_refuses_invalid_trigger(db, enabled_settings):
    with pytest.raises(AutomationValidationError):
        automation_engine.create_policy(
            db,
            enabled_settings,
            name="bad trigger",
            trigger_kind=TriggerKind.MONITORING_EVENT,
            trigger_config={"event_types": []},
            action_type="run_monitoring_cycle",
            action_config={},
        )


def test_disabled_engine_refuses_policy_writes(db, settings):
    with pytest.raises(AutomationEngineDisabledError):
        automation_engine.create_policy(
            db,
            settings,
            name="blocked",
            trigger_kind=TriggerKind.INCIDENT_OPENED,
            trigger_config={},
            action_type="run_monitoring_cycle",
            action_config={},
        )
    with pytest.raises(AutomationEngineDisabledError):
        automation_engine.trigger_manual(
            db, settings, policy=_make_policy(db, enabled=True, name="p2"), actor="t"
        )


# ---------------------------------------------------------------------------
# Notification service: deduplication
# ---------------------------------------------------------------------------


def test_notification_dedupe_key_suppresses_duplicates(db):
    first = notify(
        db,
        severity=Severity.INFO,
        category=NotificationCategory.SYSTEM,
        title="hello",
        body="first",
        dedupe_key="stable-key",
    )
    second = notify(
        db,
        severity=Severity.INFO,
        category=NotificationCategory.SYSTEM,
        title="hello again",
        body="second",
        dedupe_key="stable-key",
    )
    db.commit()
    assert first is not None
    assert second is None
    from app.models import Notification

    assert db.query(Notification).filter(Notification.dedupe_key == "stable-key").count() == 1


def test_notification_without_dedupe_key_never_suppresses(db):
    for _ in range(3):
        notify(
            db,
            severity=Severity.INFO,
            category=NotificationCategory.SYSTEM,
            title="no key",
            body="body",
        )
    db.commit()
    from app.models import Notification

    assert db.query(Notification).filter(Notification.title == "no key").count() == 3


# ---------------------------------------------------------------------------
# Audit service: closed vocabulary
# ---------------------------------------------------------------------------


def test_audit_rejects_unknown_event_types(db):
    with pytest.raises(ValueError):
        record(db, event_type="totally.unknown", action="x", entity_type="config")
    with pytest.raises(ValueError):
        record(db, event_type="policy.created", action="x", entity_type="not_an_entity")
