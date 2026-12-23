import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { RotateCw, Search } from "lucide-react";

import {
  Badge,
  Card,
  CardHeader,
  ErrorState,
  Skeleton,
  deviceStatusTone,
  statusDotClass,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import type { DeviceKind, DeviceStatus } from "@/types/api";

const KIND_OPTIONS: Array<{ value: DeviceKind | ""; label: string }> = [
  { value: "", label: "All types" },
  { value: "router", label: "Router" },
  { value: "computer", label: "Computer" },
  { value: "phone", label: "Phone" },
  { value: "smart_speaker", label: "Smart speaker" },
  { value: "printer", label: "Printer" },
  { value: "media", label: "Media" },
  { value: "iot", label: "IoT" },
  { value: "unknown", label: "Unknown" },
];

const STATUS_OPTIONS: Array<{ value: DeviceStatus | ""; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "online", label: "Online" },
  { value: "unreachable", label: "Unreachable" },
  { value: "offline", label: "Offline" },
  { value: "unknown", label: "Unknown" },
];

const KIND_LABELS: Record<DeviceKind, string> = {
  router: "Router",
  computer: "Computer",
  phone: "Phone",
  smart_speaker: "Smart speaker",
  printer: "Printer",
  media: "Media",
  iot: "IoT",
  unknown: "Unknown",
};

export default function DevicesPage() {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<DeviceStatus | "">("");
  const [kind, setKind] = useState<DeviceKind | "">("");

  const state = useApi(
    () => api.devices({ status: status || undefined, kind: kind || undefined }),
    [status, kind],
    { refreshIntervalMs: 60_000 },
  );

  const filtered = useMemo(() => {
    const items = state.data?.items ?? [];
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (device) =>
        device.display_name.toLowerCase().includes(q) ||
        (device.ip_address ?? "").toLowerCase().includes(q) ||
        (device.mac_address ?? "").toLowerCase().includes(q) ||
        (device.hostname ?? "").toLowerCase().includes(q) ||
        (device.vendor ?? "").toLowerCase().includes(q),
    );
  }, [state.data, query]);

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Device inventory"
          subtitle={`${state.data ? state.data.total.toLocaleString() : "…"} device(s) · identity is MAC-first; the same address moving between IPs stays one device`}
          actions={
            <button type="button" className="btn-ghost text-xs" onClick={state.refetch}>
              <RotateCw className="h-3.5 w-3.5" />
              Refresh
            </button>
          }
        />

        {/* Filters */}
        <div className="flex flex-col gap-3 border-b border-white/5 px-5 py-4 md:flex-row md:items-center">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-mist-500" />
            <input
              type="search"
              className="input-dark pl-9"
              placeholder="Search name, IP, MAC, hostname or vendor…"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              aria-label="Search devices"
            />
          </div>
          <select
            className="input-dark md:w-44"
            value={status}
            onChange={(event) => setStatus(event.target.value as DeviceStatus | "")}
            aria-label="Filter by status"
          >
            {STATUS_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
          <select
            className="input-dark md:w-44"
            value={kind}
            onChange={(event) => setKind(event.target.value as DeviceKind | "")}
            aria-label="Filter by device type"
          >
            {KIND_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        {/* Table */}
        {state.loading ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 8 }).map((_, index) => (
              <Skeleton key={index} className="h-11 w-full" />
            ))}
          </div>
        ) : state.error ? (
          <ErrorState error={state.error} onRetry={state.refetch} />
        ) : filtered.length === 0 ? (
          <div className="px-5 py-14 text-center">
            <p className="text-sm text-mist-300">
              {query || status || kind ? "No devices match the current filters." : "No devices in inventory."}
            </p>
            {!query && !status && !kind ? (
              <p className="mt-1 text-xs text-mist-500">
                Run a discovery scan from the Discovery page to populate the inventory.
              </p>
            ) : null}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/5 text-[11px] uppercase tracking-wider text-mist-500">
                  <th className="px-5 py-3 font-medium">Device</th>
                  <th className="px-4 py-3 font-medium">IP address</th>
                  <th className="px-4 py-3 font-medium">MAC address</th>
                  <th className="px-4 py-3 font-medium">Type</th>
                  <th className="px-4 py-3 font-medium">Status</th>
                  <th className="px-4 py-3 font-medium">Last seen</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((device) => (
                  <tr
                    key={device.id}
                    className="group border-b border-white/5 transition-colors last:border-0 hover:bg-white/[0.03]"
                  >
                    <td className="px-5 py-3">
                      <Link
                        to={`/devices/${device.id}`}
                        className="flex items-center gap-2.5 font-medium text-mist-100 transition-colors group-hover:text-brand-200"
                      >
                        <span className={statusDotClass(deviceStatusTone(device.status))} />
                        <span className="truncate">{device.display_name}</span>
                        {device.is_gateway ? (
                          <Badge tone="brand" className="px-2 py-0 text-[10px]">
                            gateway
                          </Badge>
                        ) : null}
                      </Link>
                      {device.hostname && device.hostname !== device.display_name ? (
                        <p className="pl-[18px] text-[11px] text-mist-500">{device.hostname}</p>
                      ) : null}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-mist-300">
                      {device.ip_address ?? "—"}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-mist-400">
                      {device.mac_address ?? "—"}
                    </td>
                    <td className="px-4 py-3 text-xs text-mist-300">{KIND_LABELS[device.device_kind]}</td>
                    <td className="px-4 py-3">
                      <Badge tone={deviceStatusTone(device.status)}>{device.status}</Badge>
                    </td>
                    <td className="px-4 py-3 text-xs text-mist-400">{timeAgo(device.last_seen)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
