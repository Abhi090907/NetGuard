# Diagnostics

NetGuard's diagnostic engine turns stored observations into **explainable, rule-based
findings**. It is deterministic: the same evidence and thresholds always produce the same
findings. There is no LLM in the decision path, no external AI service, no paid API, and
no network access during an investigation.

An investigation reads only what monitoring has already recorded. It never probes, scans
or touches a router.

## Pipeline

```
             ┌──────────────────────────────────────────┐
 metrics ───▶│ load_context()  windowed, immutable       │
 events  ───▶│  · per-device probe windows               │──▶ EvidenceContext
 devices ───▶│  · condition state (from newest event)    │
             │  · trailing failure runs                  │
             └──────────────────────────────────────────┘
                              │
                ┌─────────────┴─────────────┐
                ▼                           ▼
        run_device_rules()          run_correlation_rules()
        (per device, 10 rules)      (network-level, 2 rules)
                │                           │
                └─────────────┬─────────────┘
                              ▼
                        investigate()
                  ordered findings + summary + limitations
                              │
                              ▼
              persistence: report → findings → evidence
                              │
                              ▼
                  incident grouping (see incidents.md)
```

Every rule is a pure function of `(DeviceEvidence, EvidenceContext)`. Nothing reads the
clock or a socket inside a rule, which is what makes the output reproducible and the rules
testable without a database.

| Module | Responsibility |
| --- | --- |
| `app/diagnostics/context.py` | load the windowed evidence once, immutably |
| `app/diagnostics/rules.py` | device- and service-level rules |
| `app/diagnostics/correlation.py` | network-level hypotheses across devices |
| `app/diagnostics/engine.py` | run, order, summarise |
| `app/diagnostics/thresholds.py` | thresholds and the parameters a report stores |
| `app/diagnostics/grouping.py` | deterministic incident keys |

## Three kinds of statement

The engine never blurs what it measured with what it suspects. Every finding carries a
`statement_type`:

| Type | Meaning | Example |
| --- | --- | --- |
| `observed_fact` | directly supported by recorded measurements | "median ICMP latency 410 ms over 9 probes (threshold 150 ms)" |
| `hypothesis` | an explanation inferred from several observations | "the device appears unreachable" |
| `unknown` | the system cannot say | "no monitoring measurements in the window" |

The rules that follow from this are absolute:

- **A failed ICMP probe never establishes that a device is offline.** It produces a
  `hypothesis` whose `alternatives` name the innocent explanations: a host firewall
  dropping ICMP, a sleeping device, a broken monitor path, a changed address.
- **A monitoring error is never a device failure.** `ProbeStatus.ERROR` is excluded from
  every count of availability, loss and failure. A device whose probes all errored yields
  an `unknown` finding saying the monitor failed, not a failure finding saying the device
  did.
- **A hypothesis is not a root cause.** Findings say "consistent with", and list what else
  would explain the same evidence.

## Evidence strength

| Strength | Meaning |
| --- | --- |
| `insufficient` | not enough usable observations to make the claim; only `unknown` findings carry this |
| `low` | a small number of observations, or a statistic just over its threshold |
| `medium` | an open condition, or a sustained statistic over the minimum sample count |
| `high` | corroboration: complete loss with an open condition, two independent probe types agreeing, or a long sample |

`insufficient` is a first-class outcome, not an error. It is how the engine says "do not
act on this" without pretending the question was answered.

Evidence strength is computed per rule from explicit rules of thumb — the thresholds are
in the table below and in each rule's docstring. It is not a probability and must not be
read as one.

## Rule catalogue

### Device-level

| Rule id | Statement | Group | Fires when | Severity |
| --- | --- | --- | --- | --- |
| `device_unreachable` | hypothesis | reachability | `device_unreachable` condition open, or ≥ `failure_threshold` consecutive ICMP failures | high (critical if gateway) |
| `device_recovered` | observed fact | reachability | a `device_recovered` event exists after an earlier failure | low |
| `sustained_high_latency` | observed fact | performance | ≥ `min_observations` successful replies and (median ≥ `latency_warning_ms` or p95 ≥ threshold) | medium (low for spikes only) |
| `significant_packet_loss` | observed fact | performance | ≥ `min_observations` probes, average loss ≥ `packet_loss_warning_pct`, and loss in the most recent probes | high at ≥50%, else medium |
| `intermittent_connectivity` | hypothesis | intermittent | ≥ `flap_threshold` genuine state changes within the window | medium |
| `insufficient_evidence` | unknown | — | no usable measurements, or only monitor errors | info |

### Service-level

| Rule id | Statement | Group | Fires when | Severity |
| --- | --- | --- | --- | --- |
| `tcp_check_failed` | hypothesis | service | `tcp_check_failed` open, or ≥ `failure_threshold` consecutive TCP failures | high |
| `http_check_failed` | hypothesis | service | `http_check_failed` open, or ≥ `failure_threshold` consecutive HTTP failures | high |
| `service_unavailable_device_up` | hypothesis | service | TCP/HTTP failing **while** ICMP succeeded ≥ 90% over ≥ `min_observations` probes | high |
| `service_response_degradation` | observed fact | service | ≥ `min_observations` successful service probes with median ≥ `latency_warning_ms` | medium |

### Network-level (correlation)

| Rule id | Statement | Group | Fires when | Severity |
| --- | --- | --- | --- | --- |
| `multi_device_shared_outage` | hypothesis | network | ≥ `correlation_min_devices` devices failing now, with failure start times within `correlation_window_seconds` | high |
| `gateway_upstream_hypothesis` | hypothesis | network | a cluster exists **and** the gateway has usable measurements | critical if the gateway is failing; medium if it is healthy |

## Correlation

Correlation answers "is this several devices failing for one shared reason?" — the claim
most likely to mislead, so the bar is high.

```
1. A device is "failing now" if a condition is open OR it has
   >= failure_threshold consecutive failures on any probe type.
2. Each failing device gets a failure start: the oldest failure still in the window.
3. Devices are clustered when their start times fall within
   correlation_window_seconds of each other.
4. Fewer than correlation_min_devices in the largest cluster -> no network finding.
```

Two devices failing for *different lengths of time* are not one event, and the algorithm
refuses to treat them as one: a device that has been down for an hour and one that just
dropped will not cluster unless their failure starts actually overlap.

The gateway rule deliberately reports **both directions**:

- gateway failing with the others → a gateway/upstream cause is plausible (`high`, `critical`);
- gateway healthy while others fail → that is **evidence against** an upstream cause, and
  the finding says so (`medium`), pointing at the segment between gateway and devices.

Reporting only the first case would bias every conclusion toward "the router is broken".

NetGuard has no topology, no routing table and no configuration access. Correlation is
**temporal, not topological**, and every network finding says so in its `limitations`.

## What every finding contains

| Field | Purpose |
| --- | --- |
| `observed` | what was measured, in measurement terms |
| `interpretation` | the hypothesis, when one is warranted (nullable) |
| `alternatives` | other explanations that fit the same evidence |
| `next_checks` | what a human could check to confirm or eliminate the hypothesis |
| `limitations` | what this finding cannot tell you |
| `observation_count` | how many observations it rests on |
| `first_observed_at` / `last_observed_at` | the observation span |
| `evidence` | references to the events/metrics read, with snapshots |

Evidence rows are more than pointers: each stores `summary`, `value`, `unit` and
`observed_at` as read. The foreign keys are `ON DELETE SET NULL`, so a retention purge
removes the source metric without erasing the fact that the finding was supported. A
purged reference reads `metric:purged` rather than silently becoming a device reference.

## Configuration

All thresholds are settings, and each report stores the values it used.

| Setting | Default | Meaning |
| --- | --- | --- |
| `DIAGNOSTICS_WINDOW_SECONDS` | 3600 | default look-back (300–604800) |
| `DIAGNOSTICS_MIN_OBSERVATIONS` | 3 | samples needed before a statistical claim |
| `DIAGNOSTICS_FLAP_THRESHOLD` | 3 | state changes before "intermittent" |
| `DIAGNOSTICS_CORRELATION_WINDOW_SECONDS` | 120 | how close failures must be to cluster |
| `DIAGNOSTICS_CORRELATION_MIN_DEVICES` | 2 | devices needed for a shared-cause hypothesis |
| `MONITOR_LATENCY_WARNING_MS` | 150 | "slow" — shared with monitoring, not redefined |
| `MONITOR_PACKET_LOSS_WARNING_PCT` | 20 | "lossy" — shared with monitoring |
| `MONITOR_FAILURE_THRESHOLD` | 3 | consecutive failures before a condition |

The latency and loss thresholds are **reused from monitoring on purpose**. Two independent
definitions of "slow" would drift, and an operator would eventually be told that a device
is unhealthy by monitoring and healthy by diagnostics at the same moment.

## Reproducibility

A report stores `window_start`, `window_end`, `window_seconds`, every threshold it read,
and the device scope. Re-running it (`POST /diagnostics/reports/{id}/reproduce`) uses those
stored parameters against stored evidence, so:

- new data arriving after the original window cannot change the replay;
- the same evidence yields the same findings, in the same order;
- the replay is a **new** report, and it never creates or resolves incidents.

The end of the window is an explicit parameter (`window_end`) precisely so a report can be
anchored: an investigation that always means "now" is not reproducible by construction.

## Investigation is synchronous

An investigation is fast because it only reads stored rows. It is executed inline and the
API returns `200` with the finished report. There is no queue, no worker and no job id, so
the API never returns `202` and never promises an asynchronous result.

## Known limitations

- **Rules, not models.** The engine finds what its rules describe. A novel failure mode
  produces no finding rather than a weird one.
- **One monitor's view.** Latency and loss are measured from NetGuard's host, so the
  monitor's own path is part of every measurement.
- **No topology.** Shared causes are inferred from timing; the engine cannot say "these
  two devices are on the same switch".
- **Window-scoped statistics.** A slow trend longer than the window is invisible.
- **Condition state is global, measurements are windowed.** An incident can be open from
  an event older than the window while its supporting metrics have aged out; the finding
  then cites the condition through the device reference rather than pretending to have
  rows it does not have.
- **No remediation.** Findings recommend checks; the engine changes nothing.
