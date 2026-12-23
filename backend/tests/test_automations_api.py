"""API tests: automation status, action catalogue, policies, runs, manual trigger.

All hermetic: temporary SQLite, simulated data, zero network. The engine is
disabled by default in the base fixture; tests that need it opt in via
`make_client(automation_engine_enabled=True)`.
"""

from __future__ import annotations

import uuid

API = "/api/v1"


def _policy_payload(**overrides: object) -> dict:
    payload: dict = {
        "name": "reachability responder",
        "description": "proposes a monitoring cycle when a device goes down",
        "trigger_kind": "incident_opened",
        "trigger_config": {"group_classes": ["reachability"], "min_severity": "high"},
        "action_type": "run_monitoring_cycle",
        "action_config": {},
        "risk_level": "low",
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# Status and catalogue
# ---------------------------------------------------------------------------


def test_status_reports_engine_disabled_by_default(client):
    resp = client.get(f"{API}/automations/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["engine_enabled"] is False
    assert body["engine_blocker"]
    assert "AUTOMATION_ENGINE_ENABLED" in body["engine_blocker"]
    assert body["policies_total"] == 0
    assert body["policies_enabled"] == 0
    assert body["pending_approvals"] == 0
    assert body["actions_registered"] == 4
    assert body["runs_by_status"] == {}


def test_status_reports_engine_enabled(make_client):
    client = make_client(automation_engine_enabled=True)
    resp = client.get(f"{API}/automations/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["engine_enabled"] is True
    assert body["engine_blocker"] is None
    assert body["approval_ttl_seconds"] == 900


def test_action_catalogue_lists_all_registered_actions(client):
    resp = client.get(f"{API}/automations/actions")
    assert resp.status_code == 200
    body = resp.json()
    types = {action["action_type"] for action in body["actions"]}
    assert types == {
        "run_monitoring_cycle",
        "generate_diagnostic_report",
        "re_evaluate_monitoring_condition",
        "notify_in_app",
    }
    for action in body["actions"]:
        assert action["label"]
        assert action["description"]
        assert action["expected_effect"]
        assert action["allowed_risks"]
        assert "simulate" in action["config_fields"] or (
            action["action_type"] != "run_monitoring_cycle"
        )
    # The registry is closed: the note must say so honestly.
    assert "no arbitrary command execution" in body["note"]


# ---------------------------------------------------------------------------
# Policy CRUD
# ---------------------------------------------------------------------------


def test_create_policy_refused_while_engine_disabled(client):
    resp = client.post(f"{API}/automations/policies", json=_policy_payload())
    assert resp.status_code == 409
    assert "AUTOMATION_ENGINE_ENABLED" in resp.json()["detail"]


def test_create_policy_disabled_by_default(make_client):
    client = make_client(automation_engine_enabled=True)
    resp = client.post(f"{API}/automations/policies", json=_policy_payload())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["enabled"] is False
    assert body["requires_approval"] is True
    assert body["name"] == "reachability responder"
    assert body["trigger_kind"] == "incident_opened"


def test_create_policy_unknown_action_refused(make_client):
    client = make_client(automation_engine_enabled=True)
    resp = client.post(
        f"{API}/automations/policies",
        json=_policy_payload(action_type="reboot_router"),
    )
    assert resp.status_code == 422
    assert "reboot_router" in resp.json()["detail"]


def test_create_policy_unknown_action_config_key_refused(make_client):
    client = make_client(automation_engine_enabled=True)
    resp = client.post(
        f"{API}/automations/policies",
        json=_policy_payload(action_config={"simulate": True, "rogue_key": 1}),
    )
    assert resp.status_code == 422


def test_create_policy_bad_trigger_config_refused(make_client):
    client = make_client(automation_engine_enabled=True)
    # Unknown event type in a monitoring_event trigger.
    resp = client.post(
        f"{API}/automations/policies",
        json=_policy_payload(
            trigger_kind="monitoring_event",
            trigger_config={"event_types": ["NOT_A_REAL_EVENT"]},
        ),
    )
    assert resp.status_code == 422
    # Empty event list.
    resp = client.post(
        f"{API}/automations/policies",
        json=_policy_payload(trigger_kind="monitoring_event", trigger_config={"event_types": []}),
    )
    assert resp.status_code == 422
    # Unknown incident group class.
    resp = client.post(
        f"{API}/automations/policies",
        json=_policy_payload(trigger_config={"group_classes": ["not_a_group"]}),
    )
    assert resp.status_code == 422


def test_create_policy_risk_must_be_allowed_by_the_action(make_client):
    client = make_client(automation_engine_enabled=True)
    resp = client.post(
        f"{API}/automations/policies",
        json=_policy_payload(
            action_type="generate_diagnostic_report",
            risk_level="high",  # report generation only allows low
        ),
    )
    assert resp.status_code == 422
    assert "risk" in resp.json()["detail"].lower()


def test_create_policy_duplicate_name_refused_case_insensitively(make_client):
    client = make_client(automation_engine_enabled=True)
    assert client.post(f"{API}/automations/policies", json=_policy_payload()).status_code == 201
    resp = client.post(
        f"{API}/automations/policies", json=_policy_payload(name="Reachability Responder")
    )
    assert resp.status_code == 422
    assert "already exists" in resp.json()["detail"]


def test_policy_listing_filters_and_paginates(make_client):
    client = make_client(automation_engine_enabled=True)
    client.post(f"{API}/automations/policies", json=_policy_payload(name="policy one"))
    client.post(f"{API}/automations/policies", json=_policy_payload(name="policy two"))
    resp = client.post(f"{API}/automations/policies", json=_policy_payload(name="policy three"))
    assert resp.status_code == 201
    policy_id = resp.json()["id"]
    client.post(f"{API}/automations/policies/{policy_id}/enable", json={"enabled": True})

    all_list = client.get(f"{API}/automations/policies").json()
    assert all_list["total"] == 3

    enabled_list = client.get(f"{API}/automations/policies", params={"enabled": True}).json()
    assert enabled_list["total"] == 1
    assert enabled_list["items"][0]["name"] == "policy three"

    paged = client.get(f"{API}/automations/policies", params={"limit": 2, "offset": 1}).json()
    assert paged["count"] == 2
    assert paged["total"] == 3

    invalid = client.get(f"{API}/automations/policies", params={"limit": 0})
    assert invalid.status_code == 422


def test_policy_detail_404_for_unknown(make_client):
    client = make_client(automation_engine_enabled=True)
    resp = client.get(f"{API}/automations/policies/{uuid.uuid4()}")
    assert resp.status_code == 404


def test_policy_update_revalidates_everything(make_client):
    client = make_client(automation_engine_enabled=True)
    created = client.post(f"{API}/automations/policies", json=_policy_payload()).json()

    updated = client.patch(
        f"{API}/automations/policies/{created['id']}",
        json={
            "name": "renamed policy",
            "description": "new",
            "trigger_kind": "monitoring_event",
            "trigger_config": {"event_types": ["TCP_CHECK_FAILED"]},
            "action_type": "notify_in_app",
            "action_config": {"message": "hello"},
            "risk_level": "low",
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["name"] == "renamed policy"
    assert body["action_type"] == "notify_in_app"
    assert body["trigger_config"] == {"event_types": ["TCP_CHECK_FAILED"]}

    # A rename to a taken name is refused.
    other = client.post(f"{API}/automations/policies", json=_policy_payload(name="taken")).json()
    bad = client.patch(
        f"{API}/automations/policies/{created['id']}",
        json={
            "name": "taken",
            "trigger_kind": "monitoring_event",
            "trigger_config": {"event_types": ["TCP_CHECK_FAILED"]},
            "action_type": "notify_in_app",
            "action_config": {"message": "hi"},
            "risk_level": "low",
        },
    )
    assert bad.status_code == 422
    assert other["name"] == "taken"


def test_policy_update_refused_while_engine_disabled(make_client):
    client_on = make_client(automation_engine_enabled=True)
    created = client_on.post(f"{API}/automations/policies", json=_policy_payload()).json()
    client_off = make_client()
    resp = client_off.patch(
        f"{API}/automations/policies/{created['id']}",
        json={
            "name": "nope",
            "trigger_kind": "incident_opened",
            "trigger_config": {},
            "action_type": "run_monitoring_cycle",
            "action_config": {},
            "risk_level": "low",
        },
    )
    assert resp.status_code == 409


def test_enable_and_disable_policy(make_client):
    client = make_client(automation_engine_enabled=True)
    created = client.post(f"{API}/automations/policies", json=_policy_payload()).json()

    enabled = client.post(
        f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True}
    )
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True

    disabled = client.post(
        f"{API}/automations/policies/{created['id']}/enable", json={"enabled": False}
    )
    assert disabled.json()["enabled"] is False

    # Toggling to the same state is an idempotent no-op.
    again = client.post(
        f"{API}/automations/policies/{created['id']}/enable", json={"enabled": False}
    )
    assert again.status_code == 200
    assert again.json()["enabled"] is False


def test_enable_refused_while_engine_disabled(make_client):
    client_on = make_client(automation_engine_enabled=True)
    created = client_on.post(f"{API}/automations/policies", json=_policy_payload()).json()
    client_off = make_client()
    resp = client_off.post(
        f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True}
    )
    assert resp.status_code == 409


# ---------------------------------------------------------------------------
# Manual trigger and runs
# ---------------------------------------------------------------------------


def test_manual_trigger_creates_pending_approval(make_client):
    client = make_client(automation_engine_enabled=True)
    created = client.post(f"{API}/automations/policies", json=_policy_payload()).json()
    client.post(f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True})

    resp = client.post(
        f"{API}/automations/policies/{created['id']}/trigger",
        json={"reason": "operator asked for a cycle"},
    )
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["status"] == "pending_approval"
    assert run["policy_name"] == "reachability responder"
    assert run["action_type"] == "run_monitoring_cycle"
    assert run["reason"] == "operator asked for a cycle"
    assert run["expected_effect"]
    assert run["expires_at"] > run["requested_at"]


def test_manual_trigger_refused_for_disabled_policy(make_client):
    client = make_client(automation_engine_enabled=True)
    created = client.post(f"{API}/automations/policies", json=_policy_payload()).json()
    resp = client.post(f"{API}/automations/policies/{created['id']}/trigger", json={})
    assert resp.status_code == 422
    assert "disabled" in resp.json()["detail"]


def test_manual_trigger_refused_while_engine_disabled(make_client):
    client_on = make_client(automation_engine_enabled=True)
    created = client_on.post(f"{API}/automations/policies", json=_policy_payload()).json()
    client_on.post(f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True})
    client_off = make_client()
    resp = client_off.post(f"{API}/automations/policies/{created['id']}/trigger", json={})
    assert resp.status_code == 409


def test_run_listing_filters_by_status_and_policy(make_client):
    client = make_client(automation_engine_enabled=True)
    created = client.post(f"{API}/automations/policies", json=_policy_payload()).json()
    client.post(f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True})
    run_a = client.post(f"{API}/automations/policies/{created['id']}/trigger", json={}).json()
    client.post(f"{API}/automations/policies/{created['id']}/trigger", json={}).json()

    all_runs = client.get(f"{API}/automations/runs").json()
    assert all_runs["total"] == 2

    pending = client.get(f"{API}/automations/runs", params={"status": "pending_approval"}).json()
    assert pending["total"] == 2

    by_policy = client.get(
        f"{API}/automations/runs", params={"policy_id": created["id"]}
    ).json()
    assert by_policy["total"] == 2

    paged = client.get(f"{API}/automations/runs", params={"limit": 1, "offset": 1}).json()
    assert paged["count"] == 1
    assert paged["total"] == 2

    detail = client.get(f"{API}/automations/runs/{run_a['id']}").json()
    assert detail["id"] == run_a["id"]
    assert client.get(f"{API}/automations/runs/{uuid.uuid4()}").status_code == 404

    policy_scoped = client.get(f"{API}/automations/policies/{created['id']}/runs").json()
    assert policy_scoped["total"] == 2
    assert client.get(f"{API}/automations/policies/{uuid.uuid4()}/runs").status_code == 404


def test_idempotency_keys_differ_per_manual_attempt(make_client):
    """Two manual triggers are two deliberate decisions, so two runs."""
    client = make_client(automation_engine_enabled=True)
    created = client.post(f"{API}/automations/policies", json=_policy_payload()).json()
    client.post(f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True})
    run_a = client.post(f"{API}/automations/policies/{created['id']}/trigger", json={}).json()
    run_b = client.post(f"{API}/automations/policies/{created['id']}/trigger", json={}).json()
    assert run_a["id"] != run_b["id"]
    assert run_a["trigger_ref"] != run_b["trigger_ref"]
