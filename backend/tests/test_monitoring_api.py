"""API contract tests for the monitoring endpoints.

The client runs against the same throwaway database the `db` fixture writes to, so
tests can seed inventory the way discovery would and then assert on what the API
reports.
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

API = "/api/v1"


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def test_status_reports_simulated_monitoring(
    monitoring_client: TestClient,
) -> None:
    response = monitoring_client.get(f"{API}/monitoring/status")

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "simulated"
    assert body["enabled"] is True
    assert body["simulated"] is True
    assert body["blocker"] is None
    assert body["scheduler"]["enabled"] is False
    assert body["scheduler"]["running"] is False
    # Reported even when no scheduler instance exists, rather than null.
    assert body["scheduler"]["interval_seconds"] == body["interval_seconds"]


def test_status_explains_a_disabled_configuration(client: TestClient) -> None:
    response = client.get(f"{API}/monitoring/status")

    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is False
    assert body["mode"] == "disabled"
    assert "MONITORING_MODE" in body["blocker"]
    assert body["targets"]["configured"] == 0


# ---------------------------------------------------------------------------
# Manual cycle
# ---------------------------------------------------------------------------


def test_cycle_runs_synchronously_and_says_so(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.90")

    response = monitoring_client.post(f"{API}/monitoring/cycle")

    assert response.status_code == 200, "a synchronous cycle must not answer 202"
    body = response.json()
    assert body["execution"] == "synchronous"
    assert body["simulated"] is True
    assert body["targets_probed"] == 1
    assert body["metrics_written"] == 2
    assert body["probes_succeeded"] == 1


def test_cycle_documents_200_not_202_in_openapi(monitoring_client: TestClient) -> None:
    """The OpenAPI schema must not promise asynchronous behaviour either."""
    schema = monitoring_client.get(f"{API}/openapi.json").json()

    cycle = schema["paths"][f"{API}/monitoring/cycle"]["post"]
    assert "200" in cycle["responses"]
    assert "202" not in cycle["responses"]


def test_cycle_accepts_a_simulated_scenario(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.91")

    response = monitoring_client.post(
        f"{API}/monitoring/cycle",
        json={"simulate": {"192.168.1.91": "unreachable"}},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["probes_failed"] == 1
    assert body["probes_succeeded"] == 0
    assert body["metrics_written"] == 1, "a timed-out probe records loss but no latency"


def test_repeated_unreachable_cycles_emit_one_event(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    """End-to-end duplicate suppression: three cycles, one alert."""
    device = make_device("192.168.1.92")

    for _ in range(3):
        monitoring_client.post(
            f"{API}/monitoring/cycle",
            json={"simulate": {"192.168.1.92": "unreachable"}},
        )

    events = monitoring_client.get(
        f"{API}/monitoring/events",
        params={"device_id": str(device.id), "event_type": "DEVICE_UNREACHABLE"},
    ).json()

    assert events["total"] == 1

    summary = monitoring_client.get(f"{API}/devices/{device.id}/monitoring").json()
    assert summary["open_conditions"] == ["DEVICE_UNREACHABLE"]


def test_recovery_is_visible_through_the_api(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.93")

    for _ in range(3):
        monitoring_client.post(
            f"{API}/monitoring/cycle", json={"simulate": {"192.168.1.93": "unreachable"}}
        )
    monitoring_client.post(
        f"{API}/monitoring/cycle", json={"simulate": {"192.168.1.93": "ok"}}
    )

    events = monitoring_client.get(
        f"{API}/monitoring/events",
        params={"device_id": str(device.id), "event_type": "DEVICE_RECOVERED"},
    ).json()
    assert events["total"] == 1

    summary = monitoring_client.get(f"{API}/devices/{device.id}/monitoring").json()
    assert summary["open_conditions"] == []


def test_cycle_is_refused_when_monitoring_is_disabled(client: TestClient) -> None:
    response = client.post(f"{API}/monitoring/cycle")

    assert response.status_code == 409
    assert "MONITORING_MODE" in response.json()["detail"]


def test_live_mode_refuses_simulation_overrides(make_client) -> None:  # noqa: ANN001
    """A live deployment must not be able to report fabricated results."""
    live = make_client(monitoring_mode="live", network_cidr="192.168.1.0/24")

    response = live.post(
        f"{API}/monitoring/cycle", json={"simulate": {"192.168.1.1": "ok"}}
    )

    assert response.status_code == 409
    assert "simulated" in response.json()["detail"]
    # Refused before any probe was built, so nothing was measured.
    assert live.get(f"{API}/monitoring/status").json()["targets"]["configured"] == 0


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def test_metrics_endpoint_returns_history(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.94")
    monitoring_client.post(f"{API}/monitoring/cycle")
    monitoring_client.post(f"{API}/monitoring/cycle")

    response = monitoring_client.get(f"{API}/devices/{device.id}/metrics")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 4
    assert body["count"] == 4
    assert body["items"][0]["probe_status"] == "success"
    assert {item["metric_type"] for item in body["items"]} == {
        "ping_latency_ms",
        "ping_packet_loss_pct",
    }


def test_metrics_endpoint_filters_by_type(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.95")
    monitoring_client.post(f"{API}/monitoring/cycle")

    body = monitoring_client.get(
        f"{API}/devices/{device.id}/metrics",
        params={"metric_type": "ping_latency_ms"},
    ).json()

    assert body["total"] == 1
    assert body["items"][0]["unit"] == "ms"


def test_metrics_endpoint_paginates(monitoring_client: TestClient, make_device) -> None:  # noqa: ANN001
    device = make_device("192.168.1.96")
    monitoring_client.post(f"{API}/monitoring/cycle")

    body = monitoring_client.get(
        f"{API}/devices/{device.id}/metrics", params={"limit": 1, "offset": 1}
    ).json()

    assert body["total"] == 2
    assert body["count"] == 1
    assert body["limit"] == 1
    assert body["offset"] == 1


def test_metrics_endpoint_rejects_an_inverted_range(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.97")

    response = monitoring_client.get(
        f"{API}/devices/{device.id}/metrics",
        params={"since": "2026-01-02T00:00:00Z", "until": "2026-01-01T00:00:00Z"},
    )

    assert response.status_code == 422
    assert "since" in response.json()["detail"]


def test_metrics_endpoint_rejects_an_unknown_device(monitoring_client: TestClient) -> None:
    response = monitoring_client.get(f"{API}/devices/{uuid.uuid4()}/metrics")

    assert response.status_code == 404


def test_device_monitoring_summary_endpoint(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.98")
    monitoring_client.post(f"{API}/monitoring/cycle")

    response = monitoring_client.get(f"{API}/devices/{device.id}/monitoring")

    assert response.status_code == 200
    body = response.json()
    icmp = body["probes"]["icmp"]
    assert icmp["probes_total"] == 1
    assert icmp["availability_pct"] == 100.0
    assert icmp["latency_ms"]["samples"] == 1
    assert body["thresholds"]["failure_threshold"] >= 1


def test_summary_rejects_an_out_of_range_window(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.99")

    response = monitoring_client.get(
        f"{API}/devices/{device.id}/monitoring", params={"window_seconds": 5}
    )

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_config_lists_the_implicit_target(monitoring_client: TestClient, make_device) -> None:  # noqa: ANN001
    make_device("192.168.1.100")

    body = monitoring_client.get(f"{API}/monitoring/config").json()

    assert body["mode"] == "simulated"
    assert body["interval_seconds"] >= 5
    [target] = body["targets"]
    assert target["implicit"] is True
    assert target["probe_type"] == "icmp"
    assert target["enabled"] is True


def test_config_patch_creates_a_target(monitoring_client: TestClient, make_device) -> None:  # noqa: ANN001
    device = make_device("192.168.1.101")

    response = monitoring_client.patch(
        f"{API}/monitoring/config",
        json={"targets": [{"device_id": str(device.id), "probe_type": "tcp", "port": 443}]},
    )

    assert response.status_code == 200
    target = next(t for t in response.json()["targets"] if t["probe_type"] == "tcp")
    assert target["port"] == 443
    assert target["implicit"] is False


def test_config_patch_rejects_a_tcp_target_without_a_port(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.102")

    response = monitoring_client.patch(
        f"{API}/monitoring/config",
        json={"targets": [{"device_id": str(device.id), "probe_type": "tcp"}]},
    )

    assert response.status_code == 422
    assert "port" in response.json()["detail"]


def test_config_patch_rejects_an_unknown_device(monitoring_client: TestClient) -> None:
    response = monitoring_client.patch(
        f"{API}/monitoring/config",
        json={"targets": [{"device_id": str(uuid.uuid4()), "probe_type": "icmp"}]},
    )

    assert response.status_code == 422
    assert "not found" in response.json()["detail"]


def test_config_patch_rejects_an_empty_change_set(monitoring_client: TestClient) -> None:
    response = monitoring_client.patch(f"{API}/monitoring/config", json={"targets": []})

    assert response.status_code == 422


def test_config_patch_rejects_a_bad_port_by_schema(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.103")

    response = monitoring_client.patch(
        f"{API}/monitoring/config",
        json={"targets": [{"device_id": str(device.id), "probe_type": "tcp", "port": 70000}]},
    )

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


def test_events_endpoint_lists_monitoring_events(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    make_device("192.168.1.104")
    monitoring_client.post(f"{API}/monitoring/cycle")

    body = monitoring_client.get(f"{API}/monitoring/events").json()

    assert body["total"] >= 1
    assert any(item["event_type"] == "MONITORING_CYCLE_COMPLETED" for item in body["items"])


def test_events_endpoint_rejects_a_non_monitoring_event_type(
    monitoring_client: TestClient,
) -> None:
    response = monitoring_client.get(
        f"{API}/monitoring/events", params={"event_type": "DEVICE_DISCOVERED"}
    )

    assert response.status_code == 422
    assert "not a monitoring event type" in response.json()["detail"]


def test_events_endpoint_filters_by_device(
    monitoring_client: TestClient, make_device
) -> None:  # noqa: ANN001
    device = make_device("192.168.1.105")
    for _ in range(3):
        monitoring_client.post(
            f"{API}/monitoring/cycle", json={"simulate": {"192.168.1.105": "unreachable"}}
        )

    body = monitoring_client.get(
        f"{API}/monitoring/events", params={"device_id": str(device.id)}
    ).json()

    assert body["total"] == 1
    assert body["items"][0]["device_id"] == str(device.id)
