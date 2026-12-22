"""Smoke test for a *running* NetGuard API.

Deliberately loopback-only and proxy-free: it never talks to anything but the
local development server. Run it after starting uvicorn:

    .venv\\Scripts\\python.exe scripts\\smoke_test.py

Exit code 0 means every assertion held. This proves a live process serves the
documented contract, as opposed to an in-process TestClient.

Both exercised modes are non-networking: `DISCOVERY_MODE=simulated` reads a
bundled JSON fixture, and `MONITORING_MODE=simulated` returns scripted probe
results. Neither performs network I/O. Start the server with both set:

    set DISCOVERY_MODE=simulated
    set MONITORING_MODE=simulated
    .venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE_URL = "http://127.0.0.1:8000"
TIMEOUT_SECONDS = 10
UNKNOWN_DEVICE = "00000000-0000-0000-0000-000000000000"


def _opener() -> urllib.request.OpenerDirector:
    """An opener with no proxies, so corporate proxy settings are irrelevant."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _request(
    path: str,
    method: str = "GET",
    payload: dict | None = None,
) -> tuple[int, dict[str, str], str]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "*/*"}
    if body is not None:
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        f"{BASE_URL}{path}",
        method=method,
        headers=headers,
        data=body if body is not None else (b"" if method == "POST" else None),
    )
    try:
        with _opener().open(request, timeout=TIMEOUT_SECONDS) as response:
            response_headers = {
                name.lower(): value for name, value in response.headers.items()
            }
            return response.status, response_headers, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:  # non-2xx still returns a body
        response_headers = {
            name.lower(): value for name, value in (exc.headers or {}).items()
        }
        return exc.code, response_headers, exc.read().decode("utf-8")


def get(path: str) -> tuple[int, dict[str, str], str]:
    return _request(path, "GET")


def post(path: str, payload: dict | None = None) -> tuple[int, dict[str, str], str]:
    return _request(path, "POST", payload)


def patch(path: str, payload: dict) -> tuple[int, dict[str, str], str]:
    return _request(path, "PATCH", payload)


def _json(body: str) -> dict:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class Checker:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.passed = 0

    def check(self, label: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed += 1
            print(f"  PASS  {label}")
        else:
            self.failures.append(f"{label} {detail}".strip())
            print(f"  FAIL  {label} {detail}".strip())


def main() -> int:
    c = Checker()
    print(f"NetGuard smoke test against {BASE_URL}\n")

    # --- liveness: the documented Phase 1 contract -------------------------
    print("liveness")
    status, headers, body = get("/api/v1/health")
    c.check("GET /api/v1/health returns 200", status == 200, f"(got {status})")
    c.check(
        "liveness body is exactly {status: healthy, service: netguard}",
        _json(body) == {"status": "healthy", "service": "netguard"},
        f"(got {body!r})",
    )
    c.check("X-Request-ID header present", bool(headers.get("x-request-id")), f"({headers})")

    # --- readiness ---------------------------------------------------------
    print("readiness")
    status, _, body = get("/api/v1/health/ready")
    ready = _json(body)
    c.check("GET /api/v1/health/ready returns 200", status == 200, f"(got {status})")
    c.check("readiness status is 'ready'", ready.get("status") == "ready")
    c.check("database reports 'up'", ready.get("database", {}).get("status") == "up")

    # --- documentation -----------------------------------------------------
    print("documentation")
    status, _, body = get("/docs")
    c.check("GET /docs returns 200", status == 200, f"(got {status})")
    c.check("docs page is Swagger UI", "swagger" in body.lower())

    status, _, body = get("/api/v1/openapi.json")
    schema = _json(body)
    paths = schema.get("paths", {})
    c.check("OpenAPI schema is served", status == 200, f"(got {status})")
    for path in ("/api/v1/health", "/api/v1/devices", "/api/v1/discovery/scan"):
        c.check(f"{path} is documented", path in paths)

    # --- discovery posture -------------------------------------------------
    print("discovery posture")
    status, _, body = get("/api/v1/discovery/status")
    discovery = _json(body)
    c.check("GET /api/v1/discovery/status returns 200", status == 200, f"(got {status})")
    c.check("discovery mode is simulated", discovery.get("mode") == "simulated")
    c.check("discovery is enabled", discovery.get("enabled") is True)
    c.check("no blocker reported", discovery.get("blocker") is None)

    # --- simulated scan ----------------------------------------------------
    print("simulated scan (no network I/O)")
    status, _, body = post("/api/v1/discovery/scan")
    scan = _json(body)
    c.check("POST /api/v1/discovery/scan returns 200", status == 200, f"(got {status})")
    c.check("scan is labelled simulated", scan.get("simulated") is True)
    c.check("scan found 6 fixture hosts", scan.get("hosts_found") == 6, f"(got {scan.get('hosts_found')})")
    c.check(
        "every host accounted for as created or updated",
        len(scan.get("created", [])) + len(scan.get("updated", [])) == 6,
    )
    c.check(
        "scan warns that data is synthetic",
        any("simulated" in warning for warning in scan.get("warnings", [])),
    )

    # --- inventory ---------------------------------------------------------
    print("inventory")
    status, _, body = get("/api/v1/devices")
    inventory = _json(body)
    c.check("GET /api/v1/devices returns 200", status == 200, f"(got {status})")
    c.check("inventory holds at least 6 devices", inventory.get("total", 0) >= 6)
    c.check("page count matches items", inventory.get("count") == len(inventory.get("items", [])))

    items = inventory.get("items", [])
    if items:
        first = items[0]
        c.check("device has a server-side display_name", bool(first.get("display_name")))

        status, _, body = get(f"/api/v1/devices/{first['id']}")
        c.check("GET /api/v1/devices/{id} returns 200", status == 200, f"(got {status})")
        c.check("device detail matches the list entry", _json(body).get("id") == first["id"])

    status, _, _ = get(f"/api/v1/devices/{UNKNOWN_DEVICE}")
    c.check("unknown device returns 404", status == 404, f"(got {status})")

    # --- negative paths ----------------------------------------------------
    print("negative paths")
    status, _, _ = get("/api/v1/nope")
    c.check("unknown route returns 404", status == 404, f"(got {status})")
    status, _, _ = get("/api/v1/devices/not-a-uuid")
    c.check("malformed device id returns 422", status == 422, f"(got {status})")

    # --- Phase 3: monitoring posture --------------------------------------
    print("monitoring posture")
    status, _, body = get("/api/v1/monitoring/status")
    monitoring = _json(body)
    c.check("GET /api/v1/monitoring/status returns 200", status == 200, f"(got {status})")
    c.check("monitoring mode is simulated", monitoring.get("mode") == "simulated")
    c.check("monitoring is enabled", monitoring.get("enabled") is True)
    c.check("scheduler is not running", monitoring.get("scheduler", {}).get("running") is False)

    status, _, body = get("/api/v1/monitoring/config")
    config = _json(body)
    c.check("GET /api/v1/monitoring/config returns 200", status == 200, f"(got {status})")
    c.check("config lists a target per addressable device", len(config.get("targets", [])) >= 1)
    c.check(
        "implicit targets are marked as such",
        any(target.get("implicit") for target in config.get("targets", [])),
    )

    # --- a synchronous cycle ----------------------------------------------
    print("monitoring cycle (synchronous, simulated)")
    status, _, body = post("/api/v1/monitoring/cycle")
    cycle = _json(body)
    c.check("POST /api/v1/monitoring/cycle returns 200", status == 200, f"(got {status})")
    c.check("cycle reports synchronous execution", cycle.get("execution") == "synchronous")
    c.check("cycle probed at least one target", cycle.get("targets_probed", 0) >= 1)
    c.check("cycle wrote measurements", cycle.get("metrics_written", 0) >= 1)
    c.check("cycle is labelled simulated", cycle.get("simulated") is True)

    schema_paths = _json(get("/api/v1/openapi.json")[2]).get("paths", {})
    for path in (
        "/api/v1/monitoring/status",
        "/api/v1/monitoring/cycle",
        "/api/v1/monitoring/events",
        "/api/v1/monitoring/config",
    ):
        c.check(f"{path} is documented", path in schema_paths)
    cycle_responses = schema_paths.get("/api/v1/monitoring/cycle", {}).get("post", {}).get(
        "responses", {}
    )
    c.check("cycle documents 200, not 202", "200" in cycle_responses and "202" not in cycle_responses)

    # --- metrics persistence ----------------------------------------------
    print("metrics persistence")
    if items:
        device_id, device_ip = items[0]["id"], items[0].get("ip_address")

        status, _, body = get(f"/api/v1/devices/{device_id}/metrics")
        metrics = _json(body)
        c.check("GET device metrics returns 200", status == 200, f"(got {status})")
        c.check("metrics were persisted", metrics.get("total", 0) >= 1)
        c.check(
            "every metric carries a probe status",
            all(item.get("probe_status") for item in metrics.get("items", [])),
        )
        c.check(
            "metrics carry a source",
            all(item.get("source") for item in metrics.get("items", [])),
        )

        status, _, body = get(f"/api/v1/devices/{device_id}/monitoring")
        summary = _json(body)
        c.check("GET device monitoring summary returns 200", status == 200, f"(got {status})")
        c.check("summary includes ICMP statistics", "icmp" in summary.get("probes", {}))
        c.check(
            "availability is a percentage",
            0 <= (summary.get("probes", {}).get("icmp", {}).get("availability_pct") or -1) <= 100,
        )

        # --- failure, duplicate suppression and recovery -------------------
        if device_ip:
            print("failure and recovery")
            for _ in range(3):
                post("/api/v1/monitoring/cycle", {"simulate": {device_ip: "unreachable"}})

            status, _, body = get(
                f"/api/v1/monitoring/events?device_id={device_id}&event_type=DEVICE_UNREACHABLE"
            )
            unreachable = _json(body)
            c.check(
                "repeated outages produce exactly one DEVICE_UNREACHABLE",
                unreachable.get("total") == 1,
                f"(got {unreachable.get('total')})",
            )

            post("/api/v1/monitoring/cycle", {"simulate": {device_ip: "ok"}})
            status, _, body = get(
                f"/api/v1/monitoring/events?device_id={device_id}&event_type=DEVICE_RECOVERED"
            )
            c.check("recovery emits DEVICE_RECOVERED", _json(body).get("total") == 1)

            status, _, body = get(f"/api/v1/devices/{device_id}/monitoring")
            c.check(
                "no condition remains open after recovery",
                _json(body).get("open_conditions") == [],
            )

    # --- configuration updates --------------------------------------------
    print("configuration updates")
    if items:
        status, _, body = patch(
            "/api/v1/monitoring/config",
            {"targets": [{"device_id": items[0]["id"], "probe_type": "tcp", "port": 443}]},
        )
        c.check("PATCH /api/v1/monitoring/config returns 200", status == 200, f"(got {status})")
        c.check(
            "TCP target is stored",
            any(
                target.get("probe_type") == "tcp"
                for target in _json(body).get("targets", [])
            ),
        )

        status, _, _ = patch(
            "/api/v1/monitoring/config",
            {"targets": [{"device_id": items[0]["id"], "probe_type": "tcp"}]},
        )
        c.check("TCP target without a port is rejected", status == 422, f"(got {status})")

        status, _, _ = patch(
            "/api/v1/monitoring/config",
            {"targets": [{"device_id": UNKNOWN_DEVICE, "probe_type": "icmp"}]},
        )
        c.check("unknown device is rejected", status == 422, f"(got {status})")

    status, _, _ = get("/api/v1/monitoring/events?event_type=DEVICE_DISCOVERED")
    c.check("non-monitoring event filter is rejected", status == 422, f"(got {status})")

    print(f"\n{c.passed} passed, {len(c.failures)} failed")
    for failure in c.failures:
        print(f"  - {failure}")
    return 0 if not c.failures else 1


if __name__ == "__main__":
    sys.exit(main())
