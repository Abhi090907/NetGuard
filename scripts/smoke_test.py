"""Smoke test for a *running* NetGuard API.

Deliberately loopback-only and proxy-free: it never talks to anything but the
local development server. Run it after starting uvicorn:

    .venv\\Scripts\\python.exe scripts\\smoke_test.py

Exit code 0 means every assertion held. This is what proves a live process
serves the documented contract, as opposed to an in-process TestClient.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE_URL = "http://127.0.0.1:8000"
TIMEOUT_SECONDS = 5


def _opener() -> urllib.request.OpenerDirector:
    """An opener with no proxies, so corporate proxy settings are irrelevant."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(path: str) -> tuple[int, dict[str, str], str]:
    """Return (status, headers, body) with header names lower-cased.

    HTTP header names are case-insensitive and uvicorn emits them lower-cased,
    so callers must not rely on the casing the server happened to use.
    """
    request = urllib.request.Request(f"{BASE_URL}{path}", headers={"Accept": "*/*"})
    try:
        with _opener().open(request, timeout=TIMEOUT_SECONDS) as response:
            headers = {name.lower(): value for name, value in response.headers.items()}
            return response.status, headers, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:  # non-2xx still returns a body
        headers = {name.lower(): value for name, value in (exc.headers or {}).items()}
        return exc.code, headers, exc.read().decode("utf-8")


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
    status, headers, body = get("/api/v1/health")
    c.check("GET /api/v1/health returns 200", status == 200, f"(got {status})")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        payload = {}
    c.check(
        "liveness body is exactly {status: healthy, service: netguard}",
        payload == {"status": "healthy", "service": "netguard"},
        f"(got {body!r})",
    )
    c.check("X-Request-ID header present", bool(headers.get("x-request-id")), f"(headers: {headers})")

    # --- readiness: proves the database is actually reachable --------------
    status, _, body = get("/api/v1/health/ready")
    try:
        ready = json.loads(body)
    except json.JSONDecodeError:
        ready = {}
    c.check("GET /api/v1/health/ready returns 200", status == 200, f"(got {status})")
    c.check("readiness status is 'ready'", ready.get("status") == "ready", f"(got {ready.get('status')!r})")
    c.check(
        "database reports 'up'",
        ready.get("database", {}).get("status") == "up",
        f"(got {ready.get('database')!r})",
    )

    # --- interactive documentation -----------------------------------------
    status, _, body = get("/docs")
    c.check("GET /docs returns 200", status == 200, f"(got {status})")
    c.check("docs page is Swagger UI", "swagger" in body.lower())

    status, _, body = get("/api/v1/openapi.json")
    c.check("OpenAPI schema is served", status == 200, f"(got {status})")
    try:
        schema = json.loads(body)
    except json.JSONDecodeError:
        schema = {}
    paths = schema.get("paths", {})
    c.check("/api/v1/health is documented", "/api/v1/health" in paths)
    c.check("API title is 'NetGuard API'", schema.get("info", {}).get("title") == "NetGuard API")

    # --- negative path -----------------------------------------------------
    status, _, _ = get("/api/v1/nope")
    c.check("unknown route returns 404", status == 404, f"(got {status})")

    print(f"\n{c.passed} passed, {len(c.failures)} failed")
    for failure in c.failures:
        print(f"  - {failure}")
    return 0 if not c.failures else 1


if __name__ == "__main__":
    sys.exit(main())
