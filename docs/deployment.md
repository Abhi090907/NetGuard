# Deployment and local operation

## Current state (Phase 1)

Only the backend exists. It runs natively on the development machine and stores data in
PostgreSQL, or in SQLite when PostgreSQL is not available.

| Component | How it runs now | How it will run |
| --- | --- | --- |
| API | native uvicorn on `127.0.0.1:8000` | container, Phase 6 |
| Database | SQLite file | PostgreSQL container, Phase 6 |
| Collector | not implemented | native process (LAN access required) |
| Frontend | not implemented | container, Phase 5–6 |

## Local run

```powershell
cd C:\Users\ABHI\netguard\backend
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Stop with `Ctrl+C`. Logs are JSON by default; set `LOG_FORMAT=console` in `.env` for
human-readable output.

## Schema management

```powershell
cd backend
.venv\Scripts\python.exe -m alembic upgrade head       # apply
.venv\Scripts\python.exe -m alembic downgrade -1       # one step back
.venv\Scripts\python.exe -m alembic check              # models vs database
.venv\Scripts\python.exe -m alembic revision --autogenerate -m "describe change"
```

`alembic check` is the guard against drift: it reports any difference between the models
and the migrated schema.

## Using PostgreSQL instead of SQLite

Set in `.env`:

```
DATABASE_URL=postgresql+psycopg://netguard:change_me@localhost:5432/netguard
```

Then `alembic upgrade head`. The same migration applies — the schema is deliberately
portable (non-native enums, `length()`-based checks).

### Why PostgreSQL is not yet running here

Docker Desktop is installed on this machine but has never completed its first run: the
`com.docker.service` service is `Stopped`/`Manual` and WSL 2 has **no distributions**
installed. Completing that setup requires an elevated first run.

This is a one-time manual step:

1. Start **Docker Desktop** from the Start menu.
2. Accept the service agreement and allow the elevated prompt when it appears.
3. Wait for "Engine running".
4. Confirm with `docker compose version` and `docker info`.

Until then, SQLite is used for local development. **SQLite is a development convenience,
not the deployment target** — it lacks concurrent writers and the `JSONB`/indexing
features the later phases use.

## Windows specifics worth knowing

**Proxy.** `pip`, `npm` and `git` do not read the WinINET proxy that Windows configures.
If installs fail with `WinError 10013` ("socket access forbidden"), export it explicitly:

```powershell
$env:HTTP_PROXY  = "http://proxy.example.com:8080"
$env:HTTPS_PROXY = "http://proxy.example.com:8080"
```

`NO_PROXY` should include `localhost,127.0.0.1` so local health checks bypass it.

**Docker and LAN discovery.** A container on the default bridge network cannot perform
ARP or broadcast discovery against the physical LAN. The collector must run natively or
with host networking. This is a design constraint, not a workaround.

**Pipeline operator precedence.** `&&` binds to the whole pipeline in PowerShell 7+, so
`cmd1 && cmd2 | filter` filters only `cmd2`. Wrap pipelines in parentheses when combining
them with `&&`.

## Container deployment (Phase 6, not yet implemented)

The intended shape:

```yaml
services:
  api:      # FastAPI, bound to 127.0.0.1:8000 on the host
  db:       # postgres:17, private network only, named volume, healthcheck

volumes:
  postgres_data:
```

Rules that will apply:

- PostgreSQL publishes no host port.
- Both services declare health checks and `restart: unless-stopped`.
- `docker compose up --build` is the single entry point.
- The collector is documented as a native process, not a container behind NAT.
