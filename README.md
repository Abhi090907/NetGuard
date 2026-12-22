# NetGuard

**Network reliability, diagnostics and automation platform.**

NetGuard is a small network operations centre for a network you own. It aims to answer
three questions that ordinary uptime checkers cannot:

1. **What happened?**
2. **Why did it probably happen, and what evidence supports that conclusion?**
3. **What should we do about it — and did that action actually work?**

The first distinction that matters: NetGuard separates *"a device did not answer ICMP"*
from *"a device is off"*. Those are different claims, and most monitoring tools conflate
them.

> **Project status: Phase 2 of 7 complete.**
> The backend API, data model, migrations, discovery pipeline, device inventory and test
> suite are implemented and verified. Continuous monitoring, diagnostics, the dashboard and
> containers are **not** implemented yet.
>
> **Nothing in this repository scans a real network by default.** Discovery ships
> `disabled`; the `simulated` mode used for development reads a JSON fixture and performs
> zero network I/O. `live` mode refuses to run without an explicitly authorised private
> `NETWORK_CIDR`.

---

## Why this matters

A conventional tool says:

```
Alexa      offline
```

NetGuard's intended output is:

```
Alexa became unreachable at 12:04.
The router is still responding (4 ICMP replies, 1.2 ms mean).
Four other Wi-Fi devices remain reachable.
No evidence of a whole-network outage.
Conclusion: isolated to Alexa or its Wi-Fi association. Confidence: medium.
Evidence: 3/3 ICMP probes lost, ARP entry still present, no matching router event.
Next step: check Alexa's Wi-Fi association before assuming hardware failure.
```

Observations and hypotheses are kept separate, in the data model and in the API.

---

## Repository layout

```
netguard/
├── backend/                 FastAPI service
│   ├── app/
│   │   ├── api/routes/      HTTP surface: health, devices, discovery
│   │   ├── core/            configuration, structured logging, time helpers
│   │   ├── database/        engine, session, FastAPI session dependency
│   │   ├── discovery/       scanners, parsers, domain types (no I/O in parsers)
│   │   ├── models/          SQLAlchemy models: Device, Event, Metric
│   │   ├── schemas/         Pydantic request/response contracts
│   │   └── services/        inventory reconciliation, scan orchestration
│   ├── fixtures/            synthetic scan used by DISCOVERY_MODE=simulated
│   ├── migrations/          Alembic revisions
│   ├── tests/               pytest suite (hermetic, SQLite-backed)
│   └── pyproject.toml
├── scripts/smoke_test.py    Contract check against a running API
├── collector/               Native LAN collector (Phase 3)
├── frontend/                React dashboard (Phase 5)
├── infrastructure/docker/   Compose stack (Phase 6)
└── docs/
```

## Technology stack

| Layer | Choice | Status |
| --- | --- | --- |
| API | FastAPI, Pydantic v2 | implemented |
| Database | PostgreSQL (target), SQLite (local fallback) | implemented |
| ORM / migrations | SQLAlchemy 2.x (sync, psycopg3), Alembic | implemented |
| Tests | pytest, httpx | implemented |
| Discovery | Nmap (`-sn`) + ARP cache, behind a scanner interface | implemented (simulated mode; `live` gated) |
| Dashboard | React + TypeScript + Vite + Tailwind | **not implemented** |
| Packaging | Docker, Docker Compose | **not implemented** |

Deliberately absent for now: LLM-based diagnosis, Kubernetes, Prometheus, Celery.
Deterministic, evidence-based rules come first.

---

## Getting started

### Prerequisites

- Python 3.12+ (developed and tested on 3.14)
- PostgreSQL 16+ *or* nothing at all, if you use the SQLite fallback
- Nmap — only for `DISCOVERY_MODE=live`; `simulated` and `disabled` do not need it

### Install

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

**Behind a corporate proxy**, pip does not read the Windows proxy settings. Export them
explicitly, otherwise installs fail with `WinError 10013`:

```powershell
$env:HTTP_PROXY  = "http://proxy.example.com:8080"
$env:HTTPS_PROXY = "http://proxy.example.com:8080"
```

### Configure

```powershell
copy .env.example .env
```

Edit `.env`. Three settings matter most:

- `DATABASE_URL` — PostgreSQL for real use, or `sqlite:///./netguard_dev.db` locally.
- `DISCOVERY_MODE` — `disabled` (default), `simulated` (fixture data, no network), or
  `live` (needs an authorised CIDR).
- `NETWORK_CIDR` — **leave empty** until you are on a network you own. `live` mode refuses
  to scan while this is empty, and public ranges are rejected.

### Create the schema

```powershell
cd backend
.venv\Scripts\python.exe -m alembic upgrade head
```

### Run

```powershell
cd backend
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- Interactive docs: <http://127.0.0.1:8000/docs>
- Liveness: <http://127.0.0.1:8000/api/v1/health>
- Readiness: <http://127.0.0.1:8000/api/v1/health/ready>
- Discovery posture: <http://127.0.0.1:8000/api/v1/discovery/status>

### See the inventory work without scanning anything

With `DISCOVERY_MODE=simulated`, the bundled fixture exercises the whole pipeline — scan,
parse, reconcile, disappear, emit events — using invented hosts:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/v1/discovery/scan
curl.exe http://127.0.0.1:8000/api/v1/devices
```

### Verify

```powershell
cd backend
.venv\Scripts\python.exe -m pytest            # 114 tests
.venv\Scripts\python.exe -m ruff check .      # lint
.venv\Scripts\python.exe ..\scripts\smoke_test.py   # against the running server
```

---

## API

| Method | Endpoint | Purpose | Status |
| --- | --- | --- | --- |
| GET | `/api/v1/health` | Liveness. Never touches the database. | implemented |
| GET | `/api/v1/health/ready` | Readiness. Returns 503 when the database is unreachable. | implemented |
| GET | `/api/v1/devices` | Device inventory, filterable and paginated | implemented |
| GET | `/api/v1/devices/{id}` | Device detail | implemented |
| GET | `/api/v1/discovery/status` | Discovery mode, authorisation and last scan | implemented |
| POST | `/api/v1/discovery/scan` | Run a scan; 409 if not authorised | implemented |
| GET | `/api/v1/events` | Event timeline | Phase 3 |
| GET | `/api/v1/metrics/{id}` | Device metrics | Phase 3 |
| GET | `/api/v1/incidents` | Active incidents | Phase 4 |
| GET | `/api/v1/diagnostics/{id}` | Diagnostic report | Phase 4 |

`GET /api/v1/health` returns exactly:

```json
{ "status": "healthy", "service": "netguard" }
```

Full contracts, including error shapes and the reasoning behind the status codes, are in
[`docs/api.md`](docs/api.md). How discovery works — modes, identity rules and what
"disappeared" actually claims — is in [`docs/network-discovery.md`](docs/network-discovery.md).

---

## Security and safety posture

- **Discovery is off by default.** `DISCOVERY_MODE=disabled` and `NETWORK_CIDR` is empty;
  the application logs the reason instead of scanning. `live` mode refuses to run without
  an authorised CIDR, rejects public ranges, and caps the target range at
  `DISCOVERY_MAX_HOSTS`.
- **Simulated data is always labelled.** Fixture scans carry `simulated: true` in the API
  response and in every event's `details`, so demo data cannot masquerade as observation.
- **Scanners are invoked without a shell.** Nmap and `arp` run through argv lists with
  `shell=False`; no network-supplied string reaches a command line.
- **Nothing is exposed to the LAN.** The server binds `127.0.0.1`.
- **Secrets stay out of Git.** `.env` is ignored; `alembic.ini` contains no credentials
  and the URL is resolved at runtime.
- **Credentials are never logged.** `database_url_safe` masks the password portion.
- **The first version is read-only.** No router reboots, no config changes, no shell
  execution.
- **Failures are logged, not swallowed.** Unhandled exceptions return a structured body
  with a request id.

See [`docs/security.md`](docs/security.md).

---

## Development notes

- Tests are hermetic: each test gets a temporary SQLite database. No test touches the
  network, Docker, or a shared database.
- The schema is portable by design — non-native enums and `length()`-based checks work on
  both PostgreSQL and SQLite, so one migration serves production and tests.
- Each log line is JSON with a `request_id`, so a single request can be traced.
- **`extra=` keys must not collide with `LogRecord` attributes.** `created`, `message`,
  `args` and friends are reserved; passing one makes `Logger.makeRecord` raise `KeyError`
  at call time. Because tests log at `WARNING`, an `INFO`-level collision survives a green
  suite and breaks every real request — one test therefore runs the scan path at `INFO`.

## Roadmap

| Phase | Scope | State |
| --- | --- | --- |
| 1 | Backend foundation: config, logging, models, migrations, health, tests | **done** |
| 2 | Discovery abstractions, parsers, device inventory, disappearance detection | **done** |
| 3 | Continuous monitoring, latency, packet loss, events, native collector | next |
| 4 | Deterministic diagnostic engine and incidents | pending |
| 5 | React dashboard | pending |
| 6 | Docker Compose deployment | pending |
| 7 | Auth, audit trail, backups | pending |

## Licence

MIT — see [`LICENSE`](LICENSE).
