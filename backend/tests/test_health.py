"""Health and readiness contract tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


def test_liveness_returns_exact_documented_contract(client: TestClient) -> None:
    """Phase 1 specifies this response shape verbatim; it is a public contract."""
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "service": "netguard"}


def test_liveness_does_not_touch_the_database(client: TestClient, monkeypatch) -> None:
    """Liveness must stay green even when the database is unreachable."""

    def _explode() -> tuple[bool, str | None]:
        raise AssertionError("liveness probe must not query the database")

    monkeypatch.setattr("app.api.routes.health.check_database", _explode)
    assert client.get("/api/v1/health").status_code == 200


def test_readiness_reports_database_up(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["database"]["status"] == "up"
    assert body["environment"] == "test"


def test_readiness_returns_503_when_database_is_down(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drained instance must be visible to a load balancer, not silently 'ready'."""
    monkeypatch.setattr(
        "app.api.routes.health.check_database",
        lambda: (False, "OperationalError: connection refused"),
    )

    response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"]["status"] == "down"
    assert "connection refused" in body["database"]["detail"]


def test_request_id_header_is_always_present(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.headers["X-Request-ID"]
    assert float(response.headers["X-Process-Time-ms"]) >= 0.0


def test_supplied_request_id_is_preserved(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers={"X-Request-ID": "trace-abc-123"})
    assert response.headers["X-Request-ID"] == "trace-abc-123"


def test_openapi_schema_is_served(client: TestClient) -> None:
    """The interactive docs are the backend's independent test harness."""
    response = client.get("/api/v1/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == "NetGuard API"
    assert "/api/v1/health" in schema["paths"]


def test_unknown_route_returns_404(client: TestClient) -> None:
    assert client.get("/api/v1/does-not-exist").status_code == 404


def test_root_redirects_to_docs(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/docs"
