"""Action registry and executor tests.

Every action is exercised end-to-end through the public engine (approve then
execute), so these tests prove the real path: registry validation, approval
gate, execution, result + verification persistence, and failure handling.
All simulated; zero network I/O.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.automations import engine as automation_engine
from app.automations.actions import ACTIONS, action_catalog, get_action
from app.automations.errors import AutomationValidationError, UnknownActionError
from app.models import (
    AutomationRun,
    Device,
    DiagnosticReport,
    Event,
    EventType,
    Incident,
    IncidentGroup,
    IncidentSeverity,
    IncidentStatus,
    Metric,
    MonitorTarget,
    Notification,
    NotificationCategory,
    ProbeType,
    RunStatus,
    TriggerKind,
)


def _device(db, ip: str = "192.168.1.201", mac: str = "aa:bb:cc:00:02:01") -> Device:
    device = Device(mac_address=mac, ip_address=ip, hostname="srv-201")
    db.add(device)
    db.commit()
    return device


def _incident_for(db, device) -> Incident:
    incident = Incident(
        group_key=f"device:{device.id}:reachability",
        group_class=IncidentGroup.REACHABILITY,
        title=f"{device.display_name} unreachable",
        severity=IncidentSeverity.HIGH,
        status=IncidentStatus.OPEN,
        device_id=device.id,
        device_label=device.display_name,
    )
    db.add(incident)
    db.commit()
    return incident


def _seed_run(
    db, settings, *, action_type: str, action_config: dict, device: Device | None = None,
    incident: Incident | None = None, event=None,
) -> AutomationRun:
    policy = automation_engine.create_policy(
        db,
        settings,
        # Unique per call: a test may seed several runs against the same action.
        name=f"policy-{action_type}-{uuid.uuid4().hex[:8]}",
        trigger_kind=(
            TriggerKind.INCIDENT_OPENED if incident is not None else TriggerKind.MONITORING_EVENT
        ),
        trigger_config=(
            {} if incident is not None else {"event_types": [EventType.DEVICE_UNREACHABLE.value]}
        ),
        action_type=action_type,
        action_config=action_config,
    )
    # A policy never starts enabled; the manual trigger requires it to be on.
    automation_engine.set_policy_enabled(db, settings, policy, enabled=True)
    run = automation_engine.trigger_manual(
        db, settings, policy=policy, actor="tester", reason="action test"
    )
    if device is not None:
        run.device_id = device.id
    if incident is not None:
        run.incident_id = incident.id
    if event is not None:
        run.event_id = event.id
    db.commit()
    return run


def _approve_and_execute(db, settings, run: AutomationRun) -> AutomationRun:
    automation_engine.approve_run(db, run.id, actor="tester", comment="go")
    automation_engine.execute_run(db, settings, run.id, actor="tester")
    db.commit()
    return db.get(AutomationRun, run.id)


@pytest.fixture()
def auto_settings(settings):
    # Simulated monitoring: the actions under test run real cycles over
    # scripted data, with zero network I/O.
    return settings.model_copy(
        update={"automation_engine_enabled": True, "monitoring_mode": "simulated"}
    )


# ---------------------------------------------------------------------------
# Registry invariants
# ---------------------------------------------------------------------------


def test_registry_exposes_exactly_the_four_phase6_actions():
    assert set(ACTIONS) == {
        "run_monitoring_cycle",
        "generate_diagnostic_report",
        "re_evaluate_monitoring_condition",
        "notify_in_app",
    }


def test_catalogue_matches_registry():
    catalogue = action_catalog()
    assert {entry["action_type"] for entry in catalogue} == set(ACTIONS)
    for entry in catalogue:
        assert entry["default_risk"] in {"low", "medium", "high"}
        assert entry["allowed_risks"]


def test_get_action_raises_for_unknown():
    with pytest.raises(UnknownActionError):
        get_action("reboot_router")


def test_registry_rejects_duplicate_registration():
    from app.automations.actions import ActionConfigBase, ActionRegistration, register_action

    class _Config(ActionConfigBase):
        pass

    with pytest.raises(ValueError, match="already registered"):
        register_action(
            ActionRegistration(
                action_type="run_monitoring_cycle",
                label="dup",
                description="dup",
                expected_effect="dup",
                default_risk=ACTIONS["run_monitoring_cycle"].default_risk,
                allowed_risks=(ACTIONS["run_monitoring_cycle"].default_risk,),
                config_model=_Config,
                execute=lambda ctx: ({}, {}),
            )
        )


# ---------------------------------------------------------------------------
# run_monitoring_cycle
# ---------------------------------------------------------------------------


def test_run_monitoring_cycle_executes_and_verifies(db, auto_settings):
    device = _device(db)
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    run = _seed_run(db, auto_settings, action_type="run_monitoring_cycle", action_config={})

    finished = _approve_and_execute(db, auto_settings, run)
    assert finished.status is RunStatus.SUCCEEDED
    assert finished.result["cycle_completed"] is True
    assert finished.result["simulated"] is True
    assert finished.result["targets_probed"] == 1
    assert finished.verification["cycle_completed"] is True
    # The cycle really wrote evidence.
    assert db.scalar(select(Metric).limit(1)) is not None
    assert db.query(Metric).filter(Metric.device_id == device.id).count() >= 1


def test_run_monitoring_cycle_simulate_override_requires_simulated_mode(db, settings):
    """Refuses to fabricate results under any non-simulated mode."""
    live_settings = settings.model_copy(
        update={
            "automation_engine_enabled": True,
            "monitoring_mode": "live",
            "network_cidr": "192.168.1.0/24",
        }
    )
    device = _device(db, ip="192.168.1.202")
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    run = _seed_run(
        db, live_settings, action_type="run_monitoring_cycle", action_config={"simulate": True}
    )
    automation_engine.approve_run(db, run.id, actor="t")
    finished = automation_engine.execute_run(db, live_settings, run.id, actor="t")
    db.commit()
    finished = db.get(AutomationRun, run.id)
    assert finished.status is RunStatus.FAILED
    assert "simulated" in (finished.error or "").lower() or (
        "MONITORING_MODE" in (finished.error or "")
    )


def test_run_monitoring_cycle_opted_out_of_trigger_feedback(db, auto_settings):
    """The action's own cycle must not spawn proposals for what it observes."""
    device = _device(db, ip="192.168.1.203")
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    run = _seed_run(db, auto_settings, action_type="run_monitoring_cycle", action_config={})

    _approve_and_execute(db, auto_settings, run)
    other_runs = db.query(AutomationRun).filter(AutomationRun.id != run.id).count()
    assert other_runs == 0, "the action's cycle must not trigger the engine"


# ---------------------------------------------------------------------------
# generate_diagnostic_report
# ---------------------------------------------------------------------------


def test_diagnostic_report_action_creates_a_report(db, auto_settings):
    device = _device(db, ip="192.168.1.204")
    incident = _incident_for(db, device)
    run = _seed_run(
        db, auto_settings,
        action_type="generate_diagnostic_report",
        action_config={"window_seconds": 3600},
        device=device,
        incident=incident,
    )
    finished = _approve_and_execute(db, auto_settings, run)
    assert finished.status is RunStatus.SUCCEEDED, finished.error
    report_id = uuid.UUID(finished.result["report_id"])
    report = db.get(DiagnosticReport, report_id)
    assert report is not None
    assert report.devices and report.devices[0].id == device.id
    assert finished.verification["report_persisted"] is True
    # The action must not touch incident state.
    db.expire_all()
    assert db.get(Incident, incident.id).status is IncidentStatus.OPEN


def test_diagnostic_report_requires_device_or_incident_context(db, auto_settings):
    run = _seed_run(
        db, auto_settings,
        action_type="generate_diagnostic_report",
        action_config={},
    )
    automation_engine.approve_run(db, run.id, actor="t")
    finished = automation_engine.execute_run(db, auto_settings, run.id, actor="t")
    db.commit()
    finished = db.get(AutomationRun, run.id)
    assert finished.status is RunStatus.FAILED
    assert "device or incident" in (finished.error or "")


def test_diagnostic_report_window_is_validated(db, auto_settings):
    with pytest.raises(AutomationValidationError):
        automation_engine.create_policy(
            db, auto_settings,
            name="bad window",
            trigger_kind=TriggerKind.INCIDENT_OPENED,
            trigger_config={},
            action_type="generate_diagnostic_report",
            action_config={"window_seconds": 10},  # below the 300s floor
        )


# ---------------------------------------------------------------------------
# re_evaluate_monitoring_condition
# ---------------------------------------------------------------------------


def test_re_evaluate_condition_reports_open_and_closed(db, auto_settings):
    device = _device(db, ip="192.168.1.205")
    # An open ICMP condition for this device.
    db.add(Event(device_id=device.id, event_type=EventType.DEVICE_UNREACHABLE,
                 severity="critical", message="unreachable"))
    db.commit()
    run = _seed_run(
        db, auto_settings,
        action_type="re_evaluate_monitoring_condition",
        action_config={},
        device=device,
    )
    finished = _approve_and_execute(db, auto_settings, run)
    assert finished.status is RunStatus.SUCCEEDED, finished.error
    conditions = finished.result["conditions"]
    assert conditions["icmp"]["open"] is True
    assert finished.verification["open_conditions"] == 1

    # Close the condition; re-evaluation must now say closed.
    db.add(Event(device_id=device.id, event_type=EventType.DEVICE_RECOVERED,
                 severity="info", message="recovered"))
    db.commit()
    second = _seed_run(
        db, auto_settings,
        action_type="re_evaluate_monitoring_condition",
        action_config={},
        device=device,
    )
    finished2 = _approve_and_execute(db, auto_settings, second)
    assert finished2.result["conditions"]["icmp"]["open"] is False
    assert finished2.verification["open_conditions"] == 0


def test_re_evaluate_condition_refuses_without_device_context(db, auto_settings):
    run = _seed_run(
        db, auto_settings,
        action_type="re_evaluate_monitoring_condition",
        action_config={},
    )
    automation_engine.approve_run(db, run.id, actor="t")
    finished = automation_engine.execute_run(db, auto_settings, run.id, actor="t")
    db.commit()
    finished = db.get(AutomationRun, run.id)
    assert finished.status is RunStatus.FAILED


# ---------------------------------------------------------------------------
# notify_in_app
# ---------------------------------------------------------------------------


def test_notify_in_app_creates_the_notification(db, auto_settings):
    device = _device(db, ip="192.168.1.206")
    run = _seed_run(
        db, auto_settings,
        action_type="notify_in_app",
        action_config={"message": "maintenance window started", "severity": "warning"},
        device=device,
    )
    finished = _approve_and_execute(db, auto_settings, run)
    assert finished.status is RunStatus.SUCCEEDED, finished.error
    # The run has several notifications (approval requested, approved, result);
    # pin the one the action itself produced.
    note = db.scalar(
        select(Notification).where(
            Notification.automation_run_id == run.id,
            Notification.category == NotificationCategory.AUTOMATION,
        )
    )
    assert note is not None
    assert note.title
    assert note.category is NotificationCategory.AUTOMATION
    assert note.read_at is None
    assert note.details["action"] == "notify_in_app"
    assert note.device_id == device.id


def test_notify_in_app_rejects_empty_message_at_policy_time(db, auto_settings):
    with pytest.raises(AutomationValidationError):
        automation_engine.create_policy(
            db, auto_settings,
            name="empty note",
            trigger_kind=TriggerKind.INCIDENT_OPENED,
            trigger_config={},
            action_type="notify_in_app",
            action_config={"message": ""},
        )


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------


def test_unexpected_action_bug_is_a_failed_run_not_a_500(db, auto_settings, monkeypatch):
    """Even a bug inside an executor degrades to FAILED + audit + notification."""
    device = _device(db, ip="192.168.1.207")
    run = _seed_run(
        db, auto_settings,
        action_type="re_evaluate_monitoring_condition",
        action_config={},
        device=device,
    )
    automation_engine.approve_run(db, run.id, actor="t")

    from app.automations import engine as engine_module

    original = engine_module.get_action

    def _explode(action_type: str):
        registration = original(action_type)

        class _Broken:
            config_model = registration.config_model

            def execute(self, ctx):
                raise ZeroDivisionError("simulated bug")

        return _Broken()

    monkeypatch.setattr(engine_module, "get_action", _explode)
    try:
        finished = automation_engine.execute_run(db, auto_settings, run.id, actor="t")
    finally:
        monkeypatch.undo()
    db.commit()
    finished = db.get(AutomationRun, run.id)
    assert finished.status is RunStatus.FAILED
    assert "ZeroDivisionError" in (finished.error or "")
    assert finished.duration_ms is not None
    # The failure is visible in the audit trail and the notification center.
    from app.models import AuditEvent

    failed = db.query(AuditEvent).filter(AuditEvent.event_type == "execution.failed").count()
    assert failed == 1
