# Architecture

## Layering

NetGuard is organised so that *observation*, *interpretation*, and *action* never blur
together. That separation is the whole point of the project.

```
        ┌──────────────────────────────────────────────────────────┐
        │ 4. Interfaces        REST API · dashboard · alerts · HA   │
        ├──────────────────────────────────────────────────────────┤
        │ 3. Evidence          PostgreSQL: devices, events,        │
        │                      metrics, incidents, audit logs      │
        ├──────────────────────────────────────────────────────────┤
        │ 2. Reasoning         event processor · diagnostic engine │
        │                      automation engine (policy-gated)    │
        ├──────────────────────────────────────────────────────────┤
        │ 1. Collection        discovery · probes · router adapter │
        └──────────────────────────────────────────────────────────┘
```

**Data only flows upward.** The collection layer may not decide that a device is broken;
it reports what a probe returned. The reasoning layer may not invent a measurement; it
reads recorded evidence. The interface layer may not execute a change; it requests one.

## Layer 1 — Collection

Each source of observation is an adapter behind a common interface, because they fail
differently and have different trust levels:

| Source | Yields | Trust note |
| --- | --- | --- |
| ARP | IPv4 address ↔ MAC | Local link only; ages out |
| ICMP | reachability, RTT, loss | Many devices deprioritise or drop ICMP |
| Nmap | host discovery, ports, OS hints | Slower; may be blocked; OS match is a guess |
| mDNS | services a device advertises | Only what a device chooses to announce |
| TCP/HTTP | specific service reachability | Proves the service, not the host's health |
| SNMP | router counters | Often unavailable on consumer routers |

No single source may declare a device offline. That conclusion requires corroboration.

## Layer 2 — Reasoning

**Event processor.** Turns repeated raw observations into state transitions. Three
consecutive ICMP timeouts produce one `DEVICE_UNREACHABLE` event, not three rows.

**Diagnostic engine.** Deterministic rules over recorded evidence, evaluated in a fixed
order from the widest blast radius inward:

```text
router unreachable          → ROUTER_UNREACHABLE          (whole network suspect)
router up, WAN down         → POSSIBLE_WAN_OR_DNS_FAILURE
router up, one device down  → DEVICE_SPECIFIC_ISSUE
router up, all devices down → SUSPECT_WIFI_OR_SWITCH_LAYER
```

Each verdict carries its supporting evidence, a confidence level, and its own limits.
A rule that cannot distinguish two causes must say so rather than pick one.

**Automation engine.** Receives a *recommendation*, then checks: is the action on the
allowlist, does it need human approval, is the target right, is there a rollback, and can
the outcome be verified? An action that cannot be verified is not executed.

## From observation to inventory (implemented, Phase 2)

The dependency direction is strictly one-way:

```text
app/discovery (scanners, parsers, dataclasses)
        │  ScanReport
        ▼
app/services/inventory.apply_scan
        │
        ▼
devices + events
```

`app/discovery` knows nothing about the database. `app/services/inventory` knows nothing
about *how* a host was observed. `apply_scan` is the only writer of the `devices` table,
so identity rules — MAC first, IP only to adopt a row that has no MAC — exist in exactly
one place.

Two consequences that will matter later:

- Phase 3's native collector can reuse parsing and reconciliation unchanged; it only has
  to produce a `ScanReport`.
- Parsers are pure functions of text, so they are tested against recorded fixtures with
  no mocks and no network access at all.

See [`network-discovery.md`](network-discovery.md) for modes, parser filtering rules and
the semantics of "disappeared".

## From measurements to conditions (implemented, Phase 3)

Monitoring keeps the same one-way dependency, with probes as the pluggable end:

```text
app/monitoring (Probe protocol, simulated + real probes, thresholds)
        │  ProbeOutcome
        ▼
app/services/monitoring.run_cycle
        │
        ├──▶ metrics  (one row per measurement, with probe_status + details)
        └──▶ events   (threshold transitions, deduplicated, with recovery)
```

`app/monitoring` performs no database access. `run_cycle` performs no I/O beyond calling
probes. The two facts that make the layer testable are:

- **Probes are injected.** `run_cycle(session, settings, probes=...)` means a test supplies
  scripted outcomes and the entire pipeline — persistence, thresholds, dedupe, recovery —
  runs without a socket.
- **State is derived, not cached.** Whether a condition is open is read from the newest
  event of its pair, and consecutive-failure counts are read from stored metrics. There is
  no in-memory flag to lose on restart, and no way for a flag to disagree with the log.

The scheduler adds one thread and nothing else: no queue, no broker, no worker pool. Its
only job is to call `run_cycle` on a tick, holding a non-blocking lock so a slow cycle
delays monitoring instead of duplicating it.

See [`monitoring.md`](monitoring.md) for probe semantics, thresholds and the limits of the
evidence.

## From conditions to incidents (implemented, Phase 4)

Phase 3 turned measurements into conditions (an event pair per condition). Phase 4 adds the
layer above it: conditions plus measurements become **findings**, and findings are grouped
into **incidents**.

```
metrics, events, inventory
        │  app/diagnostics/context.py     windowed, immutable evidence corpus
        ▼
   EvidenceContext
        │  rules.py / correlation.py      pure functions, no clock, no network
        ▼
   Finding[]  (observed_fact | hypothesis | unknown, + evidence refs + strength)
        │  services/diagnostics.py        persisted as report -> finding -> evidence
        ▼
   DiagnosticReport  ──▶ services/incidents.py ──▶ Incident (one per group_key)
```

Three properties are structural rather than aspirational:

- **The rules cannot invent evidence.** `Finding.__post_init__` rejects a finding with no
  evidence references; `statement_type` and `evidence_strength` are enum columns, so
  "unknown" cannot quietly carry a confidence.
- **Deduplication is a database invariant.** `incidents.group_key` is unique, so a repeated
  investigation joins or reopens one row instead of creating a second.
- **Deleting data cannot erase history.** Device references are `ON DELETE SET NULL` with a
  label snapshot, and evidence snapshots the value it read.

The engine is deterministic and synchronous: no queue, no worker, no LLM.

## Layer 3 — Evidence

PostgreSQL is the system of record. The schema after Phase 4:

- `devices` — identity (MAC preferred, IP never treated as identity), inferred kind,
  observed status, first/last seen. Written by inventory reconciliation only; monitoring
  never touches it.
- `events` — immutable, attributed to a source (`arp`, `icmp`, `nmap`, …), optionally
  device-scoped. Network-wide events carry a NULL `device_id`.
- `metrics` — narrow (one row per value) so new probe types need no migration. Carries
  `probe_status` (success / failure / timeout / error) and a `details` JSON column for
  non-numeric evidence: status codes, error text, packet counts, `simulated`.
- `monitor_targets` — per-device monitoring configuration; nullable overrides that inherit
  from application settings rather than duplicating them.

Phase 4 adds `incidents`, `incident_devices`, `incident_events`, `diagnostic_reports`,
`report_devices`, `diagnostic_findings` and `finding_evidence`. The incident tables hold
state and links, not copies of monitoring data; the diagnostic tables hold findings and
evidence *references* (with value snapshots) rather than duplicated metric histories.

Still to come: `automation_policies`, `automation_executions`, `audit_logs`.

## Layer 4 — Interfaces

FastAPI exposes a versioned REST surface under `/api/v1`. The API is the contract; the
dashboard is one consumer of it and holds no privileged logic of its own.

## Cross-cutting decisions

**Synchronous SQLAlchemy on psycopg3.** Async drivers add greenlet and event-loop
coupling for no benefit at this scale; FastAPI already runs `def` endpoints in a
threadpool. Background probes use `asyncio` for concurrency, not for database access.

**Portable schema.** Enums are stored as `VARCHAR + CHECK` rather than native PostgreSQL
enums, and constraints use functions available in both PostgreSQL and SQLite. One
migration therefore serves production and the test suite, and tests need no container.

**Collector runs natively, not in a bridge network.** LAN discovery depends on ARP and
broadcast reachability, which a Docker bridge does not provide. The collector is a native
process (or a container with deliberate host networking), not a service behind NAT.

## Failure behaviour

- The API starts even when the database is unreachable, reports `degraded` on
  `/health/ready`, and logs the reason. It does not crash-loop.
- `/health` never queries the database, so liveness and readiness fail independently.
- Unhandled exceptions are logged with a request id and returned as structured JSON.
- A monitoring cycle isolates every probe: one probe raising cannot abort the cycle or the
  scheduler loop. The failure is recorded as `ProbeStatus.ERROR` in a metric row, counted
  as `cycles_failed` if it prevents persistence, and logged with the target key.
- A failed probe does **not** become a device condition until it repeats beyond the
  configured threshold, and never when the failure is the monitor's own.
