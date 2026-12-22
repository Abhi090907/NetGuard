# Security model

NetGuard observes a network and, eventually, performs a small number of approved
remediation actions. Both capabilities are dangerous if unbounded. This document states
the bounds.

## 1. Scope: what may be observed

Discovery refuses to run in `live` mode unless `NETWORK_CIDR` is set to a **private**
range (RFC1918). Public ranges are rejected at configuration validation time, so a typo
cannot turn the scanner outward, and a range larger than `DISCOVERY_MAX_HOSTS` is refused
before the scan starts.

`DISCOVERY_MODE=disabled` and an empty `NETWORK_CIDR` are the defaults. The application
logs the blocker at startup rather than silently scanning whatever it can reach — a
machine on a corporate LAN must not begin probing that LAN because a default was
permissive.

This is enforced in four places:

1. `Settings._validate_cidr` rejects public and malformed ranges.
2. `Settings.discovery_blocker` is non-null when discovery is disabled or when `live` mode
   has no CIDR.
3. `build_scanner` raises `DiscoveryDisabledError` instead of returning a scanner, so
   there is no code path that scans while unauthorised.
4. `POST /discovery/scan` returns `409 Conflict` with the reason, and scanners run with an
   argv list (`shell=False`), so no interpolated string reaches a shell.

`simulated` mode exists so the pipeline can be exercised without any observation at all:
it reads a JSON fixture and performs zero network I/O. Its results are marked
`simulated: true` in the API response and in every stored event.

### Monitoring has its own gates

Monitoring sends packets, so it cannot inherit discovery's rules by accident. It repeats
them, and adds two that only make sense for active probes:

1. `Settings.monitoring_blocker` is non-null when monitoring is disabled, or when `live`
   mode has no authorised CIDR.
2. `build_probes` raises `MonitoringDisabledError` rather than returning probes, so no code
   path probes while unauthorised.
3. Every real probe **re-checks the target address** against `NETWORK_CIDR` before acting
   and raises `UnauthorisedTargetError` otherwise. Configuration is validated on write, but
   a direct database edit must not be able to aim a probe at `8.8.8.8`.
4. **Hostnames are refused** in live mode: a DNS answer can point outside the authorised
   range, so only IP literals are accepted for HTTP targets.
5. **HTTP probes ignore proxy environment variables and refuse redirects.** A corporate
   proxy would send monitoring traffic off-host, and a redirect could point anywhere.
6. **The API cannot inject results into live monitoring.** `POST /monitoring/cycle` with a
   `simulate` body returns `409` unless the mode is `simulated`, so live evidence can never
   be fabricated through the interface.

`simulated` monitoring performs no network I/O at all: the module imports no transport, and
a test asserts that against its source. There is no fallback from simulated to real.

Monitoring never writes to the `devices` table, so a probe — or a bug in one — cannot alter
the record of what discovery observed.

## 2. Network surface

- Development services bind `127.0.0.1`, never `0.0.0.0`.
- PostgreSQL will not publish a port to the LAN in the Compose stack; it is reachable only
  on the private service network.
- CORS is an explicit allowlist of browser origins, not `*`.

## 3. Secrets

| Secret | Storage | Never |
| --- | --- | --- |
| `APP_SECRET` | `.env` (git-ignored) | committed, logged |
| `DATABASE_URL` password | `.env` | logged — `database_url_safe` masks it |
| Home Assistant token | `.env` | logged, sent to a browser |
| Router / SNMP credentials | `.env`, read-only where possible | reused with admin rights |

`alembic.ini` deliberately contains no URL; migrations resolve it from application
settings at runtime so credentials never enter version control.

Production refuses to start with the placeholder development secret
(`Settings._guard_production_secrets`).

## 4. Action safety (future phases)

### Phase 4: diagnostics are advisory

Phase 4 performs **no** actions. It reads stored evidence and writes records about what it
found:

- no probes, scans or HTTP requests are issued by an investigation;
- no router, switch or device configuration is read or written;
- no credential is read, stored or referenced by an incident or finding;
- no remediation is ever attempted, so nothing can be rolled back because nothing is done.

The only writes are `diagnostic_reports`, `diagnostic_findings`, `finding_evidence`,
`incidents` and the incident lifecycle events. Incident values are never empty: a finding
either cites evidence or is not created at all (`Finding` rejects an evidence-free claim),
which prevents an incident from being opened on a hunch.

Every automated action in a later phase must satisfy **all** of:

- present on a static allowlist (no dynamic command construction);
- require explicit approval for anything that changes state;
- target a device the operator has marked approved (`devices.is_user_approved`);
- have a defined rollback or documented absence of one;
- have a verifiable success condition, checked after execution.

Out of scope permanently: arbitrary shell execution, disabling security software,
modifying firewall/DNS/VPN configuration, and router reboots.

## 5. Audit

Every action and every refused action is recorded with actor, target, timestamp, policy
reference, and outcome. The audit log is append-only.

Phase 4 adds two audit surfaces:

- **Incident trail.** Every open, reopen, resolve and status change writes an
  `INCIDENT_OPENED` / `INCIDENT_RESOLVED` event with the rule that caused it, the previous
  status and any human notes. Automatic resolutions are marked `automatic: true` so they
  are distinguishable from human decisions.
- **Reports.** A report is immutable after creation, records the rules version and the
  exact thresholds used, and can be replayed. A bad diagnosis can therefore be examined
  and reproduced instead of argued about.

Refused lifecycle transitions are logged (with the incident id and the reason) and return
`409`; they do not partially apply.

## 6. Threat model (current scope)

| Threat | Mitigation |
| --- | --- |
| Scanner aimed at the wrong network | private-CIDR validation, discovery disabled by default |
| Probe aimed at the wrong network | monitoring disabled by default, CIDR re-checked at every probe, hostnames refused |
| Monitoring makes the network worse | bounded timeouts, sequential probes, configurable interval floor, no packet flooding |
| Fabricated "evidence" in a live deployment | simulation overrides rejected outside simulated mode; `simulated` flag stored on every row |
| Secret leaked through logs | masking, structured logging, no secrets in `extra` |
| Secret leaked through Git | `.gitignore` covers `.env`, keys, databases |
| Malicious device on the LAN | it is observed, never trusted; kind is inferred, never asserted |
| Compromised dashboard | dashboard holds no privileged logic; API enforces policy |
| Database exposed to LAN | not published in Compose; loopback-only binding |
| A failed probe read as "the device is offline" | a probe failure yields a `hypothesis` with named alternatives; only measurements are `observed_fact` |
| A monitor error read as a device failure | `ProbeStatus.ERROR` excluded from every count; error-only evidence yields an `unknown` finding |
| Diagnostics used as a scanning primitive | investigations read stored rows only, inside one window; no probes, no external targets, no router access |
| Evidence destroyed by retention or device deletion | evidence references use `ON DELETE SET NULL` with value/label snapshots, so the trail survives |
| Credentials leaking into incident records | incidents and findings store measurements and identifiers only; no credential is read on that path |
| A diagnosis quietly closing an unrelated incident | automatic resolution only touches incidents inside the investigation's scope; a scoped run never resolves network incidents |

## 7. Not yet implemented

Authentication and authorisation (Phase 7), rate limiting, TLS termination (Caddy,
deferred), API keys, and per-user approval workflow. Until authentication exists, **do not
expose the API beyond loopback.**
