# Security model

NetGuard observes a network and, eventually, performs a small number of approved
remediation actions. Both capabilities are dangerous if unbounded. This document states
the bounds.

## 1. Scope: what may be observed

Discovery refuses to run unless `NETWORK_CIDR` is set to a **private** range
(`RFC1918`). Public ranges are rejected at configuration validation time, so a typo
cannot turn the scanner outward.

`DISCOVERY_ENABLED=false` and an empty `NETWORK_CIDR` are the defaults. The application
logs a warning at startup rather than silently scanning whatever it can reach — a machine
on a corporate LAN must not begin probing that LAN because a default was permissive.

This is enforced in three places:

1. `Settings._validate_cidr` rejects public and malformed ranges.
2. `Settings.discovery_ready` is false when no CIDR is configured.
3. Discovery endpoints will return `409 Conflict` when `discovery_ready` is false
   (Phase 2).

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

## 4. Action safety (Phase 4+)

Every automated action must satisfy **all** of:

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

## 6. Threat model (current scope)

| Threat | Mitigation |
| --- | --- |
| Scanner aimed at the wrong network | private-CIDR validation, discovery disabled by default |
| Secret leaked through logs | masking, structured logging, no secrets in `extra` |
| Secret leaked through Git | `.gitignore` covers `.env`, keys, databases |
| Malicious device on the LAN | it is observed, never trusted; kind is inferred, never asserted |
| Compromised dashboard | dashboard holds no privileged logic; API enforces policy |
| Database exposed to LAN | not published in Compose; loopback-only binding |

## 7. Not yet implemented

Authentication and authorisation (Phase 7), rate limiting, TLS termination (Caddy,
deferred), API keys, and per-user approval workflow. Until authentication exists, **do not
expose the API beyond loopback.**
