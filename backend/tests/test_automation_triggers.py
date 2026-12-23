"""Trigger integration: monitoring cycles and investigations feed the engine.

The contract under test:

* An incident that opens during an investigation proposes a run (pending
  approval) — and only when the engine is enabled and a policy matches.
* A monitoring cycle's condition events match monitoring_event policies.
* An action's own cycle does not feed back into the engine.
* The feeding pipeline is never broken by the automation subsystem.
"""

from __future__ import annotations

from app.automations import engine as automation_engine
from app.core.config import Settings
from app.models import (
    AutomationPolicy,
    AutomationRun,
    Device,
    MonitorTarget,
    ProbeType,
    RiskLevel,
    RunStatus,
    TriggerKind,
)
from app.monitoring.simulated import refused, unreachable
from app.monitoring.thresholds import MonitoringThresholds
from app.services.diagnostics import run_investigation
from app.services.monitoring import run_cycle

# A single scripted failure is enough to open a condition in these tests;
# production defaults stay at their configured values.
FAST_OPEN = MonitoringThresholds(failure_threshold=1)


def _auto_settings(settings: Settings, **overrides: object) -> Settings:
    return settings.model_copy(update={"automation_engine_enabled": True, **overrides})


def _seed_unreachable(db, settings: Settings, device: Device) -> None:
    """One scripted ICMP failure: enough to open a condition in these tests.

    The cycle writes the metric and the condition event; automation evaluation
    is off so the seeding itself never feeds the engine under test.
    """
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    run_cycle(
        db,
        settings,
        overrides={device.ip_address: unreachable()},
        thresholds=FAST_OPEN,
        respect_intervals=True,
        evaluate_automations=False,
    )
    db.commit()


def _enabled_policy(
    session, *, name: str, trigger_kind: TriggerKind, trigger_config: dict,
    action_type: str = "run_monitoring_cycle",
) -> AutomationPolicy:
    policy = AutomationPolicy(
        name=name,
        enabled=True,
        trigger_kind=trigger_kind,
        trigger_config=trigger_config,
        action_type=action_type,
        action_config={},
        risk_level=RiskLevel.LOW,
        requires_approval=True,
    )
    session.add(policy)
    session.commit()
    return policy


# ---------------------------------------------------------------------------
# Investigation -> incident_opened trigger
# ---------------------------------------------------------------------------


def test_investigation_opening_an_incident_proposes_a_run(db, settings):
    device = Device(mac_address="aa:bb:cc:00:03:01", ip_address="192.168.1.210")
    db.add(device)
    db.commit()
    _enabled_policy(
        db,
        name="incident responder",
        trigger_kind=TriggerKind.INCIDENT_OPENED,
        trigger_config={"group_classes": ["reachability"], "min_severity": "high"},
        action_type="generate_diagnostic_report",
    )

    auto = _auto_settings(settings, monitoring_mode="simulated")
    _seed_unreachable(db, auto, device)
    result = run_investigation(
        db, auto, device_ids=[device.id], window_seconds=3600,
        create_incidents=True, auto_resolve=False,
    )
    db.commit()

    assert len(result.incident_sync.created) == 1
    opened = result.incident_sync.created[0]
    assert opened.status is not None
    runs = db.query(AutomationRun).all()
    assert len(runs) == 1
    run = runs[0]
    assert run.status is RunStatus.PENDING_APPROVAL
    assert run.action_type == "generate_diagnostic_report"
    assert run.incident_id == opened.id
    assert run.device_id == device.id
    assert run.trigger_ref == f"incident:{opened.id}"


def test_investigation_with_matching_policy_but_no_new_incident_proposes_nothing(db, settings):
    device = Device(mac_address="aa:bb:cc:00:03:02", ip_address="192.168.1.211")
    db.add(device)
    db.commit()
    _enabled_policy(
        db,
        name="incident responder",
        trigger_kind=TriggerKind.INCIDENT_OPENED,
        trigger_config={"group_classes": ["reachability"]},
    )
    auto = _auto_settings(settings, monitoring_mode="simulated")
    run_investigation(
        db, auto, device_ids=[device.id], window_seconds=3600,
        create_incidents=True, auto_resolve=False,
    )
    db.commit()
    # Healthy device -> no incident opened -> no proposal.
    assert db.query(AutomationRun).count() == 0


def test_investigation_with_engine_disabled_proposes_nothing(db, settings):
    device = Device(mac_address="aa:bb:cc:00:03:03", ip_address="192.168.1.212")
    db.add(device)
    db.commit()
    _enabled_policy(
        db,
        name="incident responder",
        trigger_kind=TriggerKind.INCIDENT_OPENED,
        trigger_config={},
    )
    # Engine OFF (default settings) even though monitoring is simulated.
    off = settings.model_copy(update={"monitoring_mode": "simulated"})
    _seed_unreachable(db, off, device)
    result = run_investigation(
        db, off, device_ids=[device.id], window_seconds=3600,
        create_incidents=True, auto_resolve=False,
    )
    db.commit()
    assert result.incident_sync.created
    assert db.query(AutomationRun).count() == 0


def test_investigation_reopens_not_proposes_for_an_existing_incident(db, settings):
    """Only *newly opened* incidents trigger; joining an existing one does not."""
    device = Device(mac_address="aa:bb:cc:00:03:04", ip_address="192.168.1.213")
    db.add(device)
    db.commit()
    _enabled_policy(
        db,
        name="incident responder",
        trigger_kind=TriggerKind.INCIDENT_OPENED,
        trigger_config={},
    )
    auto = _auto_settings(settings, monitoring_mode="simulated")
    _seed_unreachable(db, auto, device)
    first = run_investigation(
        db, auto, device_ids=[device.id], window_seconds=3600,
        create_incidents=True, auto_resolve=False,
    )
    db.commit()
    assert len(first.incident_sync.created) == 1
    assert db.query(AutomationRun).count() == 1

    # Second investigation: the incident already exists (now investigating),
    # so no new incident opens and no second proposal is made.
    second = run_investigation(
        db, auto, device_ids=[device.id], window_seconds=3600,
        create_incidents=True, auto_resolve=False,
    )
    db.commit()
    assert second.incident_sync.created == []
    assert db.query(AutomationRun).count() == 1


# ---------------------------------------------------------------------------
# Monitoring cycle -> monitoring_event trigger
# ---------------------------------------------------------------------------


def test_cycle_failure_events_match_monitoring_policies(db, settings):
    device = Device(mac_address="aa:bb:cc:00:03:05", ip_address="192.168.1.214")
    db.add(device)
    db.flush()
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    _enabled_policy(
        db,
        name="icmp watcher",
        trigger_kind=TriggerKind.MONITORING_EVENT,
        trigger_config={"event_types": ["DEVICE_UNREACHABLE"]},
        action_type="re_evaluate_monitoring_condition",
    )

    auto = _auto_settings(settings, monitoring_mode="simulated")
    result = run_cycle(
        db, auto,
        overrides={device.ip_address: unreachable()},
        thresholds=FAST_OPEN,
        respect_intervals=True,
        evaluate_automations=True,
    )
    db.commit()

    assert result.events, "a scripted unreachable probe must emit a condition event"
    runs = db.query(AutomationRun).all()
    assert len(runs) == 1
    run = runs[0]
    assert run.status is RunStatus.PENDING_APPROVAL
    assert run.event_id is not None
    assert run.device_id == device.id
    assert run.action_type == "re_evaluate_monitoring_condition"


def test_cycle_with_engine_disabled_writes_events_but_no_runs(db, settings):
    device = Device(mac_address="aa:bb:cc:00:03:06", ip_address="192.168.1.215")
    db.add(device)
    db.flush()
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    _enabled_policy(
        db,
        name="icmp watcher",
        trigger_kind=TriggerKind.MONITORING_EVENT,
        trigger_config={"event_types": ["DEVICE_UNREACHABLE"]},
    )
    off = settings.model_copy(update={"monitoring_mode": "simulated"})
    result = run_cycle(
        db, off, overrides={device.ip_address: unreachable()},
        thresholds=FAST_OPEN, respect_intervals=True,
    )
    db.commit()
    assert result.events, "events are evidence: they are written regardless of automation"
    assert db.query(AutomationRun).count() == 0


def test_cycle_with_no_matching_policy_writes_events_only(db, settings):
    device = Device(mac_address="aa:bb:cc:00:03:07", ip_address="192.168.1.216")
    db.add(device)
    db.flush()
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    # A policy exists but for a different event type.
    _enabled_policy(
        db,
        name="tcp only",
        trigger_kind=TriggerKind.MONITORING_EVENT,
        trigger_config={"event_types": ["TCP_CHECK_FAILED"]},
    )
    auto = _auto_settings(settings, monitoring_mode="simulated")
    result = run_cycle(
        db, auto, overrides={device.ip_address: unreachable()},
        thresholds=FAST_OPEN, respect_intervals=True,
    )
    db.commit()
    assert result.events
    assert db.query(AutomationRun).count() == 0


def test_cycle_action_opt_out_prevents_feedback_loop(db, settings):
    """The run_monitoring_cycle action passes evaluate_automations=False."""
    device = Device(mac_address="aa:bb:cc:00:03:08", ip_address="192.168.1.217")
    db.add(device)
    db.flush()
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    _enabled_policy(
        db,
        name="icmp watcher",
        trigger_kind=TriggerKind.MONITORING_EVENT,
        trigger_config={"event_types": ["DEVICE_UNREACHABLE"]},
    )
    auto = _auto_settings(settings, monitoring_mode="simulated")
    # This is what the action passes: its probes are verification, not triggers.
    result = run_cycle(
        db, auto,
        overrides={device.ip_address: unreachable()},
        thresholds=FAST_OPEN,
        respect_intervals=True,
        evaluate_automations=False,
    )
    db.commit()
    assert result.events
    assert db.query(AutomationRun).count() == 0


def test_broken_engine_never_breaks_the_cycle(db, settings, monkeypatch):
    """A crash inside the engine is swallowed by evaluate_triggers, not the cycle."""
    device = Device(mac_address="aa:bb:cc:00:03:09", ip_address="192.168.1.218")
    db.add(device)
    db.flush()
    db.add(MonitorTarget(device_id=device.id, probe_type=ProbeType.ICMP))
    db.commit()
    _enabled_policy(
        db,
        name="icmp watcher",
        trigger_kind=TriggerKind.MONITORING_EVENT,
        trigger_config={"event_types": ["DEVICE_UNREACHABLE"]},
    )
    auto = _auto_settings(settings, monitoring_mode="simulated")

    def _boom(*args, **kwargs):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(automation_engine, "_has_active_run", _boom)
    result = run_cycle(
        db, auto, overrides={device.ip_address: refused()},
        thresholds=FAST_OPEN, respect_intervals=True,
    )
    db.commit()
    # The cycle itself succeeded; the proposal just did not happen.
    assert result.probes_failed >= 1
    assert db.query(AutomationRun).count() == 0
