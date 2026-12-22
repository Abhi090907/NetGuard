"""Smoke test for a *running* NetGuard API.

Deliberately loopback-only and proxy-free: it never talks to anything but the
local development server. Run it after starting uvicorn:

    .venv\\Scripts\\python.exe scripts\\smoke_test.py

Exit code 0 means every assertion held. This proves a live process serves the
documented contract, as opposed to an in-process TestClient.

The scan exercised here runs in `simulated` mode, which reads a bundled JSON
fixture and performs no network I/O.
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


def _request(path: str, method: str = "GET") -> tuple[int, dict[str, str], str]:
    request = urllib.request.Request(
        f"{BASE_URL}{path}",
        method=method,
        headers={"Accept": "*/*"},
        data=b"" if method == "POST" else None,
    )
    try:
        with _opener().open(request, timeout=TIMEOUT_SECONDS) as response:
            headers = {name.lower(): value for name, value in response.headers.items()}
            return response.status, headers, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:  # non-2xx still returns a body
        headers = {name.lower(): value for name, value in (exc.headers or {}).items()}
        return exc.code, headers, exc.read().decode("utf-8")


def get(path: str) -> tuple[int, dict[str, str], str]:
    return _request(path, "GET")


def post(path: str) -> tuple[int, dict[str, str], str]:
    return _request(path, "POST")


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

    print(f"\n{c.passed} passed, {len(c.failures)} failed")
    for failure in c.failures:
        print(f"  - {failure}")
    return 0 if not c.failures else 1


if __name__ == "__main__":
    sys.exit(main())
