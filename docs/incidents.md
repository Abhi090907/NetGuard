# Incidents

An incident is a **group of related observations that describe one problem**. It is
not a copy of an event and not a wrapper around a single measurement.

The distinction matters:

| | Event | Incident |
| --- | --- | --- |
| Records | one transition ("probe failed") | one condition, over time |
| Cardinality | many per outage | one per condition |
| Lifecycle | immutable | open → investigating → resolved → reopened |
| Carries | severity, message, details | severity, devices, findings, resolution notes |

Monitoring emits an event when a threshold is crossed. Diagnostics turns those events,
metrics and inventory observations into findings, and findings are grouped into incidents.
That is why a device that flaps for an hour produces **one** incident with many
observations rather than forty incidents.

## Identity and deduplication

An incident's identity is its `group_key`:

```
<scope>:<scope id or *>:<group class>

device:4f1c…:reachability
device:4f1c…:performance
device:4f1c…:service
network:*:network
```

`group_key` is **unique in the database**. That single constraint is the entire
deduplication mechanism — there is no in-memory "already alerted?" flag that a restart
could forget, and no race in which two investigations create the same incident twice.

Group classes are coarse on purpose, because two rules that describe the same underlying
problem must not produce two incidents:

| Group | What it covers | Rules that feed it |
| --- | --- | --- |
| `reachability` | the device stopped answering | `device_unreachable`, `device_recovered` |
| `performance` | it answers, but slowly or lossily | `sustained_high_latency`, `significant_packet_loss` |
| `service` | one service is unavailable | `tcp_check_failed`, `http_check_failed`, `service_unavailable_device_up`, `service_response_degradation` |
| `intermittent` | it alternates between working and not | `intermittent_connectivity` |
| `network` | several devices fail together | `multi_device_shared_outage`, `gateway_upstream_hypothesis` |

Consequences that are deliberate:

- Latency **and** packet loss on one device are one `performance` incident.
- TCP **and** HTTP failures on one device are one `service` incident.
- A full outage does **not** also open a `performance` incident: packet loss during an
  outage is a symptom of the outage, so the performance rules stand down while the
  reachability condition is active.
- A device that recovers and later fails again does **not** get a second incident. The
  same row is reopened.

## Lifecycle

```
        ┌──────────────────────────────┐
        │                              │
        ▼                              │
      OPEN ──────────▶ INVESTIGATING ──┤
        │                   │          │
        │                   ▼          │
        └───────────────▶ RESOLVED ────┘
                            │
                            ▼
                        REOPENED
```

Allowed transitions (enforced by `INCIDENT_TRANSITIONS`, not by convention):

| From | To |
| --- | --- |
| `open` | `investigating`, `resolved` |
| `investigating` | `open`, `resolved` |
| `resolved` | `reopened` only |
| `reopened` | `investigating`, `resolved` |

A refused transition returns **409** with the reason, for example:

```json
{ "detail": "cannot move an incident from resolved to open; allowed from resolved: ['reopened']" }
```

`resolved → open` is refused on purpose. Reopening is a distinct state so that
"this was closed, then it came back" stays visible instead of being overwritten.

Moving to `investigating` happens in two ways: a human `PATCH`, or an incident-scoped
investigation (`POST /diagnostics/investigate` with `incident_id`).

### Resolving

`POST /incidents/{id}/resolve` sets `resolved_at` and `resolution_notes`. Resolving an
already-resolved incident is a 409, not a silent no-op.

### Reopening

`POST /incidents/{id}/reopen` **requires a reason** (3–2000 characters):

```json
{ "reason": "Device dropped again four minutes after the power supply was replaced." }
```

Reopening clears `resolved_at` so the incident is live again. It does **not** overwrite
`resolution_notes`: the previous closure text stays, and the reason for reopening is
written to the incident's event trail together with the previous resolution timestamp.
A resolved incident therefore keeps both chapters of its history.

## Recovery and automatic resolution

An incident is closed automatically only when **all** of the following hold:

1. Its group's own condition is not open. Each group checks its own conditions — a
   `reachability` incident is closed on `device_unreachable`, a `service` incident on
   `tcp_check_failed` / `http_check_failed`, and so on.
2. The device is producing **successful measurements again** (`successes > 0` for the
   probe type that group depends on).
3. The device was **in scope** for the investigation that is running.

Point 2 is the important one: **silence is not recovery**. A device whose monitoring was
deleted, disabled or broken produces no failures either. Closing its incident on that
basis would hide an outage behind a configuration change, so the incident stays open until
a human resolves it. The automatic resolution note records the fact:

```
[automatic] No active evidence in the investigation at 2026-01-01T12:00:00+00:00:
the reachability condition is closed and 1 device(s) are producing successful checks again.
```

Point 3 prevents a scoped investigation from closing an unrelated incident it never
looked at. A device-scoped run cannot resolve network-scoped incidents at all: judging a
multi-device event needs the whole inventory.

## Severity

`info`, `low`, `medium`, `high`, `critical`.

Incident severity **escalates automatically but never downgrades automatically**. If a
human raised it — or a later observation justified a higher value — an automatic
downgrade would silently undo that judgement. Downgrading is a deliberate human act.

This scale is separate from the event `Severity` (`info`/`warning`/`critical`): an event
describes one observation, an incident aggregates evidence and needs finer triage.

## Data model

| Table | Purpose |
| --- | --- |
| `incidents` | one row per condition; unique `group_key` |
| `incident_devices` | which devices the incident concerns |
| `incident_events` | links to the monitoring events that contributed |
| `diagnostic_findings` | findings attached to the incident (see [`diagnostics.md`](diagnostics.md)) |

`incident_events` is a link table, not a copy: the events stay in `events` as the
immutable record.

### Device deletion and evidence preservation

- `incidents.device_id` and `diagnostic_findings.device_id` use `ON DELETE SET NULL`.
- Both carry a `device_label` snapshot of the device name at detection time.

Deleting a device therefore clears the reference but **not** the record: the incident
still says "hallway-cam was unreachable from 12:04 to 12:19". A test asserts exactly this.

## Audit trail

Every lifecycle change emits an event on the incident's trail:

| Action | Event type | Notable details |
| --- | --- | --- |
| opened | `INCIDENT_OPENED` | `rule_id`, `group_key`, `evidence_strength`, `statement_type`, `observation_count` |
| reopened (automatic) | `INCIDENT_OPENED` | `reopened: true`, `previous_resolution_at`, `previous_resolution_notes` |
| resolved | `INCIDENT_RESOLVED` | `automatic`, `resolution_notes` |
| status change | `INCIDENT_OPENED` | `previous_status`, `status`, `notes` |

`investigation_count` counts how many investigations attached evidence to the incident.
It is incremented once per investigation, not once per finding.

## Known limitations

- **Grouping is by condition class, not by cause.** Two unrelated device faults that both
  look like "unreachable" produce two incidents (different device scope), but a single
  device with two genuinely independent problems shares one `service` incident.
- **No incident merging or splitting.** An incident that turns out to be two problems is
  resolved and two new ones open.
- **Recurrence keeps one row.** A device with a weekly outage has one incident with a
  long history rather than 52 incidents. Counting recurrences means counting reopen
  events.
- **Automatic resolution depends on ongoing monitoring.** If monitoring is switched off,
  incidents stay open by design.
- **No notification or escalation policy.** Phase 4 records state; it does not page
  anyone.
