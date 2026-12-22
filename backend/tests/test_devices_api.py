"""Device inventory API tests."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_inventory_is_empty_before_any_scan(client: TestClient) -> None:
    response = client.get("/api/v1/devices")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 0
    assert body["count"] == 0
    assert body["items"] == []


def test_inventory_lists_scanned_devices(simulated_client: TestClient) -> None:
    simulated_client.post("/api/v1/discovery/scan")

    body = simulated_client.get("/api/v1/devices").json()

    assert body["total"] == 6
    assert body["count"] == 6
    assert body["limit"] == 100
    assert body["offset"] == 0


def test_device_payload_uses_server_side_display_name(simulated_client: TestClient) -> None:
    """Clients must not each re-implement the hostname → MAC → IP fallback."""
    simulated_client.post("/api/v1/discovery/scan")
    items = simulated_client.get("/api/v1/devices").json()["items"]

    router = next(item for item in items if item["ip_address"] == "192.168.1.1")
    assert router["display_name"] == "router.lan"

    unnamed = next(item for item in items if item["ip_address"] == "192.168.1.57")
    assert unnamed["hostname"] is None
    assert unnamed["mac_address"] is None
    assert unnamed["display_name"] == "192.168.1.57", "fallback chain must reach the IP"


def test_device_detail_by_id(simulated_client: TestClient) -> None:
    created = simulated_client.post("/api/v1/discovery/scan").json()["created"]
    device_id = created[0]

    response = simulated_client.get(f"/api/v1/devices/{device_id}")

    assert response.status_code == 200
    assert response.json()["id"] == device_id


def test_unknown_device_returns_404(simulated_client: TestClient) -> None:
    response = simulated_client.get("/api/v1/devices/00000000-0000-0000-0000-000000000000")

    assert response.status_code == 404
    assert "not found" in response.json()["detail"]


def test_malformed_device_id_is_rejected(client: TestClient) -> None:
    """Path validation happens before the query, so junk cannot reach the database."""
    assert client.get("/api/v1/devices/not-a-uuid").status_code == 422


def test_filter_by_status(simulated_client: TestClient) -> None:
    simulated_client.post("/api/v1/discovery/scan")

    online = simulated_client.get("/api/v1/devices", params={"status": "online"}).json()
    offline = simulated_client.get("/api/v1/devices", params={"status": "offline"}).json()

    assert online["total"] == 6
    assert offline["total"] == 0


def test_invalid_status_filter_is_rejected(client: TestClient) -> None:
    response = client.get("/api/v1/devices", params={"status": "on-fire"})
    assert response.status_code == 422


def test_pagination(simulated_client: TestClient) -> None:
    simulated_client.post("/api/v1/discovery/scan")

    page = simulated_client.get("/api/v1/devices", params={"limit": 2, "offset": 2}).json()

    assert page["total"] == 6, "total counts all matches, not just this page"
    assert page["count"] == 2
    assert page["offset"] == 2


def test_pagination_bounds_are_enforced(client: TestClient) -> None:
    assert client.get("/api/v1/devices", params={"limit": 0}).status_code == 422
    assert client.get("/api/v1/devices", params={"limit": 10_000}).status_code == 422
    assert client.get("/api/v1/devices", params={"offset": -1}).status_code == 422


def test_inferred_kind_appears_in_inventory(simulated_client: TestClient) -> None:
    simulated_client.post("/api/v1/discovery/scan")
    items = simulated_client.get("/api/v1/devices").json()["items"]

    kinds = {item["hostname"]: item["device_kind"] for item in items if item["hostname"]}
    assert kinds["router.lan"] == "router"
    assert kinds["echo-bedroom"] == "smart_speaker"
    assert kinds["homeassistant"] == "iot"
