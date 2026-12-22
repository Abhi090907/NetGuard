# Monitoring

Monitoring answers one question — *is this device reachable and responsive right now?* —
and stores the evidence behind the answer. It deliberately does **not** update the device
inventory, decide that a device is broken, or take any action.

---

## 1. What monitoring is, and what it is not

| Monitoring does | Monitoring does not |
| --- | --- |
| Runs probes against configured targets | Change `devices.status` or any other inventory field |
| Stores numeric measurements with the probe's status | Claim a device is powered off |
| Derives availability, latency and loss statistics | Decide *why* something is slow |
| Emits threshold-based events, with recovery events | Reboot, reconfigure or "fix" anything |
| Records what it did and how, in `events` | Treat its own failures as device failures |

Two invariants carry most of the design weight:

1. **Inventory and monitoring are separate evidence.** `devices` records what discovery
   observed; `metrics` and monitoring `events` record what probes measured. Keeping them
   apart is what allows the statement "ARP saw this device, ICMP did not answer" — the
   distinction the whole project exists to preserve. Merging reachability into
   `devices.status` would destroy it.

2. **A probe error is not a device failure.** `ProbeStatus.ERROR` means the monitor could
   not complete the check (missing binary, permissions, a bug). Errors are excluded from
   availability percentages and never open a device condition. A monitor that blames the
   network for its own problems produces alerts nobody can trust.

---

## 2. Architecture

```
                 ┌──────────────────────────────────────────┐
                 │  scheduler (one thread, off by default)   │
                 └───────────────────┬──────────────────────┘
                                     │ run_cycle(session, settings)
                 ┌───────────────────▼──────────────────────┐
   MonitorTarget │  services.monitoring                     │
   rows +        │  1. resolve targets                      │
   implicit ICMP │  2. probe  ──────────────┐               │
                 │  3. persist metrics      │               │
                 │  4. evaluate thresholds  │               │
                 │  5. emit events          │               │
                 └───────────┬──────────────┼───────────────┘
                             │              │
              ┌──────────────▼───┐   ┌──────▼─────────────────────┐
              │ metrics          │   │ Probe (protocol)           │
              │ events           │   │  ├─ SimulatedProbe         │
              └──────────────────┘   │  └─ Icmp/Tcp/HttpProbe     │
                                     └────────────────────────────┘
                                              ▲
                                     factory.build_probes()
                                     (mode decides which)
```

`app/monitoring/` holds the domain:

| Module | Responsibility |
| --- | --- |
| `models.py` | `ProbeTarget`, `ProbeOutcome`, `MetricSample`, `Probe` protocol, outcome→metric rules |
| `probes.py` | Real ICMP, TCP and HTTP probes (authorised-network only) |
| `simulated.py` | Scripted probes; imports no transport at all |
| `factory.py` | The single place that decides whether real probes may exist |
| `thresholds.py` | `MonitoringThresholds` value object |
| `scheduler.py` | One daemon thread, one cycle at a time |
| `errors.py` | `MonitoringDisabledError`, `UnauthorisedTargetError`, `InvalidTargetError` |

`app/services/monitoring.py` owns target resolution, the cycle itself, and the read models
(statistics, history, configuration).

---

## 3. Probe interfaces

A probe is small enough to state in full:

```python
class Probe(Protocol):
    probe_type: ProbeType
    simulated: bool
    def run(self, target: ProbeTarget) -> ProbeOutcome: ...
```

`ProbeOutcome` carries the status (`success` / `failure` / `timeout` / `error`), the
observed duration, packet loss where meaningful, and free-form `detail`.

Rules that every implementation follows:

- **Ordinary failures are outcomes, not exceptions.** A refused connection, a closed port
  and an HTTP 500 all return normally.
- **Authorisation failures raise.** Probing outside the authorised network is a
  configuration bug, not a network condition, and must be loud.
- **`latency_ms` is the duration of the attempt**, including failed attempts (a refusal in
  2 ms reads very differently from a 1000 ms timeout). ICMP is the exception: silence has
  no round-trip time, so it stays `None` rather than being invented.

| Probe | Measures | Live implementation |
| --- | --- | --- |
| `ProbeType.ICMP` | Round-trip time, packet loss over `ping_count` packets | platform `ping` via argv list, `shell=False` |
| `ProbeType.TCP` | Connect/disconnect duration against one port | `socket.create_connection` with timeout |
| `ProbeType.HTTP` | Status code and response time for one URL | `urllib` with a no-proxy, no-redirect opener |
| `ProbeType.SNMP` | *not implemented* — see §10 | — |

Dependency injection happens in exactly one place:

```python
probes = build_probes(settings)          # raises if monitoring is disabled
result = run_cycle(session, settings, probes=probes)
```

Tests never call `build_probes` for `live`; they pass a `SimulatedProbeSet` (or a hand
written stub) directly. There is no code path in which a simulated configuration silently
escalates to real traffic.

---

## 4. Metric definitions

A metric row is one number plus the status of the probe that produced it:

```
metrics(device_id, metric_type, value, unit, source, probe_status, details, recorded_at)
```

`probe_status` is what makes failure storable: a probe that timed out has no latency to
report, but it still happened, and omitting the row would shrink the availability
denominator exactly when things go wrong. `details` holds the non-numeric evidence — HTTP
status code, error text, port, packet counts, and `simulated`.

| Metric type | Unit | Written when | Meaning |
| --- | --- | --- | --- |
| `ping_packet_loss_pct` | `%` | every ICMP cycle | percentage of packets with no reply |
| `ping_latency_ms` | `ms` | ICMP cycle that got ≥1 reply | mean round-trip time |
| `tcp_connect_ms` | `ms` | every TCP cycle | connect duration (also on failure) |
| `http_response_ms` | `ms` | every HTTP cycle | response duration (also on failure) |

### The spine

Each probe kind has one metric written on **every** execution — its *spine*:

| Probe | Spine metric |
| --- | --- |
| ICMP | `ping_packet_loss_pct` |
| TCP | `tcp_connect_ms` |
| HTTP | `http_response_ms` |

Availability and probe counts are derived from the spine, so "one row per execution" is a
property the code guarantees rather than a coincidence. No extra `up`/`down` series is
stored: `probe_status` already carries that fact, and duplicating it would create two
sources of truth for the same thing.

### Derived statistics

`GET /api/v1/devices/{id}/monitoring` computes, over a window:

- `probes_total`, `counts` per status;
- `availability_pct = success / (success + failure + timeout) × 100`, `null` when nothing
  was attempted. **Errors are excluded** — they describe the monitor, not the device.
- `latency_ms`: `min`, `max`, `avg`, `median`, `p95` (nearest-rank), `samples` — from
  successful measurements only;
- `packet_loss_pct`: `avg`, `max`, `successful_probes`, `failed_probes` (ICMP only, errors
  excluded).

Nothing here is precomputed and stored; the numbers are recomputed from rows, so they can
never drift from the underlying evidence.

---

## 5. Collection intervals

| Setting | Default | Meaning |
| --- | --- | --- |
| `MONITOR_INTERVAL_SECONDS` | 60 | global cycle interval (≥ 5) |
| `monitor_targets.interval_seconds` | `NULL` | per-target override; `NULL` inherits the global value |
| `MONITOR_TIMEOUT_MS` | 1000 | per-probe timeout |
| `MONITOR_PING_COUNT` | 3 | ICMP packets per cycle |

The scheduler ticks every `MONITOR_INTERVAL_SECONDS` and, for each target, skips it when
the target's own interval has not elapsed since its last spine measurement. A manual
`POST /monitoring/cycle` ignores intervals and probes everything — an operator asking
"check now" means now.

### Scheduler guarantees

- **No overlap.** A cycle holds a non-blocking lock. If the previous cycle is still
  running, the tick is counted as `cycles_skipped` instead of queueing. A hung probe
  therefore delays monitoring rather than multiplying it.
- **No uncontrolled threads.** One daemon thread, created in `start()`, named
  `netguard-monitoring`, joined in `stop()`. Nothing starts at import time, and the
  scheduler is off unless `MONITORING_SCHEDULER_ENABLED=true`.
- **Bounded shutdown.** `stop(timeout)` waits for the in-flight cycle; probes are bounded
  by their own timeouts, so the wait is finite. The lifespan handler stops the scheduler on
  application shutdown.
- **No new infrastructure.** No Redis, no Celery, no worker pool. A home network needs a
  heartbeat, not a distributed queue.

---

## 6. Events and thresholds

Thresholds are configuration, never literals buried in comparisons:

| Setting | Default | Used for |
| --- | --- | --- |
| `MONITOR_LATENCY_WARNING_MS` | 150 | `HIGH_LATENCY` |
| `MONITOR_PACKET_LOSS_WARNING_PCT` | 20 | `PACKET_LOSS_DETECTED` |
| `MONITOR_FAILURE_THRESHOLD` | 3 | consecutive failures before any failure condition opens |
| `MONITOR_RECOVERY_THRESHOLD` | 1 | consecutive successes before a condition closes |

### Conditions

Each condition is a pair of event types — one opens it, one closes it:

| Condition opens | Closes with | Probe | Fires when |
| --- | --- | --- | --- |
| `DEVICE_UNREACHABLE` | `DEVICE_RECOVERED` | ICMP | ≥ `FAILURE_THRESHOLD` consecutive non-successes |
| `HIGH_LATENCY` | `LATENCY_RECOVERED` | ICMP | latency > `LATENCY_WARNING_MS` |
| `PACKET_LOSS_DETECTED` | `PACKET_LOSS_RECOVERED` | ICMP | loss ≥ `PACKET_LOSS_WARNING_PCT` while the probe still succeeds |
| `TCP_CHECK_FAILED` | `TCP_CHECK_RECOVERED` | TCP | ≥ `FAILURE_THRESHOLD` consecutive failures |
| `HTTP_CHECK_FAILED` | `HTTP_CHECK_RECOVERED` | HTTP | ≥ `FAILURE_THRESHOLD` consecutive failures |

Notes on intent:

- **Partial loss is its own diagnosis.** 60 % loss is degraded, not down; total silence is
  `DEVICE_UNREACHABLE`. The loss condition is therefore only evaluated when the probe
  succeeded, so one outage does not produce two alerts.
- **Latency and loss are not evaluated during an outage.** That leaves an earlier finding
  open instead of silently clearing it; it closes when a successful probe shows it cleared.
- **Severity reflects blast radius.** A gateway losing reachability is `critical`; anything
  else is `warning`. Recoveries are `info`.
- **The event records its own limits.** `DEVICE_UNREACHABLE` carries
  `confidence: medium` and a `limitation` sentence saying a failed probe proves the check
  failed, not that the device is down. Downstream code is not asked to remember that.

### Duplicate suppression

There is no in-memory "already alerted" flag, because a restart would lose it and re-alert.
Instead a condition is open exactly when the newest event of its pair is the opening one:

```sql
SELECT event_type FROM events
WHERE device_id = :d AND event_type IN ('DEVICE_UNREACHABLE', 'DEVICE_RECOVERED')
ORDER BY occurred_at DESC, created_at DESC LIMIT 1
```

The evidence *is* the state: idempotent across restarts, testable without poking internals,
and it cannot disagree with the event log. The cost is one small indexed query per
condition per evaluated target.

Each cycle also writes one audit event — `MONITORING_CYCLE_COMPLETED`, or
`MONITORING_CYCLE_FAILED` when nothing succeeded and errors were recorded — carrying the
counts, duration and up to 20 error strings.

---

## 7. Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `MONITORING_MODE` | `disabled` | `disabled` \| `simulated` \| `live` |
| `MONITORING_SCHEDULER_ENABLED` | `false` | opt-in background collection |
| `MONITOR_INTERVAL_SECONDS` | `60` | ≥ 5 |
| `MONITOR_TIMEOUT_MS` | `1000` | 100–60000 |
| `MONITOR_PING_COUNT` | `3` | 1–10 |
| `MONITOR_IMPLICIT_ICMP` | `true` | probe devices that have no stored target |
| `MONITOR_LATENCY_WARNING_MS` | `150` | |
| `MONITOR_PACKET_LOSS_WARNING_PCT` | `20` | 0–100 |
| `MONITOR_FAILURE_THRESHOLD` | `3` | 1–20 |
| `MONITOR_RECOVERY_THRESHOLD` | `1` | 1–20 |
| `PING_PATH` | `ping` | live ICMP only |

### Implicit targets

A device with no `monitor_targets` row but an IP address is probed with ICMP
(`MONITOR_IMPLICIT_ICMP=true`). These targets are **resolved at runtime and never written
to the database** — monitoring must not edit the inventory as a side effect. They are
reported as `implicit: true` by `GET /monitoring/config`.

A device with **any** stored row — even a disabled one — gets no implicit target. Disabling
a target means "do not monitor this", and silently substituting a different probe would
overrule a deliberate decision.

### Per-device configuration

```http
PATCH /api/v1/monitoring/config
{"targets": [{"device_id": "…", "probe_type": "tcp", "port": 443,
              "interval_seconds": 120, "enabled": true}]}
```

Upserts are idempotent per `(device, probe_type)`. Validation is explicit — TCP requires a
port, HTTP requires an absolute `http(s)` URL, intervals and timeouts are range-checked,
`snmp` is rejected as unimplemented — and returns `422` with a sentence, rather than
letting a database `CHECK` surface as a `500`. In `live` mode an HTTP target must use an IP
literal.

---

## 8. Simulated versus live monitoring

| | `simulated` | `live` |
| --- | --- | --- |
| Network I/O | **none** | yes, inside `NETWORK_CIDR` only |
| Results | scripted / deterministic per address | measured |
| Requires `NETWORK_CIDR` | no | yes |
| Labelling | `simulated: true` in every metric and event | `simulated: false` |
| API `simulate` overrides | accepted | rejected with `409` |
| Purpose | development, tests, demos, CI | real use |

### Simulated monitoring does not measure anything

Numbers produced in `simulated` mode are **not** measurements of your network. Default
latencies are a deterministic function of the target address, chosen so repeated runs are
stable and obviously synthetic; scripted scenarios return exactly what the scenario says.
They exist to exercise the pipeline — persistence, thresholds, dedupe, recovery, API —
without a single packet leaving the machine.

`app/monitoring/simulated.py` imports no transport module at all, and a test asserts that
by reading the module source. There is no fallback from simulated to real.

### Safety gates for live mode

1. `MONITORING_MODE=live` **and** a non-empty, private `NETWORK_CIDR`, else the factory
   raises `MonitoringDisabledError` and the API returns `409`.
2. Each probe re-checks the target address against that CIDR before acting. A target
   outside it raises `UnauthorisedTargetError` — it does not probe "just this once".
3. Hostnames are refused in live mode: a DNS answer can point outside the authorised range.
4. HTTP probes ignore proxy environment variables and refuse to follow redirects, for the
   same reason.
5. The API cannot inject simulated results into a live deployment (`409`), so live evidence
   can never be fabricated through the interface.

---

## 9. Known limitations

- **ICMP depends on the platform `ping` binary** and parses its text output. Windows and
  Linux are covered by the parsing regex; other platforms are untested. A missing binary
  surfaces as a probe error, not a device outage.
- **ICMP is frequently blocked.** A device that drops ICMP but serves TCP is reachable;
  this is why `UNREACHABLE` is not `OFFLINE` and why the event says so.
- **`ping` output parsing is a heuristic.** Replies are counted by matching `time=…ms`
  occurrences, so an unusual localisation could under-count.
- **HTTP status codes live in `details`, not in a numeric column.** Status-code time series
  therefore need JSON extraction; a dedicated metric type was rejected as redundant.
- **No concurrency.** Probes run sequentially; with N devices the cycle costs roughly
  N × timeout in the worst case. Fine for a home LAN, not for a /16.
- **Percentiles are nearest-rank over in-memory values** in the requested window, not a
  streaming sketch. Windows are capped at 7 days by the API.
- **Cycle evaluation is O(targets)** with a small constant number of queries per target
  (trailing-run check, condition lookup). Deliberate: correctness over scale for now.
- **`metrics` grows without bound.** No retention or downsampling exists yet.
- **The scheduler is single-process.** Two API replicas would each run cycles; there is no
  leader election.
- **No ICMPv6 or SNMP yet**, and no jitter or traceroute metrics.

---

## 10. Future SNMP integration

`ProbeType.SNMP` exists in the vocabulary and is **rejected by configuration validation**,
so the gap is visible rather than silently ignored.

SNMP fits the existing shape without redesign:

1. `SnmpProbe` implementing the same `Probe` protocol, returning `ProbeOutcome` with
   `MetricType.SNMP_VALUE` (unit from the OID) in `details`.
2. Router monitoring becomes a `MonitorTarget` with `probe_type=snmp` plus an OID list,
   which needs one nullable column or a small companion table.
3. Thresholds become per-OID comparisons; the event vocabulary gains an SNMP condition pair.
4. Credentials must come from configuration or a secret store — never from the database in
   plaintext — and SNMPv3 should be the default, with v1/v2c opt-in.

Until then, `snmp` targets are refused with a message listing the supported types.
