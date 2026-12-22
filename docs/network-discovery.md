# Network discovery

How NetGuard turns "something is on the network" into durable inventory, and what it
deliberately refuses to do.

## Safety model

Discovery is the only part of NetGuard that touches a network, so it is the most
restricted. Three rules:

1. **Off by default.** `DISCOVERY_MODE` defaults to `disabled` and `NETWORK_CIDR` is
   empty. With that configuration nothing is scanned and `POST /discovery/scan` answers
   `409` with a reason.
2. **Authorisation is a setting, not a convention.** `live` mode refuses to run while
   `NETWORK_CIDR` is empty, and `NmapScanner` rejects non-private ranges and any range
   larger than `DISCOVERY_MAX_HOSTS`.
3. **Simulated data is labelled.** Fixture results carry `mode: "simulated"` on the scan
   report, `simulated: true` in the API response, and `"simulated": true` in every event's
   `details`. There is no code path where fixture data is stored without that marker.

Even in `live` mode the scanner is invoked with an argv list and `shell=False`; no
network-supplied string is ever interpolated into a command.

## Modes

| Mode | Network I/O | Source | Use |
| --- | --- | --- | --- |
| `disabled` | none | — | default; scan returns 409 |
| `simulated` | **none** | JSON fixture | developing and demonstrating the pipeline |
| `live` | ARP cache + `nmap -sn` | local network | real inventory, only on an authorised range |

`simulated` exists so the inventory, API and (later) dashboard can be built and tested
without pretending to know what is on someone's network. It reads a file. It cannot
discover anything.

## Layers

```
app/discovery/
├── models.py      DiscoveredHost, ScanReport  (pure dataclasses)
├── parsers.py     text → DiscoveredHost        (pure functions)
├── scanners.py    SimulatedScanner, ArpScanner, NmapScanner, LiveDiscoveryScanner
└── errors.py      DiscoveryError and friends

app/services/
├── inventory.py   apply_scan(): the only writer of `devices`
└── discovery.py   run_scan(): guard → scan → reconcile → events
```

The direction of dependency is one-way: `scanners` and `parsers` never import
`services`, and `inventory` never imports a scanner. That is what allows the parsers to
be tested against recorded fixtures with no mocking, and what will let a collector in
Phase 3 reuse the parsing and reconciliation code unchanged.

## Parsing

`parse_nmap_xml` and `parse_arp_table` are pure: text in, values out, no clocks and no
sockets.

Both are deliberately lossy in the safe direction — they drop things that are not
devices:

- **Nmap**: a `<host>` with `status state="down"` is not inventory. Nmap reports hosts it
  tried and failed to reach, and treating those as devices would invent inventory.
- **ARP**: multicast (`224.0.0.0/4`, `239.255.255.250`) and broadcast rows are cache
  noise, not devices. Windows `static` rows are the inferred group entries, not leases.
  An all-zero or malformed MAC is rejected, not stored.

MAC addresses are normalised to lower-case colon form (`aa:bb:cc:dd:ee:ff`) at the parser
boundary. The database enforces a 17-character check constraint, so a parser that passed
`AA-BB-CC-DD-EE-FF` through would fail at `INSERT` with an opaque error.

## Cross-scanner merge

ARP knows hardware addresses; Nmap knows hostnames and liveness. Neither is complete.
`merge_hosts` folds them together and answers "same physical host?" like this:

- both sides have a MAC → equal MACs means same host, different MACs means **different**
  hosts even on the same IP (DHCP reuse is real);
- otherwise → equal IPs.

Observations only refine: a scanner that knows less never blanks out what another found.

## Identity rules

`apply_scan` is the single writer of the `devices` table, so identity is decided in
exactly one place.

1. **Match by MAC.** The strongest identifier available without credentials.
2. **Match by IP, but only against a device with no MAC yet.** An IP alone is weak
   evidence, so it may *adopt* an anonymous row — never overwrite an identified one.

When a new device takes an address another device still claims, the previous holder is
detached (`ip_address = NULL`) and a `DEVICE_ADDRESS_CHANGED` event records the move.
Otherwise two rows would claim one address and every later diagnostic would be ambiguous.

Classification is a judgement, not an observation: an inferred `device_kind` never
overwrites a kind that is already known.

## Disappearance

A device that was online before a scan and absent from it is marked `offline` and emits
`DEVICE_DISAPPEARED`.

The event states its own weakness:

```json
{
  "confidence": "medium",
  "limitation": "A device can be missed by a scan while still running (firewall, power saving, ICMP suppression)."
}
```

This is the same distinction the whole project is built around: *absence of evidence* is
not *evidence of absence*. A device marked `offline` because a scan missed it is a
**hypothesis with medium confidence**, not a measurement. Phase 3 replaces scan-based
absence with continuous monitoring, and Phase 4 is what turns the two signals into an
actual conclusion.

Rows that were never observed (`last_seen is NULL`) are never marked disappeared — they
have nothing to disappear from.

## Events emitted

| Event | When | Severity |
| --- | --- | --- |
| `SCAN_STARTED` | before a scan runs | info |
| `SCAN_COMPLETED` | scan succeeded, with counts and duration | info |
| `SCAN_FAILED` | scanner raised (committed even though the request failed) | critical |
| `DEVICE_DISCOVERED` | device first seen | info |
| `DEVICE_SEEN_AGAIN` | new detail learned (hostname, MAC, vendor) | info |
| `DEVICE_ONLINE` | device recovers from a non-online state | info |
| `DEVICE_DISAPPEARED` | previously online, absent from this scan | warning |
| `DEVICE_ADDRESS_CHANGED` | an address moved to a different device | warning |

A rescan that changes nothing emits no events. A timeline that repeats itself on every
poll is noise, and noise is what hides the signal this project exists to surface.

## Adding a scanner

1. Produce `DiscoveredHost` values; set `source` to an `ObservationSource` member.
2. Implement `scan() -> ScanReport` and give the class a `mode` attribute.
3. Return observations, not conclusions: no status, no classification beyond
   `inferred_kind`.
4. Raise `ScanFailedError` for operational failures and `DiscoveryParseError` for
   unparsable output, so the API can distinguish `502` from `200`.
5. Add a fixture and a parser test. A scanner without a recorded fixture is untestable.

`merge_hosts` and `apply_scan` need no changes for a new scanner.

## Testing

All discovery tests are hermetic:

- `tests/fixtures/nmap_sample.xml` — synthetic Nmap output, including a `down` host, a
  host with no MAC, and a closed port;
- `tests/fixtures/arp_windows_sample.txt` — synthetic Windows ARP output with multicast,
  broadcast and `invalid` rows to be filtered;
- `backend/fixtures/simulated_scan.json` — the six invented hosts used in `simulated`
  mode.

No test starts `nmap`, reads the real ARP cache, or opens a socket.
