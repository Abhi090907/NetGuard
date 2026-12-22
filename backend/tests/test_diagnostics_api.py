"""API tests for incidents and diagnostics.

Focus areas: status codes, validation, pagination arithmetic and the promise that
investigation is synchronous (never `202`).
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from diagnostics_helpers import T0, seed_outage, seed_recovery, seed_service
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Incident, ProbeType

BASE = "/api/v1"
WINDOW_END = T0.isoformat()


def _investigate(client: TestClient, **payload: object) -> dict:
    body = {"window_end": WINDOW_END, **payload}
    response = client.post(f"{BASE}/diagnostics/investigate", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_investigate_is_synchronous_and_returns_full_report(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.70", hostname="cam-api")
    seed_outage(db, device)
    db.commit()

    response = client.post(
        f"{BASE}/diagnostics/investigate", json={"window_end": WINDOW_END}
    )

    assert response.status_code == 200, "investigations are synchronous, never 202"
    body = response.json()
    assert body["execution"] == "synchronous"
    report = body["report"]
    assert report["window_seconds"] >= 300
    assert report["rules_version"]
    assert report["summary"]
    assert report["limitations"]
    assert report["device_ids"] == [str(device.id)]
    assert report["finding_count"] == len(report["findings"])
    assert body["incidents"]["created"], "an actionable finding must open an incident"

    finding = next(
        item for item in report["findings"] if item["rule_id"] == "device_unreachable"
    )
    assert finding["statement_type"] == "hypothesis"
    assert finding["evidence_strength"] == "high"
    assert finding["alternatives"]


def test_investigate_rejects_unknown_device(client: TestClient) -> None:
    missing = uuid.uuid4()
    response = client.post(
        f"{BASE}/diagnostics/investigate",
        json={"device_ids": [str(missing)], "window_end": WINDOW_END},
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["unknown_device_ids"] == [str(missing)]


def test_investigate_rejects_future_window(client: TestClient) -> None:
    future = (T0 + timedelta(days=3650)).isoformat()
    response = client.post(
        f"{BASE}/diagnostics/investigate", json={"window_end": future}
    )

    assert response.status_code == 422
    assert "future" in str(response.json()["detail"])


def test_investigate_rejects_ambiguous_scope(client: TestClient) -> None:
    response = client.post(
        f"{BASE}/diagnostics/investigate",
        json={
            "device_ids": [str(uuid.uuid4())],
            "incident_id": str(uuid.uuid4()),
            "window_end": WINDOW_END,
        },
    )
    assert response.status_code == 422


def test_investigate_rejects_short_window(client: TestClient) -> None:
    response = client.post(
        f"{BASE}/diagnostics/investigate",
        json={"window_seconds": 60, "window_end": WINDOW_END},
    )
    assert response.status_code == 422


def test_investigate_unknown_incident_returns_404(client: TestClient) -> None:
    response = client.post(
        f"{BASE}/diagnostics/investigate",
        json={"incident_id": str(uuid.uuid4()), "window_end": WINDOW_END},
    )
    assert response.status_code == 404


def test_incident_list_filters_and_pagination(
    client: TestClient, db: Session, make_device
) -> None:
    first = make_device(ip="192.168.1.71", hostname="cam-one")
    second = make_device(ip="192.168.1.72", hostname="cam-two")
    seed_outage(db, first)
    db.commit()
    _investigate(client)
    db.commit()

    # Recover the first device before the second one fails, so the two outages
    # are independent rather than a correlated multi-device event.
    seed_recovery(db, first, at=T0 + timedelta(minutes=5))
    db.commit()
    _investigate(client, window_end=(T0 + timedelta(minutes=5)).isoformat())
    db.commit()

    seed_outage(db, second, at=T0 + timedelta(minutes=10))
    db.commit()
    _investigate(client, window_end=(T0 + timedelta(minutes=10)).isoformat())
    db.commit()

    listing = client.get(f"{BASE}/incidents").json()
    assert listing["total"] == 2
    assert listing["count"] == 2
    assert listing["limit"] == 50

    page = client.get(f"{BASE}/incidents", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 2
    assert page["count"] == 1
    assert page["offset"] == 1

    by_device = client.get(f"{BASE}/incidents", params={"device_id": str(first.id)}).json()
    assert by_device["total"] == 1
    assert by_device["items"][0]["device_id"] == str(first.id)

    active = client.get(f"{BASE}/incidents", params={"active_only": True}).json()
    assert active["total"] == 1, "the recovered incident is no longer active"

    resolved = client.get(f"{BASE}/incidents", params={"status": "resolved"}).json()
    assert resolved["total"] == 1


def test_incident_detail_includes_findings_and_timing(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.73", hostname="cam-detail")
    seed_outage(db, device)
    db.commit()
    created = _investigate(client)["incidents"]["created"][0]
    db.commit()

    detail = client.get(f"{BASE}/incidents/{created}").json()

    assert detail["id"] == created
    assert detail["device_ids"] == [str(device.id)]
    assert detail["duration_seconds"] >= 0
    assert detail["findings"], "detail must show why the incident exists"
    assert detail["event_ids"], "the linked monitoring events must be visible"
    assert detail["finding_count"] >= 1
    # Serialised as UTC: either the ISO `Z` suffix or an explicit offset.
    assert detail["opened_at"].endswith(("Z", "+00:00"))


def test_incident_detail_unknown_returns_404(client: TestClient) -> None:
    response = client.get(f"{BASE}/incidents/{uuid.uuid4()}")
    assert response.status_code == 404


def test_status_transitions_and_conflicts(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.74")
    seed_outage(db, device)
    db.commit()
    incident_id = _investigate(client)["incidents"]["created"][0]
    db.commit()

    to_investigating = client.patch(
        f"{BASE}/incidents/{incident_id}",
        json={"status": "investigating", "notes": "looking into it"},
    )
    assert to_investigating.status_code == 200
    assert to_investigating.json()["status"] == "investigating"

    same_status = client.patch(
        f"{BASE}/incidents/{incident_id}", json={"status": "investigating"}
    )
    assert same_status.status_code == 409

    resolved = client.post(
        f"{BASE}/incidents/{incident_id}/resolve",
        json={"notes": "Camera was unplugged."},
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolved_at"] is not None

    invalid = client.patch(
        f"{BASE}/incidents/{incident_id}", json={"status": "open"}
    )
    assert invalid.status_code == 409, "a resolved incident cannot silently go back to open"

    double_resolve = client.post(
        f"{BASE}/incidents/{incident_id}/resolve", json={"notes": "again"}
    )
    assert double_resolve.status_code == 409


def test_reopen_requires_reason_and_resolved_state(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.75")
    seed_outage(db, device)
    db.commit()
    incident_id = _investigate(client)["incidents"]["created"][0]
    db.commit()

    not_resolved = client.post(
        f"{BASE}/incidents/{incident_id}/reopen", json={"reason": "still broken"}
    )
    assert not_resolved.status_code == 409

    client.post(f"{BASE}/incidents/{incident_id}/resolve", json={"notes": "closed"})
    db.commit()

    missing_reason = client.post(f"{BASE}/incidents/{incident_id}/reopen", json={})
    assert missing_reason.status_code == 422

    too_short = client.post(
        f"{BASE}/incidents/{incident_id}/reopen", json={"reason": "x"}
    )
    assert too_short.status_code == 422

    reopened = client.post(
        f"{BASE}/incidents/{incident_id}/reopen",
        json={"reason": "Dropped again after 4 minutes."},
    )
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "reopened"
    assert reopened.json()["resolved_at"] is None


def test_incident_findings_endpoint(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.76")
    seed_outage(db, device)
    db.commit()
    incident_id = _investigate(client)["incidents"]["created"][0]
    db.commit()

    listing = client.get(f"{BASE}/incidents/{incident_id}/findings").json()
    assert listing["total"] >= 1
    assert all(item["incident_id"] == incident_id for item in listing["items"])

    assert client.get(f"{BASE}/incidents/{uuid.uuid4()}/findings").status_code == 404


def test_finding_and_evidence_endpoints(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.77", hostname="cam-evidence")
    seed_outage(db, device)
    db.commit()
    body = _investigate(client)
    db.commit()

    finding_id = next(
        item["id"]
        for item in body["report"]["findings"]
        if item["rule_id"] == "device_unreachable"
    )

    finding = client.get(f"{BASE}/diagnostics/findings/{finding_id}").json()
    assert finding["evidence"], "a finding must expose its evidence"
    for item in finding["evidence"]:
        assert item["reference"].startswith(("event:", "metric:", "device:"))
        assert item["observed_at"].endswith(("Z", "+00:00"))
        assert item["summary"]
        assert item["device_label"] == "cam-evidence"

    evidence = client.get(f"{BASE}/diagnostics/findings/{finding_id}/evidence").json()
    assert evidence["finding_id"] == finding_id
    assert evidence["total"] == len(finding["evidence"])

    first_page = client.get(
        f"{BASE}/diagnostics/findings/{finding_id}/evidence", params={"limit": 1}
    ).json()
    assert first_page["count"] == 1
    assert first_page["total"] == evidence["total"]

    assert client.get(f"{BASE}/diagnostics/findings/{uuid.uuid4()}").status_code == 404
    assert (
        client.get(f"{BASE}/diagnostics/findings/{uuid.uuid4()}/evidence").status_code
        == 404
    )


def test_findings_filters(
    client: TestClient,
    db: Session,
    make_device,
) -> None:
    device = make_device(ip="192.168.1.78")
    seed_outage(db, device)
    db.commit()
    _investigate(client)
    db.commit()

    by_rule = client.get(
        f"{BASE}/diagnostics/findings", params={"rule_id": "device_unreachable"}
    ).json()
    assert by_rule["total"] >= 1
    assert all(item["rule_id"] == "device_unreachable" for item in by_rule["items"])

    hypotheses = client.get(
        f"{BASE}/diagnostics/findings", params={"statement_type": "hypothesis"}
    ).json()
    assert all(item["statement_type"] == "hypothesis" for item in hypotheses["items"])

    high = client.get(f"{BASE}/diagnostics/findings", params={"min_strength": "high"}).json()
    assert all(item["evidence_strength"] == "high" for item in high["items"])
    assert high["total"] == len(high["items"])

    unknown_device = client.get(
        f"{BASE}/diagnostics/findings", params={"device_id": str(uuid.uuid4())}
    ).json()
    assert unknown_device["total"] == 0


def test_reports_list_detail_and_reproduce(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.79")
    seed_outage(db, device)
    db.commit()
    original = _investigate(client)["report"]
    db.commit()

    listing = client.get(f"{BASE}/diagnostics/reports").json()
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == original["id"]

    detail = client.get(f"{BASE}/diagnostics/reports/{original['id']}").json()
    assert detail["rules_version"] == original["rules_version"]
    assert detail["findings"], "a report detail must include its findings"
    assert detail["parameters"]["window_seconds"] == detail["window_seconds"]

    reproduced = client.post(
        f"{BASE}/diagnostics/reports/{original['id']}/reproduce"
    )
    assert reproduced.status_code == 200
    body = reproduced.json()
    assert body["report"]["id"] != original["id"]
    assert body["report"]["parameters"]["reproduces"] == original["id"]

    signature = lambda findings: sorted(  # noqa: E731
        (item["rule_id"], item["statement_type"], item["evidence_strength"], item["observed"])
        for item in findings
    )
    assert signature(body["report"]["findings"]) == signature(detail["findings"])
    # Reproduction must not touch incidents.
    assert body["incidents"] == {
        "created": [],
        "updated": [],
        "reopened": [],
        "resolved": [],
    }

    assert client.get(f"{BASE}/diagnostics/reports/{uuid.uuid4()}").status_code == 404
    assert (
        client.post(f"{BASE}/diagnostics/reports/{uuid.uuid4()}/reproduce").status_code
        == 404
    )


def test_incident_scoped_investigation_marks_investigating(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.80")
    seed_outage(db, device)
    db.commit()
    incident_id = _investigate(client)["incidents"]["created"][0]
    db.commit()

    body = _investigate(client, incident_id=incident_id)
    db.commit()

    assert body["report"]["incident_id"] == incident_id
    detail = client.get(f"{BASE}/incidents/{incident_id}").json()
    assert detail["status"] == "investigating"
    assert detail["investigation_count"] >= 2


def test_service_failure_incident_and_recovery_via_api(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.81", hostname="appliance-api")
    seed_service(db, device, probe_type=ProbeType.HTTP, failures=4, end=T0)
    db.commit()

    body = _investigate(client)
    db.commit()
    incident_id = body["incidents"]["created"][0]
    db.commit()

    detail = client.get(f"{BASE}/incidents/{incident_id}").json()
    assert detail["group_class"] == "service"

    # Recover the service and investigate again: the incident closes itself.
    seed_service(db, device, probe_type=ProbeType.HTTP, successes=6, end=T0 + timedelta(minutes=5))
    db.commit()
    recovered = _investigate(client, window_end=(T0 + timedelta(minutes=5)).isoformat())
    db.commit()

    assert recovered["incidents"]["resolved"] == [incident_id]
    assert client.get(f"{BASE}/incidents/{incident_id}").json()["status"] == "resolved"


def test_malformed_identifiers_are_rejected(client: TestClient) -> None:
    assert client.get(f"{BASE}/incidents/not-a-uuid").status_code == 422
    assert client.get(f"{BASE}/diagnostics/reports/not-a-uuid").status_code == 422
    assert client.get(f"{BASE}/diagnostics/findings/not-a-uuid").status_code == 422


def test_invalid_list_parameters_are_rejected(client: TestClient) -> None:
    assert client.get(f"{BASE}/incidents", params={"limit": 0}).status_code == 422
    assert client.get(f"{BASE}/incidents", params={"limit": 500}).status_code == 422
    assert client.get(f"{BASE}/incidents", params={"offset": -1}).status_code == 422
    assert client.get(f"{BASE}/incidents", params={"status": "nonsense"}).status_code == 422
    assert (
        client.get(
            f"{BASE}/incidents",
            params={"since": "2026-02-01T00:00:00Z", "until": "2026-01-01T00:00:00Z"},
        ).status_code
        == 422
    )


def test_incidents_survive_device_deletion(
    client: TestClient, db: Session, make_device
) -> None:
    device = make_device(ip="192.168.1.82", hostname="doomed-cam")
    seed_outage(db, device)
    db.commit()
    incident_id = _investigate(client)["incidents"]["created"][0]
    db.commit()

    db.delete(db.get(type(device), device.id))
    db.commit()

    detail = client.get(f"{BASE}/incidents/{incident_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["device_id"] is None
    assert body["device_label"] == "doomed-cam", "the label snapshot survives deletion"
    assert db.query(Incident).count() == 1
