"""API tests: approval queue, decisions, explicit execution, cancellation, expiry.

The contract under test: a decision and an execution are two separate calls,
and neither can be replayed. All actions here are simulated; no network.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

API = "/api/v1"


def _seed_pending_run(
    client,
    action_type: str = "run_monitoring_cycle",
    action_config: dict | None = None,
    name: str = "lifecycle policy",
):
    """Create an enabled policy and one manual pending run; return both."""
    resp = client.post(
        f"{API}/automations/policies",
        json={
            "name": name,
            "description": "",
            "trigger_kind": "incident_opened",
            "trigger_config": {"group_classes": ["reachability"]},
            "action_type": action_type,
            "action_config": action_config if action_config is not None else {},
            "risk_level": "low",
        },
    )
    assert resp.status_code == 201, resp.text
    policy = resp.json()
    client.post(f"{API}/automations/policies/{policy['id']}/enable", json={"enabled": True})
    run_resp = client.post(
        f"{API}/automations/policies/{policy['id']}/trigger", json={"reason": "test"}
    )
    assert run_resp.status_code == 201, run_resp.text
    return policy, run_resp.json()


# ---------------------------------------------------------------------------
# The approval queue
# ---------------------------------------------------------------------------


def test_approval_queue_is_empty_at_start(make_client):
    client = make_client(automation_engine_enabled=True)
    resp = client.get(f"{API}/approvals/pending")
    assert resp.status_code == 200
    assert resp.json() == {"count": 0, "items": []}


def test_approval_queue_shows_the_full_proposal(make_client):
    client = make_client(automation_engine_enabled=True)
    _seed_pending_run(client)
    resp = client.get(f"{API}/approvals/pending")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    item = body["items"][0]
    # Everything an approver needs to decide is present.
    assert item["policy_name"] == "lifecycle policy"
    assert item["action_type"] == "run_monitoring_cycle"
    assert item["reason"]
    assert item["expected_effect"]
    assert item["risk_level"] == "low"
    assert item["status"] == "pending_approval"
    assert item["approved_by"] is None


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


def test_approve_records_actor_timestamp_and_comment(make_client):
    client = make_client(automation_engine_enabled=True)
    _, run = _seed_pending_run(client)
    resp = client.post(
        f"{API}/approvals/{run['id']}/approve",
        json={"comment": "looks fine, go ahead"},
        headers={"X-Actor": "awx1565126"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "approved"
    assert body["approved_by"] == "awx1565126"
    assert body["approved_at"] is not None
    assert body["approval_comment"] == "looks fine, go ahead"
    # No longer in the pending queue.
    assert client.get(f"{API}/approvals/pending").json()["count"] == 0


def test_approve_defaults_actor_to_operator(make_client):
    client = make_client(automation_engine_enabled=True)
    _, run = _seed_pending_run(client)
    resp = client.post(f"{API}/approvals/{run['id']}/approve", json={})
    assert resp.status_code == 200
    assert resp.json()["approved_by"] == "operator"


def test_duplicate_approval_is_refused(make_client):
    client = make_client(automation_engine_enabled=True)
    _, run = _seed_pending_run(client)
    assert client.post(f"{API}/approvals/{run['id']}/approve", json={}).status_code == 200
    resp = client.post(f"{API}/approvals/{run['id']}/approve", json={})
    assert resp.status_code == 409
    assert "already" in resp.json()["detail"] or "pending_approval" in resp.json()["detail"]


def test_reject_records_actor_and_comment(make_client):
    client = make_client(automation_engine_enabled=True)
    _, run = _seed_pending_run(client)
    resp = client.post(
        f"{API}/approvals/{run['id']}/reject",
        json={"comment": "not during the day"},
        headers={"X-Actor": "second-humans"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "rejected"
    assert body["rejected_by"] == "second-humans"
    assert body["rejection_comment"] == "not during the day"
    assert client.get(f"{API}/approvals/pending").json()["count"] == 0


def test_reject_after_approve_is_refused(make_client):
    client = make_client(automation_engine_enabled=True)
    _, run = _seed_pending_run(client)
    client.post(f"{API}/approvals/{run['id']}/approve", json={})
    resp = client.post(f"{API}/approvals/{run['id']}/reject", json={})
    assert resp.status_code == 409


def test_decide_unknown_run_is_404(make_client):
    client = make_client(automation_engine_enabled=True)
    assert client.post(f"{API}/approvals/{uuid.uuid4()}/approve", json={}).status_code == 404


# ---------------------------------------------------------------------------
# Explicit execution
# ---------------------------------------------------------------------------


def test_execute_refused_before_approval(make_client):
    client = make_client(automation_engine_enabled=True, monitoring_mode="simulated")
    _, run = _seed_pending_run(client)
    resp = client.post(f"{API}/automations/runs/{run['id']}/execute")
    assert resp.status_code == 409
    assert "approved" in resp.json()["detail"]


def test_execute_refused_after_rejection(make_client):
    client = make_client(automation_engine_enabled=True, monitoring_mode="simulated")
    _, run = _seed_pending_run(client)
    client.post(f"{API}/approvals/{run['id']}/reject", json={})
    resp = client.post(f"{API}/automations/runs/{run['id']}/execute")
    assert resp.status_code == 409


def test_execute_refused_for_unknown_run(make_client):
    client = make_client(automation_engine_enabled=True)
    assert client.post(f"{API}/automations/runs/{uuid.uuid4()}/execute").status_code == 404


def test_full_lifecycle_approve_then_execute_succeeds(make_client):
    """PENDING_APPROVAL -> APPROVED -> EXECUTING -> SUCCEEDED, all auditable."""
    client = make_client(automation_engine_enabled=True, monitoring_mode="simulated")
    policy, run = _seed_pending_run(client)

    # Approve.
    approved = client.post(
        f"{API}/approvals/{run['id']}/approve",
        json={"comment": "ok"},
        headers={"X-Actor": "awx1565126"},
    ).json()
    assert approved["status"] == "approved"

    # The approved run waits: approval alone never executes.
    after_approval = client.get(f"{API}/automations/runs/{run['id']}").json()
    assert after_approval["status"] == "approved"
    assert after_approval["result"] is None

    # Explicit execution.
    executed = client.post(
        f"{API}/automations/runs/{run['id']}/execute",
        headers={"X-Actor": "awx1565126"},
    )
    assert executed.status_code == 200, executed.text
    body = executed.json()
    assert body["status"] == "succeeded"
    assert body["executed_by"] == "awx1565126"
    assert body["executed_at"] is not None
    assert body["finished_at"] is not None
    assert body["duration_ms"] is not None and body["duration_ms"] >= 0
    assert isinstance(body["result"], dict)
    assert body["result"]["cycle_completed"] is True
    assert isinstance(body["verification"], dict)
    assert body["verification"]["cycle_completed"] is True

    # Re-execution is refused; the run is terminal.
    again = client.post(f"{API}/automations/runs/{run['id']}/execute")
    assert again.status_code == 409


def test_execution_of_expired_approval_is_refused(make_client, db):
    client = make_client(automation_engine_enabled=True, automation_approval_ttl_seconds=60)
    _, run = _seed_pending_run(client)
    run_id = uuid.UUID(run["id"])

    from app.models import AutomationRun

    stored = db.get(AutomationRun, run_id)
    assert stored is not None
    stored.expires_at = stored.expires_at - timedelta(minutes=10)
    db.commit()
    db.expire_all()

    # The queue sweep marks it expired on read.
    queue = client.get(f"{API}/approvals/pending").json()
    assert queue["count"] == 0
    status = client.get(f"{API}/automations/runs/{run_id}").json()
    assert status["status"] == "expired"

    # Late decisions and execution are all refused.
    assert client.post(f"{API}/approvals/{run_id}/approve", json={}).status_code == 409
    assert client.post(f"{API}/automations/runs/{run_id}/execute").status_code == 409

    # The expiry is in the audit trail.
    audit = client.get(f"{API}/audit/events", params={"event_type": "approval.expired"}).json()
    assert audit["total"] >= 1
    assert audit["items"][0]["entity_id"] == str(run_id)


def test_expiry_sweep_leaves_unexpired_runs_alone(make_client):
    client = make_client(automation_engine_enabled=True, automation_approval_ttl_seconds=900)
    _, run = _seed_pending_run(client)
    resp = client.get(f"{API}/approvals/pending")
    assert resp.json()["count"] == 1
    assert resp.json()["items"][0]["status"] == "pending_approval"


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------


def test_cancel_pending_run(make_client):
    client = make_client(automation_engine_enabled=True)
    _, run = _seed_pending_run(client)
    resp = client.post(
        f"{API}/automations/runs/{run['id']}/cancel",
        json={"reason": "changed my mind"},
        headers={"X-Actor": "awx1565126"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "cancelled"
    assert body["cancelled_by"] == "awx1565126"
    assert body["cancellation_reason"] == "changed my mind"

    # Cancelled is terminal.
    assert client.post(f"{API}/automations/runs/{run['id']}/cancel", json={}).status_code == 409
    assert client.post(f"{API}/automations/runs/{run['id']}/execute").status_code == 409


def test_cancel_approved_run(make_client):
    client = make_client(automation_engine_enabled=True)
    _, run = _seed_pending_run(client)
    client.post(f"{API}/approvals/{run['id']}/approve", json={})
    resp = client.post(f"{API}/automations/runs/{run['id']}/cancel", json={})
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"


def test_cancel_succeeded_run_refused(make_client):
    client = make_client(automation_engine_enabled=True, monitoring_mode="simulated")
    _, run = _seed_pending_run(client)
    client.post(f"{API}/approvals/{run['id']}/approve", json={})
    client.post(f"{API}/automations/runs/{run['id']}/execute")
    resp = client.post(f"{API}/automations/runs/{run['id']}/cancel", json={})
    assert resp.status_code == 409


# ---------------------------------------------------------------------------
# Correlation: the request id lands in the audit record
# ---------------------------------------------------------------------------


def test_api_operations_carry_the_request_id_in_the_audit(make_client):
    client = make_client(automation_engine_enabled=True)
    policy, run = _seed_pending_run(client)
    request_id = "phase6-verify-123"
    client.post(
        f"{API}/approvals/{run['id']}/approve",
        json={},
        headers={"X-Request-ID": request_id},
    )
    audit = client.get(f"{API}/audit/events", params={"event_type": "approval.approved"}).json()
    assert audit["total"] == 1
    assert audit["items"][0]["entity_id"] == run["id"]
    assert audit["items"][0]["correlation_id"] == request_id
