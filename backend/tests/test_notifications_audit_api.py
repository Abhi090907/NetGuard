"""API tests: notification center, read status, provider inventory, audit trail."""

from __future__ import annotations

import uuid

from app.models import Notification, NotificationCategory, Severity

API = "/api/v1"


def _notify(db, **kwargs):
    defaults = dict(
        severity=Severity.INFO,
        category=NotificationCategory.SYSTEM,
        title="Test notification",
        body="body",
    )
    defaults.update(kwargs)
    notification = Notification(**defaults)
    db.add(notification)
    db.commit()
    db.expire_all()
    return notification


# ---------------------------------------------------------------------------
# Listing and filters
# ---------------------------------------------------------------------------


def test_notifications_start_empty(client):
    resp = client.get(f"{API}/notifications")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 0
    assert body["items"] == []
    assert body["unread"] == 0


def test_notification_listing_is_newest_first_with_unread_count(db, client):
    _notify(db, title="older")
    _notify(db, title="newer")
    resp = client.get(f"{API}/notifications")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert body["unread"] == 2
    assert body["items"][0]["title"] == "newer"


def test_notification_filters(db, client):
    _notify(db, title="warning one", severity=Severity.WARNING)
    _notify(db, title="critical one", severity=Severity.CRITICAL)
    _notify(db, title="system one", category=NotificationCategory.SYSTEM)
    _notify(db, title="automation one", category=NotificationCategory.AUTOMATION)

    by_severity = client.get(
        f"{API}/notifications", params={"severity": "critical"}
    ).json()
    assert by_severity["total"] == 1
    assert by_severity["items"][0]["title"] == "critical one"

    by_category = client.get(
        f"{API}/notifications", params={"category": "automation"}
    ).json()
    assert by_category["total"] == 1
    assert by_category["items"][0]["title"] == "automation one"

    unread_only = client.get(f"{API}/notifications", params={"unread_only": True}).json()
    assert unread_only["total"] == 4


def test_notification_summary_counts_unread_by_severity(db, client):
    _notify(db, title="a", severity=Severity.WARNING)
    _notify(db, title="b", severity=Severity.CRITICAL)
    items = client.get(f"{API}/notifications").json()["items"]
    warning_id = next(item["id"] for item in items if item["severity"] == "warning")
    client.post(f"{API}/notifications/{warning_id}/read")

    resp = client.get(f"{API}/notifications/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["unread"] == 1
    assert body["by_severity"] == {"critical": 1}


# ---------------------------------------------------------------------------
# Read status
# ---------------------------------------------------------------------------


def test_mark_read_is_idempotent(db, client):
    notification = _notify(db)
    first = client.post(f"{API}/notifications/{notification.id}/read")
    assert first.status_code == 200
    assert first.json()["read_at"] is not None

    second = client.post(f"{API}/notifications/{notification.id}/read")
    assert second.status_code == 200
    assert second.json()["read_at"] == first.json()["read_at"]

    remaining = client.get(f"{API}/notifications").json()
    assert remaining["unread"] == 0


def test_mark_read_unknown_is_404(client):
    assert client.post(f"{API}/notifications/{uuid.uuid4()}/read").status_code == 404


def test_mark_all_read_reports_how_many_changed(db, client):
    _notify(db, title="one")
    _notify(db, title="two")
    _notify(db, title="three")

    resp = client.post(f"{API}/notifications/read-all")
    assert resp.status_code == 200
    body = resp.json()
    assert body["marked"] == 3
    assert body["remaining_unread"] == 0

    # Second call changes nothing.
    again = client.post(f"{API}/notifications/read-all")
    assert again.json()["marked"] == 0


# ---------------------------------------------------------------------------
# Provider inventory (status only — nothing external in Phase 6)
# ---------------------------------------------------------------------------


def test_provider_status_is_honest_about_phase6(client):
    resp = client.get(f"{API}/notifications/providers")
    assert resp.status_code == 200
    body = resp.json()
    by_provider = {provider["provider"]: provider for provider in body["providers"]}

    assert by_provider["in_app"]["enabled"] is True
    assert by_provider["in_app"]["configured"] is True
    assert by_provider["email"]["enabled"] is False
    assert by_provider["email"]["status"] == "not_configured"
    assert by_provider["telegram"]["enabled"] is False
    assert by_provider["webhook"]["enabled"] is False
    # Nothing claims a live external connection.
    assert all(
        not provider["enabled"]
        for name, provider in by_provider.items()
        if name != "in_app"
    )


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------


def test_audit_starts_empty_and_catalogue_is_stable(client):
    assert client.get(f"{API}/audit/events").json()["total"] == 0

    resp = client.get(f"{API}/audit/event-types")
    assert resp.status_code == 200
    body = resp.json()
    for expected in (
        "policy.created",
        "policy.updated",
        "policy.enabled",
        "policy.disabled",
        "approval.requested",
        "approval.approved",
        "approval.rejected",
        "approval.expired",
        "execution.started",
        "execution.succeeded",
        "execution.failed",
        "run.cancelled",
        "notification.generated",
        "engine.enabled",
        "engine.disabled",
    ):
        assert expected in body["event_types"]
    assert {"ok", "error", "denied"} <= set(body["outcomes"])


def test_audit_records_policy_lifecycle(make_client):
    client = make_client(automation_engine_enabled=True)
    created = client.post(
        f"{API}/automations/policies",
        json={
            "name": "audit me",
            "trigger_kind": "incident_opened",
            "trigger_config": {},
            "action_type": "notify_in_app",
            "action_config": {"message": "hi"},
            "risk_level": "low",
        },
    ).json()
    client.post(f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True})

    resp = client.get(f"{API}/audit/events", params={"entity_type": "automation_policy"})
    assert resp.status_code == 200
    events = {item["event_type"]: item for item in resp.json()["items"]}
    assert "policy.created" in events
    assert "policy.enabled" in events
    assert events["policy.created"]["entity_id"] == created["id"]
    assert events["policy.created"]["actor"] == "operator"
    assert events["policy.created"]["details"]["name"] == "audit me"
    assert events["policy.created"]["outcome"] == "ok"
    assert events["policy.created"]["occurred_at"]


def test_audit_is_searchable_and_filterable(make_client):
    client = make_client(automation_engine_enabled=True)
    created = client.post(
        f"{API}/automations/policies",
        json={
            "name": "findable policy",
            "trigger_kind": "incident_opened",
            "trigger_config": {},
            "action_type": "run_monitoring_cycle",
            "action_config": {},
            "risk_level": "low",
        },
    ).json()
    client.post(f"{API}/automations/policies/{created['id']}/enable", json={"enabled": True})

    by_actor = client.get(f"{API}/audit/events", params={"actor": "operator"}).json()
    assert by_actor["total"] >= 2

    by_outcome = client.get(f"{API}/audit/events", params={"outcome": "ok"}).json()
    assert by_outcome["total"] >= 2

    searched = client.get(
        f"{API}/audit/events", params={"search": "findable"}
    ).json()
    assert searched["total"] >= 1
    assert all(
        "findable" in item["details"].get("name", "") or "findable" in item["event_type"].lower()
        or "findable" in (item["entity_id"] or "").lower()
        for item in searched["items"]
    )

    by_type = client.get(f"{API}/audit/events", params={"event_type": "policy.created"}).json()
    assert by_type["total"] == 1
    assert by_type["items"][0]["entity_id"] == created["id"]

    # Pagination on the history works.
    paged = client.get(f"{API}/audit/events", params={"limit": 1, "offset": 0}).json()
    assert paged["count"] == 1
    assert paged["total"] >= 2


def test_audit_has_no_write_endpoints(client):
    """Append-only: the API surface has no way to edit or delete history."""
    target = f"{API}/audit/events/{uuid.uuid4()}"
    for method in ("put", "patch", "delete"):
        resp = getattr(client, method)(target)
        assert resp.status_code in (404, 405), f"{method} {target} -> {resp.status_code}"


def test_audit_rows_are_newest_first_and_carry_full_metadata(make_client):
    client = make_client(automation_engine_enabled=True)
    client.post(
        f"{API}/automations/policies",
        json={
            "name": "first audit",
            "trigger_kind": "incident_opened",
            "trigger_config": {},
            "action_type": "run_monitoring_cycle",
            "action_config": {},
            "risk_level": "low",
        },
    )
    client.post(
        f"{API}/automations/policies",
        json={
            "name": "second audit",
            "trigger_kind": "incident_opened",
            "trigger_config": {},
            "action_type": "run_monitoring_cycle",
            "action_config": {},
            "risk_level": "low",
        },
    )

    resp = client.get(f"{API}/audit/events")
    body = resp.json()
    assert body["total"] == 2
    # Newest first: the second creation is on top.
    assert body["items"][0]["details"]["name"] == "second audit"
    assert body["items"][1]["details"]["name"] == "first audit"
    for item in body["items"]:
        assert item["event_type"] == "policy.created"
        assert item["action"] == "create"
        assert item["actor"] == "operator"
        assert item["entity_type"] == "automation_policy"
        assert item["entity_id"]
        assert item["occurred_at"]
        assert item["created_at"]
