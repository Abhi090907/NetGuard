"""Discovery API tests.

The scan endpoint is exercised only in `simulated` mode, which reads a bundled
fixture file and performs no network I/O. `live` mode is tested for its guard
behaviour only — the scanner is never started.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.discovery.scanners import LiveDiscoveryScanner, build_scanner


def test_status_reports_discovery_disabled_by_default(client: TestClient) -> None:
    response = client.get("/api/v1/discovery/status")

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "disabled"
    assert body["enabled"] is False
    assert "DISCOVERY_MODE" in body["blocker"]
    assert body["network_cidr"] is None
    assert body["last_scan_at"] is None


def test_scan_is_refused_when_disabled(client: TestClient) -> None:
    """A refused scan is 409, never an empty 200: 'no devices' != 'we did not look'."""
    response = client.post("/api/v1/discovery/scan")

    assert response.status_code == 409
    assert "disabled" in response.json()["detail"]


def test_scan_is_refused_in_live_mode_without_authorised_cidr(make_client) -> None:  # noqa: ANN001
    api = make_client(discovery_mode="live", network_cidr="")

    response = api.post("/api/v1/discovery/scan")

    assert response.status_code == 409
    assert "NETWORK_CIDR" in response.json()["detail"]


def test_live_scanner_is_constructed_without_running_a_scan() -> None:
    """Configuration wiring only: no subprocess is started by this test."""
    settings = Settings(
        _env_file=None,
        app_env="test",
        discovery_mode="live",
        network_cidr="192.168.1.0/24",
    )

    scanner = build_scanner(settings)

    assert isinstance(scanner, LiveDiscoveryScanner)


def test_simulated_scan_returns_observed_hosts(simulated_client: TestClient) -> None:
    response = simulated_client.post("/api/v1/discovery/scan")

    assert response.status_code == 200
    body = response.json()
    assert body["simulated"] is True
    assert body["mode"] == "simulated"
    assert body["hosts_found"] == 6
    assert len(body["created"]) == 6
    assert body["updated"] == []
    assert any("simulated" in warning for warning in body["warnings"])


def test_simulated_scan_never_claims_real_observations(simulated_client: TestClient) -> None:
    body = simulated_client.post("/api/v1/discovery/scan").json()

    assert body["simulated"] is True, "fixture data must be labelled at the API boundary"
    assert body["source_summary"] == {"manual": 6}


def test_simulated_scan_persists_the_inventory(simulated_client: TestClient) -> None:
    simulated_client.post("/api/v1/discovery/scan")

    devices = simulated_client.get("/api/v1/devices").json()

    assert devices["total"] == 6
    hostnames = {device["hostname"] for device in devices["items"]}
    assert "router.lan" in hostnames
    assert "echo-bedroom" in hostnames


def test_second_scan_updates_rather_than_duplicating(simulated_client: TestClient) -> None:
    simulated_client.post("/api/v1/discovery/scan")
    second = simulated_client.post("/api/v1/discovery/scan").json()

    assert second["created"] == []
    assert len(second["updated"]) == 6
    assert simulated_client.get("/api/v1/devices").json()["total"] == 6


def test_scan_reports_gateway_and_ports(simulated_client: TestClient) -> None:
    body = simulated_client.post("/api/v1/discovery/scan").json()
    router = next(host for host in body["hosts"] if host["ip_address"] == "192.168.1.1")

    assert router["is_gateway"] is True
    assert router["open_ports"] == [80, 443]
    assert router["hostname"] == "router.lan"


def test_status_reports_last_scan_after_a_scan(simulated_client: TestClient) -> None:
    simulated_client.post("/api/v1/discovery/scan")

    body = simulated_client.get("/api/v1/discovery/status").json()

    assert body["enabled"] is True
    assert body["blocker"] is None
    assert body["simulated"] is True
    assert body["last_scan_at"] is not None
    assert body["last_scan_details"]["hosts_found"] == 6
    assert body["last_scan_details"]["created"] == 6
    assert body["last_scan_details"]["simulated"] is True


def test_missing_fixture_surfaces_as_a_scanner_failure(make_client) -> None:  # noqa: ANN001
    api = make_client(
        discovery_mode="simulated",
        discovery_fixture="C:/definitely/not/a/real/path/simulated_scan.json",
    )

    response = api.post("/api/v1/discovery/scan")

    assert response.status_code == 502
    assert "not found" in response.json()["detail"]


def test_scan_succeeds_when_info_logging_is_enabled(make_client) -> None:  # noqa: ANN001
    """Regression: `extra` keys must not collide with reserved LogRecord fields.

    Passing `extra={"created": ...}` makes `Logger.makeRecord` raise KeyError, but
    only once the record is actually constructed. Test settings log at WARNING,
    so an INFO-level log call was silently skipped and the bug survived a full
    green suite while breaking every real request.
    """
    api = make_client(discovery_mode="simulated", discovery_fixture="", log_level="INFO")

    response = api.post("/api/v1/discovery/scan")

    assert response.status_code == 200
    assert response.json()["hosts_found"] == 6


def test_failed_scan_is_recorded_before_the_error_is_returned(make_client, db) -> None:  # noqa: ANN001
    """A failed scan is itself audit-worthy, so the event must survive the error."""
    from sqlalchemy import select

    from app.models import Event, EventType

    api = make_client(
        discovery_mode="simulated",
        discovery_fixture="C:/definitely/not/a/real/path/simulated_scan.json",
    )
    api.post("/api/v1/discovery/scan")

    failed = db.scalars(select(Event).where(Event.event_type == EventType.SCAN_FAILED)).all()
    assert len(failed) == 1
    assert failed[0].device_id is None
