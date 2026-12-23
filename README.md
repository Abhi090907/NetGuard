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

> **Project status: Phase 5 of 7 complete.**
> The backend API, data model, migrations, discovery pipeline, device inventory, continuous
> monitoring, incident management, the deterministic diagnostic engine **and the React
> dashboard** are implemented and verified. Containers and authentication are **not**
> implemented yet.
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
| Dashboard | React 19 + TypeScript + Vite + Tailwind v4 + Recharts + Framer Motion | implemented (Phase 5) |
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
- `MONITORING_MODE` — `disabled` (default), `simulated` (scripted probe results, no
  network), or `live` (real ICMP/TCP/HTTP probes, needs an authorised CIDR).
- `NETWORK_CIDR` — **leave empty** until you are on a network you own. `live` discovery
  refuses to scan while this is empty, `live` monitoring refuses to probe, and public
  ranges are rejected.

Thresholds are configuration, not constants: `MONITOR_LATENCY_WARNING_MS`,
`MONITOR_PACKET_LOSS_WARNING_PCT`, `MONITOR_FAILURE_THRESHOLD` and
`MONITOR_RECOVERY_THRESHOLD`. See [`docs/monitoring.md`](docs/monitoring.md).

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
- Monitoring posture: <http://127.0.0.1:8000/api/v1/monitoring/status>

### Run the dashboard (Phase 5)

```powershell
cd frontend
npm install
npm run dev
```

Open <http://127.0.0.1:5173>. The dev server proxies `/api/*` to
`http://127.0.0.1:8000` by default — point it elsewhere with a local
`frontend/.env` (`VITE_PROXY_TARGET`). See [`frontend/README.md`](frontend/README.md)
for the full page map, scripts and design notes.

### See the inventory work without scanning anything

With `DISCOVERY_MODE=simulated`, the bundled fixture exercises the whole pipeline — scan,
parse, reconcile, disappear, emit events — using invented hosts:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/v1/discovery/scan
curl.exe http://127.0.0.1:8000/api/v1/devices
```

### See monitoring work without probing anything

With `MONITORING_MODE=simulated`, probes return scripted results instead of touching the
network. One cycle measures every device, stores metrics and evaluates thresholds; the
`simulate` field lets you stage a failure and a recovery on demand:

```powershell
# one synchronous cycle: probes, metrics, events
curl.exe -X POST http://127.0.0.1:8000/api/v1/monitoring/cycle

# stage an outage for one address, three times, to cross the failure threshold
curl.exe -X POST http://127.0.0.1:8000/api/v1/monitoring/cycle `
  -H "Content-Type: application/json" -d '{\"simulate\":{\"192.168.1.50\":\"unreachable\"}}'

curl.exe "http://127.0.0.1:8000/api/v1/monitoring/events?event_type=DEVICE_UNREACHABLE"

# and bring it back
curl.exe -X POST http://127.0.0.1:8000/api/v1/monitoring/cycle `
  -H "Content-Type: application/json" -d '{\"simulate\":{\"192.168.1.50\":\"ok\"}}'
```

**Simulated numbers are not measurements.** They are deterministic functions of the target
address, labelled `simulated: true` in every metric and event.

### Verify

```powershell
cd backend
.venv\Scripts\python.exe -m pytest            # 304 tests
.venv\Scripts\python.exe -m ruff check .      # lint
.venv\Scripts\python.exe ..\scripts\smoke_test.py   # against the running server
```

---

### Incidents and diagnostics in one minute

```bash
# 1. Fail a device on purpose. Simulated mode only: no real packets leave the host.
curl -X POST http://127.0.0.1:8000/api/v1/monitoring/cycle \
  -H 'Content-Type: application/json' \
  -d '{"simulate": {"192.168.1.42": "unreachable"}}'

# 2. Analyse what monitoring recorded (synchronous: you get the finished report)
curl -X POST http://127.0.0.1:8000/api/v1/diagnostics/investigate \
  -H 'Content-Type: application/json' -d '{}'

# 3. Read the incident it opened
curl "http://127.0.0.1:8000/api/v1/incidents?active_only=true"

# 4. Bring the device back and investigate again: the incident closes itself
curl -X POST http://127.0.0.1:8000/api/v1/monitoring/cycle \
  -H 'Content-Type: application/json' \
  -d '{"simulate": {"192.168.1.42": "ok"}}'
curl -X POST http://127.0.0.1:8000/api/v1/diagnostics/investigate \
  -H 'Content-Type: application/json' -d '{}'
```

Every finding is tagged `observed_fact`, `hypothesis` or `unknown`. A failed ICMP probe
appears as a hypothesis listing the alternatives — firewall dropping ICMP, device asleep,
monitor path broken — and never as the fact "offline". Running the same investigation twice
joins the same incident instead of opening a second one.

## API

| Method | Endpoint | Purpose | Status |
| --- | --- | --- | --- |
| GET | `/api/v1/health` | Liveness. Never touches the database. | implemented |
| GET | `/api/v1/health/ready` | Readiness. Returns 503 when the database is unreachable. | implemented |
| GET | `/api/v1/devices` | Device inventory, filterable and paginated | implemented |
| GET | `/api/v1/devices/{id}` | Device detail | implemented |
| GET | `/api/v1/discovery/status` | Discovery mode, authorisation and last scan | implemented |
| POST | `/api/v1/discovery/scan` | Run a scan; 409 if not authorised | implemented |
| GET | `/api/v1/monitoring/status` | Monitoring mode, scheduler state, open conditions | implemented |
| GET | `/api/v1/monitoring/config` | Effective per-device monitoring configuration | implemented |
| PATCH | `/api/v1/monitoring/config` | Create or update monitoring targets | implemented |
| POST | `/api/v1/monitoring/cycle` | Run one cycle **synchronously** (200, not 202) | implemented |
| GET | `/api/v1/monitoring/events` | Monitoring events, paginated | implemented |
| GET | `/api/v1/devices/{id}/metrics` | Stored measurements, filterable by type and time | implemented |
| GET | `/api/v1/devices/{id}/monitoring` | Availability, latency and loss statistics | implemented |
| GET | `/api/v1/incidents` | Incidents, filterable by status, severity, device | implemented |
| GET | `/api/v1/incidents/{id}` | Incident detail with recent findings and event links | implemented |
| PATCH | `/api/v1/incidents/{id}` | Lifecycle transition; 409 if not allowed | implemented |
| POST | `/api/v1/incidents/{id}/resolve` | Resolve with notes | implemented |
| POST | `/api/v1/incidents/{id}/reopen` | Reopen; a reason is required | implemented |
| GET | `/api/v1/incidents/{id}/findings` | Findings attached to an incident | implemented |
| POST | `/api/v1/diagnostics/investigate` | Run the rule engine **synchronously** (200, not 202) | implemented |
| GET | `/api/v1/diagnostics/reports` | Diagnostic reports, newest first | implemented |
| GET | `/api/v1/diagnostics/reports/{id}` | Report with its findings | implemented |
| POST | `/api/v1/diagnostics/reports/{id}/reproduce` | Re-run from the stored parameters | implemented |
| GET | `/api/v1/diagnostics/findings` | Findings across reports | implemented |
| GET | `/api/v1/diagnostics/findings/{id}` | Finding with its evidence | implemented |
| GET | `/api/v1/diagnostics/findings/{id}/evidence` | The observations behind a finding | implemented |

`GET /api/v1/health` returns exactly:

```json
{ "status": "healthy", "service": "netguard" }
```

Full contracts, including error shapes and the reasoning behind the status codes, are in
[`docs/api.md`](docs/api.md). How discovery works — modes, identity rules and what
"disappeared" actually claims — is in [`docs/network-discovery.md`](docs/network-discovery.md).
How monitoring works — probes, thresholds, event lifecycle and the limits of the evidence —
is in [`docs/monitoring.md`](docs/monitoring.md). How observations become incidents, and why
a device that flaps produces one incident rather than forty, is in
[`docs/incidents.md`](docs/incidents.md). What each diagnostic rule claims, how evidence
strength is assigned, and where the engine refuses to guess, is in
[`docs/diagnostics.md`](docs/diagnostics.md).

---

## Security and safety posture

- **Discovery is off by default.** `DISCOVERY_MODE=disabled` and `NETWORK_CIDR` is empty;
  the application logs the reason instead of scanning. `live` mode refuses to run without
  an authorised CIDR, rejects public ranges, and caps the target range at
  `DISCOVERY_MAX_HOSTS`.
- **Simulated data is always labelled.** Fixture scans carry `simulated: true` in the API
  response and in every event's `details`, so demo data cannot masquerade as observation.
  The same holds for simulated probes: every metric row records `simulated: true`.
- **Monitoring is off by default.** `MONITORING_MODE=disabled`; the scheduler is opt-in via
  `MONITORING_SCHEDULER_ENABLED`. `live` mode additionally requires an authorised
  `NETWORK_CIDR`, refuse any target outside it at the probe boundary, refuses hostnames
  (which could resolve elsewhere), and does not follow HTTP redirects or use a proxy.
- **A failed probe is not proof of an outage.** Probe failures are recorded as evidence;
  only a configurable run of consecutive failures opens `DEVICE_UNREACHABLE`, and the
  event says in its own `details` what it does and does not prove.
- **A broken monitor is not a broken device.** Probe errors are excluded from availability
  and never open a device condition.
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
| 3 | Monitoring: probes, metrics, thresholds, events, scheduler | **done** |
| 3b | Native collector as a separate process | pending |
| 4 | Deterministic diagnostic engine, evidence, incidents | **done** |
| 5 | React dashboard | **done** |
| 6 | Docker Compose deployment | next |
| 7 | Auth, audit trail, backups | pending |

## Licence

MIT — see [`LICENSE`](LICENSE).
