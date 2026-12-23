import { useState } from "react";
import { Link } from "react-router-dom";
import { FlaskConical, RefreshCw, ScanSearch } from "lucide-react";

import {
  Badge,
  Card,
  CardHeader,
  EmptyState,
  ErrorState,
  Skeleton,
  Spinner,
  statusDotClass,
  deviceStatusTone,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatNumber, timeAgo } from "@/lib/format";
import type { DeviceKind, DeviceStatus } from "@/types/api";

const KIND_LABELS: Record<string, string> = {
  router: "Router",
  computer: "Computer",
  phone: "Phone",
  smart_speaker: "Smart speaker",
  printer: "Printer",
  media: "Media",
  iot: "IoT",
  unknown: "Unknown",
};

export default function DiscoveryPage() {
  const statusState = useApi(() => api.discoveryStatus(), [], { refreshIntervalMs: 30_000 });
  const devicesState = useApi(() => api.devices({ limit: 200 }), [], {
    refreshIntervalMs: 30_000,
  });
  const [scanning, setScanning] = useState(false);
  const [scanError, setScanError] = useState<Error | null>(null);
  const [lastScan, setLastScan] = useState<{
    finishedAt: string;
    hostsFound: number;
    durationMs: number;
  } | null>(null);

  const status = statusState.data;

  const runScan = () => {
    setScanning(true);
    setScanError(null);
    api
      .runScan()
      .then(() => {
        setLastScan({
          finishedAt: new Date().toISOString(),
          hostsFound: 0,
          durationMs: 0,
        });
        devicesState.refetch();
        statusState.refetch();
      })
      .catch((err: unknown) => {
        setScanError(err instanceof Error ? err : new Error(String(err)));
      })
      .finally(() => setScanning(false));
  };

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Network discovery"
          subtitle="Synchronous scan of the configured network range — results land directly in the device inventory"
          actions={
            <button type="button" className="btn-primary text-xs" onClick={runScan} disabled={scanning}>
              {scanning ? <Spinner className="h-3.5 w-3.5" /> : <ScanSearch className="h-3.5 w-3.5" />}
              {scanning ? "Scanning…" : "Run scan"}
            </button>
          }
        />

        {statusState.loading ? (
          <div className="grid gap-4 p-5 sm:grid-cols-2 lg:grid-cols-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-16 w-full" />
            ))}
          </div>
        ) : statusState.error ? (
          <ErrorState error={statusState.error} onRetry={statusState.refetch} />
        ) : status ? (
          <div className="grid gap-4 p-5 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
              <p className="text-[11px] uppercase tracking-wider text-mist-500">Mode</p>
              <div className="mt-1.5 flex items-center gap-2">
                <span className="text-sm font-medium text-mist-100">{status.mode}</span>
                {status.simulated ? (
                  <Badge tone="violet">
                    <FlaskConical className="h-3 w-3" />
                    simulated
                  </Badge>
                ) : null}
              </div>
              <p className="mt-1 text-[11px] text-mist-500">
                {status.simulated
                  ? `Fixture: ${status.fixture ?? "none"} — no live LAN traffic is generated`
                  : "Live scanner active"}
              </p>
            </div>
            <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
              <p className="text-[11px] uppercase tracking-wider text-mist-500">Network range</p>
              <p className="mt-1.5 font-mono text-sm text-mist-100">
                {status.network_cidr ?? "not configured"}
              </p>
              <p className="mt-1 text-[11px] text-mist-500">
                Set NETWORK_CIDR in backend/.env to scan a real LAN
              </p>
            </div>
            <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
              <p className="text-[11px] uppercase tracking-wider text-mist-500">Last scan</p>
              <p className="mt-1.5 text-sm font-medium text-mist-100">
                {status.last_scan_at ? timeAgo(status.last_scan_at) : "never"}
              </p>
              {status.last_scan_details && status.last_scan_details.mode ? (
                <p className="mt-1 text-[11px] text-mist-500">
                  mode {String(status.last_scan_details.mode)} ·{" "}
                  {String(status.last_scan_details.hosts_found ?? "—")} host(s)
                </p>
              ) : null}
            </div>
            <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
              <p className="text-[11px] uppercase tracking-wider text-mist-500">Status</p>
              <p className="mt-1.5 text-sm font-medium text-mist-100">
                {status.blocker ? "blocked" : "ready"}
              </p>
              <p className="mt-1 text-[11px] leading-relaxed text-mist-500">
                {status.blocker ?? "All discovery scanners can run."}
              </p>
            </div>
          </div>
        ) : null}

        {scanError ? (
          <div className="mx-5 mb-5 rounded-xl border border-red-400/25 bg-red-400/10 px-4 py-3">
            <p className="text-xs font-medium text-red-200">Scan failed</p>
            <p className="mt-1 text-xs text-red-300/80">{scanError.message}</p>
          </div>
        ) : null}
        {lastScan ? (
          <div className="mx-5 mb-5 flex items-center gap-2 rounded-xl border border-emerald-400/20 bg-emerald-400/5 px-4 py-3 text-xs text-emerald-300">
            <RefreshCw className="h-3.5 w-3.5" />
            Scan completed — inventory and scan details refreshed.
          </div>
        ) : null}
      </Card>

      <Card>
        <CardHeader
          title="Discovered hosts"
          subtitle={`${devicesState.data ? formatNumber(devicesState.data.total) : "…"} host(s) in inventory — identity is MAC-first`}
          actions={
            <Link to="/devices" className="text-xs text-brand-300 hover:underline">
              Open full inventory
            </Link>
          }
        />
        {devicesState.loading ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 6 }).map((_, i) => (
              <Skeleton key={i} className="h-10 w-full" />
            ))}
          </div>
        ) : devicesState.error ? (
          <ErrorState error={devicesState.error} onRetry={devicesState.refetch} />
        ) : devicesState.data && devicesState.data.items.length === 0 ? (
          <EmptyState
            title="No hosts discovered yet"
            hint="Run a scan to populate the inventory. In simulated mode the fixture hosts are written to the database."
          />
        ) : devicesState.data ? (
          <HostList hosts={hostRows(devicesState.data.items)} />
        ) : null}
      </Card>
    </div>
  );
}

interface HostRow {
  key: string;
  ip: string;
  mac: string | null;
  name: string;
  kind: DeviceKind;
  status: DeviceStatus;
  lastSeen: string | null;
  isGateway: boolean;
  deviceUrl: string;
}

function hostRows(
  devices: Array<{
    id: string;
    display_name: string;
    mac_address: string | null;
    ip_address: string | null;
    device_kind: DeviceKind;
    status: DeviceStatus;
    last_seen: string | null;
    is_gateway: boolean;
  }>,
): HostRow[] {
  return devices.map((device) => ({
    key: device.id,
    ip: device.ip_address ?? "no IP",
    mac: device.mac_address,
    name: device.display_name,
    kind: device.device_kind,
    status: device.status,
    lastSeen: device.last_seen,
    isGateway: device.is_gateway,
    deviceUrl: `/devices/${device.id}`,
  }));
}

function HostList({ hosts }: { hosts: HostRow[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[680px] text-left text-sm">
        <thead>
          <tr className="border-b border-white/5 text-[11px] uppercase tracking-wider text-mist-500">
            <th className="px-5 py-3 font-medium">Host</th>
            <th className="px-4 py-3 font-medium">IP</th>
            <th className="px-4 py-3 font-medium">MAC</th>
            <th className="px-4 py-3 font-medium">Type</th>
            <th className="px-4 py-3 font-medium">Status</th>
            <th className="px-4 py-3 font-medium">Last seen</th>
          </tr>
        </thead>
        <tbody>
          {hosts.map((host) => (
            <tr
              key={host.key}
              className="border-b border-white/5 transition-colors last:border-0 hover:bg-white/[0.03]"
            >
              <td className="px-5 py-3">
                <Link
                  to={host.deviceUrl ?? "/devices"}
                  className="font-medium text-mist-100 hover:text-brand-200"
                >
                  {host.name}
                </Link>
                {host.isGateway ? (
                  <Badge tone="brand" className="ml-2 px-2 py-0 text-[10px]">
                    gateway
                  </Badge>
                ) : null}
              </td>
              <td className="px-4 py-3 font-mono text-xs text-mist-300">{host.ip}</td>
              <td className="px-4 py-3 font-mono text-xs text-mist-400">{host.mac ?? "—"}</td>
              <td className="px-4 py-3 text-xs text-mist-300">
                {KIND_LABELS[host.kind] ?? host.kind}
              </td>
              <td className="px-4 py-3">
                <span className="flex items-center gap-2 text-xs capitalize text-mist-300">
                  <span className={statusDotClass(deviceStatusTone(host.status))} />
                  {host.status}
                </span>
              </td>
              <td className="px-4 py-3 text-xs text-mist-400">{timeAgo(host.lastSeen)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
