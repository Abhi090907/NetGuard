import { useEffect, useMemo, useRef, useState } from "react";
import { FlaskConical, RefreshCw } from "lucide-react";

import {
  Badge,
  Card,
  CardHeader,
  EmptyState,
  ErrorState,
  Skeleton,
  Spinner,
} from "@/components/ui/primitives";
import { TimeSeriesChart, type ChartPoint } from "@/components/ui/charts";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatDateTime, formatNumber } from "@/lib/format";
import type { MetricRead, MetricType, ProbeStatus } from "@/types/api";

const METRIC_TYPES: Array<{ value: MetricType; label: string; color: string; unit: string }> = [
  { value: "ping_latency_ms", label: "Ping latency (ms)", color: "#818cf8", unit: "ms" },
  { value: "ping_packet_loss_pct", label: "Packet loss (%)", color: "#f59e0b", unit: "%" },
  { value: "tcp_connect_ms", label: "TCP connect (ms)", color: "#22d3ee", unit: "ms" },
  { value: "http_response_ms", label: "HTTP response (ms)", color: "#a78bfa", unit: "ms" },
];

const RANGES: Array<{ label: string; seconds: number | null }> = [
  { label: "1 hour", seconds: 3600 },
  { label: "6 hours", seconds: 21600 },
  { label: "24 hours", seconds: 86400 },
  { label: "7 days", seconds: 604800 },
  { label: "All", seconds: null },
];

const PROBE_STATUS_TONE: Record<ProbeStatus, string> = {
  success: "bg-emerald-400",
  failure: "bg-red-400",
  timeout: "bg-amber-400",
  error: "bg-slate-400",
};

const DEVICE_PALETTE = [
  "#818cf8",
  "#22d3ee",
  "#a78bfa",
  "#34d399",
  "#f472b6",
  "#fbbf24",
  "#60a5fa",
  "#4ade80",
];

export default function MetricsPage() {
  const devicesState = useApi(() => api.devices({ limit: 200 }), [], {
    refreshIntervalMs: 120_000,
  });
  const statusState = useApi(() => api.monitoringStatus(), [], { refreshIntervalMs: 120_000 });

  const [metricType, setMetricType] = useState<MetricType>("ping_latency_ms");
  const [rangeIndex, setRangeIndex] = useState(1);
  const [deviceIds, setDeviceIds] = useState<string[]>([]);
  const [querying, setQuerying] = useState(true);
  const [metrics, setMetrics] = useState<MetricRead[] | null>(null);
  const [queryError, setQueryError] = useState<Error | null>(null);
  const requestSeq = useRef(0);

  const metricMeta = METRIC_TYPES.find((m) => m.value === metricType) ?? METRIC_TYPES[0];
  const range = RANGES[rangeIndex];

  const since = useMemo(() => {
    if (range.seconds === null) return undefined;
    return new Date(Date.now() - range.seconds * 1000).toISOString();
  }, [range.seconds]);

  // Default the selection to the first few devices once they are known.
  useEffect(() => {
    if (devicesState.data && deviceIds.length === 0) {
      setDeviceIds(devicesState.data.items.slice(0, 6).map((d) => d.id));
    }
  }, [devicesState.data, deviceIds.length]);

  const runQuery = (
    ids: string[],
    type: MetricType,
    sinceIso: string | undefined,
  ) => {
    if (ids.length === 0) return;
    const seq = ++requestSeq.current;
    setQuerying(true);
    setQueryError(null);
    Promise.all(
      ids.map((id) =>
        api.deviceMetrics(id, { metric_type: type, since: sinceIso, limit: 1000 }).catch(() => null),
      ),
    )
      .then((pages) => {
        if (seq !== requestSeq.current) return;
        const all: MetricRead[] = [];
        for (const page of pages) if (page) all.push(...page.items);
        all.sort((a, b) => a.recorded_at.localeCompare(b.recorded_at));
        setMetrics(all);
      })
      .catch((err: unknown) => {
        if (seq !== requestSeq.current) return;
        setQueryError(err instanceof Error ? err : new Error(String(err)));
      })
      .finally(() => {
        if (seq === requestSeq.current) setQuerying(false);
      });
  };

  // Query automatically whenever the query shape changes (after devices load).
  useEffect(() => {
    if (deviceIds.length > 0) runQuery(deviceIds, metricType, since);
  }, [deviceIds, metricType, since]);

  const seriesByDevice = useMemo(() => {
    const byDevice = new Map<string, Array<{ recorded_at: string; value: number }>>();
    for (const metric of metrics ?? []) {
      const list = byDevice.get(metric.device_id);
      if (list) list.push({ recorded_at: metric.recorded_at, value: metric.value });
      else byDevice.set(metric.device_id, [{ recorded_at: metric.recorded_at, value: metric.value }]);
    }
    return deviceIds.map((id, index) => ({
      deviceId: id,
      deviceLabel:
        devicesState.data?.items.find((d) => d.id === id)?.display_name ?? id.slice(0, 8),
      color: DEVICE_PALETTE[index % DEVICE_PALETTE.length],
      points: byDevice.get(id) ?? [],
    }));
  }, [metrics, deviceIds, devicesState.data]);

  const mergedData = useMemo<ChartPoint[]>(() => {
    const byTime = new Map<string, ChartPoint>();
    for (const series of seriesByDevice) {
      for (const point of series.points) {
        const row = byTime.get(point.recorded_at) ?? { time: point.recorded_at };
        row[series.deviceId] = point.value;
        byTime.set(point.recorded_at, row);
      }
    }
    return Array.from(byTime.values()).sort((a, b) => String(a.time).localeCompare(String(b.time)));
  }, [seriesByDevice]);

  const seriesDef = seriesByDevice.map((s) => ({
    key: s.deviceId,
    name: s.deviceLabel,
    color: s.color,
  }));

  const formatValue = (value: number) =>
    metricMeta.unit === "%"
      ? `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })}%`
      : `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })} ms`;

  const deviceLabelById = useMemo(() => {
    const map = new Map<string, string>();
    for (const device of devicesState.data?.items ?? []) map.set(device.id, device.display_name);
    return map;
  }, [devicesState.data]);

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Metric explorer"
          subtitle="Query stored probe measurements per device — raw data from the metrics store, no aggregation magic"
          actions={
            <button
              type="button"
              className="btn-primary text-xs"
              onClick={() => runQuery(deviceIds, metricType, since)}
              disabled={querying || deviceIds.length === 0}
            >
              {querying ? <Spinner className="h-3.5 w-3.5" /> : <RefreshCw className="h-3.5 w-3.5" />}
              Re-query
            </button>
          }
        />
        <div className="flex flex-col gap-4 px-5 py-4 lg:flex-row lg:items-end">
          <div>
            <label
              htmlFor="metric-type"
              className="mb-1.5 block text-[11px] uppercase tracking-wider text-mist-500"
            >
              Metric
            </label>
            <select
              id="metric-type"
              className="input-dark w-full lg:w-56"
              value={metricType}
              onChange={(event) => setMetricType(event.target.value as MetricType)}
            >
              {METRIC_TYPES.map((m) => (
                <option key={m.value} value={m.value}>
                  {m.label}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label
              htmlFor="range"
              className="mb-1.5 block text-[11px] uppercase tracking-wider text-mist-500"
            >
              Time range
            </label>
            <select
              id="range"
              className="input-dark w-full lg:w-40"
              value={rangeIndex}
              onChange={(event) => setRangeIndex(Number(event.target.value))}
            >
              {RANGES.map((r, index) => (
                <option key={r.label} value={index}>
                  {r.label}
                </option>
              ))}
            </select>
          </div>
          <div className="flex-1">
            <p className="mb-1.5 text-[11px] uppercase tracking-wider text-mist-500">
              Devices ({deviceIds.length} selected)
            </p>
            <div className="flex flex-wrap gap-1.5">
              {(devicesState.data?.items ?? []).map((device) => {
                const selected = deviceIds.includes(device.id);
                return (
                  <button
                    key={device.id}
                    type="button"
                    onClick={() =>
                      setDeviceIds((current) =>
                        selected ? current.filter((id) => id !== device.id) : [...current, device.id],
                      )
                    }
                    aria-pressed={selected}
                    className={`rounded-full border px-3 py-1 text-xs transition-colors ${
                      selected
                        ? "border-indigo-400/50 bg-indigo-400/15 text-indigo-200"
                        : "border-white/10 bg-white/[0.03] text-mist-400 hover:border-white/25 hover:text-mist-200"
                    }`}
                  >
                    {device.display_name}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader
          title={metricMeta.label}
          subtitle={
            metrics
              ? `${formatNumber(metrics.length)} measurement(s) · ${
                  seriesByDevice.filter((s) => s.points.length > 0).length
                } device(s) with data`
              : "Loading measurements…"
          }
          actions={statusState.data?.simulated ? <Badge tone="violet">simulated data</Badge> : null}
        />
        {queryError ? (
          <ErrorState
            error={queryError}
            onRetry={() => runQuery(deviceIds, metricType, since)}
          />
        ) : querying && metrics === null ? (
          <div className="p-5">
            <Skeleton className="h-[280px] w-full" />
          </div>
        ) : mergedData.length === 0 ? (
          <EmptyState
            icon={FlaskConical}
            title="No measurements in this range"
            hint={
              statusState.data?.simulated
                ? "Run a monitoring cycle first — simulated probes write measurements exactly like live ones."
                : "Run a monitoring cycle in live mode to start collecting measurements."
            }
          />
        ) : (
          <div className="p-4">
            <TimeSeriesChart
              data={mergedData}
              series={seriesDef}
              height={300}
              formatValue={formatValue}
              yDomain={metricType === "ping_packet_loss_pct" ? [0, 100] : undefined}
            />
            <div className="mt-3 flex flex-wrap gap-3">
              {seriesByDevice.map((s) => (
                <span
                  key={s.deviceId}
                  className="flex items-center gap-1.5 text-[11px] text-mist-400"
                >
                  <span className="h-2 w-2 rounded-full" style={{ backgroundColor: s.color }} />
                  {s.deviceLabel}
                </span>
              ))}
            </div>
          </div>
        )}
      </Card>

      <Card>
        <CardHeader
          title="Measurements"
          subtitle="Newest first · latest 100 rows of the current query"
        />
        {querying && metrics === null ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 6 }).map((_, i) => (
              <Skeleton key={i} className="h-8 w-full" />
            ))}
          </div>
        ) : metrics && metrics.length > 0 ? (
          <div className="max-h-96 overflow-auto">
            <table className="w-full min-w-[720px] text-left text-sm">
              <thead className="sticky top-0 bg-ink-900/95 backdrop-blur">
                <tr className="border-b border-white/5 text-[11px] uppercase tracking-wider text-mist-500">
                  <th className="px-5 py-3 font-medium">Time</th>
                  <th className="px-4 py-3 font-medium">Device</th>
                  <th className="px-4 py-3 font-medium">Value</th>
                  <th className="px-4 py-3 font-medium">Probe</th>
                  <th className="px-4 py-3 font-medium">Source</th>
                </tr>
              </thead>
              <tbody>
                {[...metrics]
                  .reverse()
                  .slice(0, 100)
                  .map((metric) => (
                    <tr key={metric.id} className="border-b border-white/5 last:border-0">
                      <td className="px-5 py-2.5 font-mono text-xs text-mist-300">
                        {formatDateTime(metric.recorded_at)}
                      </td>
                      <td className="px-4 py-2.5 text-xs text-mist-200">
                        {deviceLabelById.get(metric.device_id) ?? metric.device_id.slice(0, 8)}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-xs text-mist-100">
                        {metric.value.toLocaleString(undefined, { maximumFractionDigits: 2 })}{" "}
                        {metric.unit}
                      </td>
                      <td className="px-4 py-2.5">
                        <span className="flex items-center gap-1.5 text-xs text-mist-400">
                          <span className={`dot ${PROBE_STATUS_TONE[metric.probe_status]}`} />
                          {metric.probe_status}
                        </span>
                      </td>
                      <td className="px-4 py-2.5 text-xs text-mist-400">{metric.source ?? "—"}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="px-5 py-10 text-center text-xs text-mist-500">Nothing to list yet.</div>
        )}
      </Card>
    </div>
  );
}
