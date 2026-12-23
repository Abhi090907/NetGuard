import { useMemo } from "react";
import { Link } from "react-router-dom";
import {
  Activity,
  AlertTriangle,
  Gauge,
  Server,
  ShieldAlert,
  TrendingDown,
  Waypoints,
} from "lucide-react";

import { EventsTable } from "@/components/domain";
import {
  Badge,
  Card,
  CardHeader,
  EmptyState,
  ErrorState,
  Skeleton,
  incidentStatusTone,
  deviceStatusTone,
} from "@/components/ui/primitives";
import { TimeSeriesChart, type ChartPoint } from "@/components/ui/charts";
import { StatCard } from "@/components/ui/StatCard";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatNumber, formatPercent, formatMs, timeAgo } from "@/lib/format";
import type { DeviceRead, DeviceStatus, EventType } from "@/types/api";

const FAILURE_EVENTS: ReadonlySet<EventType> = new Set([
  "DEVICE_UNREACHABLE",
  "TCP_CHECK_FAILED",
  "HTTP_CHECK_FAILED",
  "PACKET_LOSS_DETECTED",
  "HIGH_LATENCY",
]);

const METRIC_WINDOW_SECONDS = 6 * 3600;
const LATENCY_COLOR = "#818cf8";
const LOSS_COLOR = "#f59e0b";
const STATUS_BAR_COLOR: Record<DeviceStatus, string> = {
  online: "#34d399",
  unreachable: "#f87171",
  offline: "#64748b",
  unknown: "#fbbf24",
};

interface BucketSeries extends ChartPoint {
  value: number | null;
}

function isoBefore(now: number, seconds: number): string {
  return new Date(now - seconds * 1000).toISOString();
}

function bucketSeries(
  items: Array<{ recorded_at: string; value: number }>,
  now: number,
  windowSeconds: number,
  bucketCount: number,
): BucketSeries[] {
  const bucketSizeMs = (windowSeconds * 1000) / bucketCount;
  const buckets: Array<{ sum: number; count: number }> = Array.from(
    { length: bucketCount },
    () => ({ sum: 0, count: 0 }),
  );
  for (const item of items) {
    const t = new Date(item.recorded_at).getTime();
    const ageMs = now - t;
    if (ageMs < 0 || ageMs >= windowSeconds * 1000) continue;
    const index = bucketCount - 1 - Math.floor(ageMs / bucketSizeMs);
    buckets[index].sum += item.value;
    buckets[index].count += 1;
  }
  return buckets.map((bucket, index) => ({
    time: new Date(now - (bucketCount - 1 - index) * bucketSizeMs).toISOString(),
    value: bucket.count > 0 ? Number((bucket.sum / bucket.count).toFixed(2)) : null,
  }));
}

function healthBuckets(
  events: Array<{ occurred_at: string; event_type: EventType }>,
  now: number,
  windowSeconds: number,
  bucketCount: number,
): Array<{ time: string; state: "up" | "degraded" | "nodata" }> {
  const bucketSizeMs = (windowSeconds * 1000) / bucketCount;
  const buckets: Array<{ lastType: EventType | null; lastAt: number }> = Array.from(
    { length: bucketCount },
    () => ({ lastType: null, lastAt: 0 }),
  );
  for (const event of events) {
    const t = new Date(event.occurred_at).getTime();
    const ageMs = now - t;
    if (ageMs < 0 || ageMs >= windowSeconds * 1000) continue;
    const index = bucketCount - 1 - Math.floor(ageMs / bucketSizeMs);
    if (t >= buckets[index].lastAt) {
      buckets[index] = { lastType: event.event_type, lastAt: t };
    }
  }
  return buckets.map((bucket, index) => ({
    time: new Date(now - (bucketCount - 1 - index) * bucketSizeMs).toISOString(),
    state: bucket.lastType === null ? "nodata" : FAILURE_EVENTS.has(bucket.lastType) ? "degraded" : "up",
  }));
}

export default function OverviewPage() {
  const now = useMemo(() => Date.now(), []);
  const since6h = useMemo(() => isoBefore(now, METRIC_WINDOW_SECONDS), [now]);

  const devicesState = useApi(() => api.devices(), [], { refreshIntervalMs: 60_000 });
  const incidentsState = useApi(
    () => api.incidents({ active_only: true, limit: 5 }),
    [],
    { refreshIntervalMs: 60_000 },
  );
  const eventsState = useApi(() => api.monitoringEvents({ limit: 500 }), [], {
    refreshIntervalMs: 30_000,
  });

  const deviceIds = useMemo(
    () =>
      (devicesState.data?.items ?? [])
        .filter((device) => device.ip_address)
        .slice(0, 50)
        .map((device) => device.id),
    [devicesState.data],
  );

  const summariesState = useApi(
    async () =>
      Promise.all(
        deviceIds.map((id) => api.deviceMonitoring(id, 3600).catch(() => null)),
      ),
    [deviceIds.join(",")],
  );
  const metricsState = useApi(
    async () =>
      Promise.all(
        deviceIds.map((id) =>
          api.deviceMetrics(id, { since: since6h, limit: 1000 }).catch(() => null),
        ),
      ),
    [deviceIds.join(","), since6h],
  );

  const deviceById = useMemo(() => {
    const map = new Map<string, DeviceRead>();
    for (const device of devicesState.data?.items ?? []) map.set(device.id, device);
    return map;
  }, [devicesState.data]);

  const loading = devicesState.loading;

  // --- derived numbers ------------------------------------------------------

  const statusCounts = useMemo(() => {
    const counts: Record<DeviceStatus, number> = {
      online: 0,
      unreachable: 0,
      offline: 0,
      unknown: 0,
    };
    for (const device of devicesState.data?.items ?? []) counts[device.status] += 1;
    return counts;
  }, [devicesState.data]);

  const health = useMemo(() => {
    const summaries = (summariesState.data ?? []).filter((s) => s !== null);
    const icmcs = summaries.map((s) => s.probes["icmp"]).filter(Boolean);
    const availability = icmcs.map((p) => p.availability_pct).filter((v): v is number => v !== null);
    const latencySamples: Array<{ avg: number; samples: number }> = [];
    const losses: number[] = [];
    for (const probe of icmcs) {
      if (probe.latency_ms && probe.latency_ms.samples > 0) {
        latencySamples.push({ avg: probe.latency_ms.avg, samples: probe.latency_ms.samples });
      }
      if (probe.packet_loss_pct) losses.push(probe.packet_loss_pct.avg);
    }
    const totalSamples = latencySamples.reduce((sum, s) => sum + s.samples, 0);
    const avgLatency =
      totalSamples > 0
        ? latencySamples.reduce((sum, s) => sum + s.avg * s.samples, 0) / totalSamples
        : null;
    const avgLoss = losses.length > 0 ? losses.reduce((a, b) => a + b, 0) / losses.length : null;
    const availabilityPct =
      availability.length > 0
        ? availability.reduce((a, b) => a + b, 0) / availability.length
        : null;
    return { availabilityPct, avgLatency, avgLoss, probedDevices: icmcs.length };
  }, [summariesState.data]);

  const chartData = useMemo(() => {
    const latencyItems: Array<{ recorded_at: string; value: number }> = [];
    const lossItems: Array<{ recorded_at: string; value: number }> = [];
    for (const page of metricsState.data ?? []) {
      if (!page) continue;
      for (const metric of page.items) {
        if (metric.metric_type === "ping_latency_ms") {
          latencyItems.push({ recorded_at: metric.recorded_at, value: metric.value });
        } else if (metric.metric_type === "ping_packet_loss_pct") {
          lossItems.push({ recorded_at: metric.recorded_at, value: metric.value });
        }
      }
    }
    return {
      latency: bucketSeries(latencyItems, now, METRIC_WINDOW_SECONDS, 30),
      loss: bucketSeries(lossItems, now, METRIC_WINDOW_SECONDS, 30),
      health: healthBuckets(
        (eventsState.data?.items ?? []).map((e) => ({
          occurred_at: e.occurred_at,
          event_type: e.event_type,
        })),
        now,
        METRIC_WINDOW_SECONDS,
        30,
      ),
    };
  }, [metricsState.data, eventsState.data, now]);

  const statusBars = useMemo(
    () =>
      (Object.keys(statusCounts) as DeviceStatus[]).map((status) => ({
        name: status,
        value: statusCounts[status],
      })),
    [statusCounts],
  );

  const recentDevices = useMemo(() => {
    return [...(devicesState.data?.items ?? [])]
      .sort((a, b) => {
        const aSeen = a.last_seen ? new Date(a.last_seen).getTime() : 0;
        const bSeen = b.last_seen ? new Date(b.last_seen).getTime() : 0;
        return bSeen - aSeen;
      })
      .slice(0, 8);
  }, [devicesState.data]);

  // --- render ---------------------------------------------------------------

  if (devicesState.error && !devicesState.data) {
    return (
      <Card>
        <ErrorState error={devicesState.error} onRetry={devicesState.refetch} />
      </Card>
    );
  }

  const totalDevices = devicesState.data?.total ?? 0;
  const onlineCount = statusCounts.online;
  const downCount = statusCounts.unreachable + statusCounts.offline;
  const activeIncidents = incidentsState.data?.total ?? 0;

  return (
    <div className="space-y-5">
      {/* KPI row */}
      <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
        <StatCard
          loading={loading}
          label="Total devices"
          value={formatNumber(totalDevices)}
          sub="in inventory"
          icon={Server}
          tone="brand"
        />
        <StatCard
          loading={loading}
          label="Online"
          value={formatNumber(onlineCount)}
          sub={loading ? "loading" : `of ${formatNumber(totalDevices)} inventoried`}
          icon={Activity}
          tone="success"
        />
        <StatCard
          loading={loading}
          label="Unreachable / offline"
          value={formatNumber(downCount)}
          sub={downCount > 0 ? "needs attention" : "all reachable"}
          icon={ShieldAlert}
          tone={downCount > 0 ? "danger" : "neutral"}
        />
        <StatCard
          loading={incidentsState.loading}
          label="Active incidents"
          value={formatNumber(activeIncidents)}
          sub={
            <Link to="/incidents" className="text-brand-300 hover:underline">
              open or investigating
            </Link>
          }
          icon={AlertTriangle}
          tone={activeIncidents > 0 ? "warning" : "success"}
        />
      </div>

      <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
        <StatCard
          loading={summariesState.loading}
          label="Network availability"
          value={
            health.availabilityPct === null ? "—" : formatPercent(health.availabilityPct)
          }
          sub="ICMP, last hour"
          icon={Waypoints}
          tone={
            health.availabilityPct === null
              ? "neutral"
              : health.availabilityPct >= 99
                ? "success"
                : "warning"
          }
        />
        <StatCard
          loading={summariesState.loading}
          label="Average latency"
          value={health.avgLatency === null ? "—" : formatMs(health.avgLatency)}
          sub="ping, last hour"
          icon={Gauge}
          tone={
            health.avgLatency === null
              ? "neutral"
              : health.avgLatency < 150
                ? "info"
                : "warning"
          }
        />
        <StatCard
          loading={summariesState.loading}
          label="Packet loss"
          value={health.avgLoss === null ? "—" : formatPercent(health.avgLoss)}
          sub="ping, last hour"
          icon={TrendingDown}
          tone={health.avgLoss === null ? "neutral" : health.avgLoss < 5 ? "success" : "warning"}
        />
        <StatCard
          loading={loading || eventsState.loading}
          label="Recent events"
          value={formatNumber(eventsState.data?.total ?? 0)}
          sub={
            <Link to="/monitoring" className="text-brand-300 hover:underline">
              last 500 shown
            </Link>
          }
          icon={Activity}
          tone="violet"
        />
      </div>

      {/* Health timeline + status distribution */}
      <div className="grid gap-4 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader
            title="Network health timeline"
            subtitle="Last 6 hours · derived from monitoring events (10-minute buckets)"
          />
          {eventsState.loading ? (
            <div className="p-5">
              <Skeleton className="h-40 w-full" />
            </div>
          ) : eventsState.error ? (
            <ErrorState error={eventsState.error} onRetry={eventsState.refetch} />
          ) : (
            <div className="p-5">
              <HealthTimeline buckets={chartData.health} />
              <div className="mt-4 flex flex-wrap items-center gap-4 text-[11px] text-mist-500">
                <span className="flex items-center gap-1.5">
                  <span className="dot bg-emerald-400" /> healthy window
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="dot bg-red-400" /> degraded (failure reported last in window)
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="dot bg-slate-600" /> no events
                </span>
              </div>
            </div>
          )}
        </Card>

        <Card>
          <CardHeader title="Device status" subtitle="Current inventory" />
          {loading ? (
            <div className="p-5">
              <Skeleton className="h-40 w-full" />
            </div>
          ) : totalDevices === 0 ? (
            <EmptyState
              title="No devices yet"
              hint="Run a discovery scan to populate the inventory."
              action={
                <Link to="/discovery" className="btn-primary mt-1 text-xs">
                  Open Discovery
                </Link>
              }
            />
          ) : (
            <div className="px-5 pb-5 pt-3">
              <div className="space-y-3">
                {statusBars.map((bar) => (
                  <div key={bar.name}>
                    <div className="mb-1 flex items-center justify-between text-xs">
                      <span className="capitalize text-mist-400">{bar.name}</span>
                      <span className="font-mono text-mist-200">{bar.value}</span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-white/5">
                      <div
                        className="h-full rounded-full transition-[width] duration-500"
                        style={{
                          width: totalDevices > 0 ? `${(bar.value / totalDevices) * 100}%` : "0%",
                          backgroundColor: STATUS_BAR_COLOR[bar.name as DeviceStatus],
                        }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </Card>
      </div>

      {/* Charts */}
      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader title="Ping latency" subtitle="Average per 12-minute bucket · last 6 hours" />
          <div className="p-4">
            {metricsState.loading ? (
              <Skeleton className="h-[260px] w-full" />
            ) : chartData.latency.every((p) => p.value === null) ? (
              <EmptyState
                title="No latency data"
                hint="Latency is recorded when a device answers a ping. Run a monitoring cycle to start collecting."
              />
            ) : (
              <>
                <TimeSeriesChart
                  data={chartData.latency as ChartPoint[]}
                  series={[{ key: "value", name: "Latency", color: LATENCY_COLOR }]}
                  type="area"
                  height={260}
                  formatValue={(v) => formatMs(v)}
                />
                <p className="mt-2 text-[11px] text-mist-500">
                  Each point is a 12-minute average; gaps mean no ping answered in that bucket —
                  values are never interpolated.
                </p>
              </>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="Packet loss" subtitle="Average per 12-minute bucket · last 6 hours" />
          <div className="p-4">
            {metricsState.loading ? (
              <Skeleton className="h-[260px] w-full" />
            ) : chartData.loss.every((p) => p.value === null) ? (
              <EmptyState
                title="No loss data"
                hint="Packet-loss measurements appear after monitoring cycles run."
              />
            ) : (
              <>
                <TimeSeriesChart
                  data={chartData.loss as ChartPoint[]}
                  series={[{ key: "value", name: "Loss", color: LOSS_COLOR }]}
                  height={260}
                  formatValue={(v) => formatPercent(v)}
                />
                <p className="mt-2 text-[11px] text-mist-500">
                  A point at 100% means the device was silent for that whole bucket; gaps are
                  buckets without any measurement.
                </p>
              </>
            )}
          </div>
        </Card>
      </div>

      {/* Bottom row */}
      <div className="grid gap-4 xl:grid-cols-3">
        <Card>
          <CardHeader
            title="Active incidents"
            actions={
              <Link to="/incidents" className="text-xs text-brand-300 hover:underline">
                View all
              </Link>
            }
          />
          {incidentsState.loading ? (
            <div className="space-y-2 p-4">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          ) : (incidentsState.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              title="No active incidents"
              hint="Incidents open automatically when a diagnostic investigation finds evidence-backed problems."
            />
          ) : (
            <div className="divide-y divide-white/5">
              {incidentsState.data!.items.map((incident) => (
                <Link
                  key={incident.id}
                  to={`/incidents/${incident.id}`}
                  className="block px-5 py-3.5 transition-colors hover:bg-white/[0.03]"
                >
                  <div className="flex items-center gap-2">
                    <Badge tone={incidentStatusTone(incident.status)}>{incident.status}</Badge>
                    <span className="truncate text-sm text-mist-100">{incident.title}</span>
                  </div>
                  <p className="mt-1 text-[11px] text-mist-500">
                    {incident.device_label ?? "network"} · opened {timeAgo(incident.opened_at)}
                  </p>
                </Link>
              ))}
            </div>
          )}
        </Card>

        <Card>
          <CardHeader
            title="Recent monitoring activity"
            actions={
              <Link to="/monitoring" className="text-xs text-brand-300 hover:underline">
                View all
              </Link>
            }
          />
          <EventsTable
            events={eventsState.data?.items ?? []}
            deviceById={deviceById}
            loading={eventsState.loading}
            limit={7}
          />
        </Card>

        <Card>
          <CardHeader
            title="Device activity"
            actions={
              <Link to="/devices" className="text-xs text-brand-300 hover:underline">
                View all
              </Link>
            }
          />
          {loading ? (
            <div className="space-y-2 p-4">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="h-9 w-full" />
              ))}
            </div>
          ) : recentDevices.length === 0 ? (
            <EmptyState title="No devices" hint="Run a discovery scan to populate the inventory." />
          ) : (
            <div className="divide-y divide-white/5">
              {recentDevices.map((device) => (
                <Link
                  key={device.id}
                  to={`/devices/${device.id}`}
                  className="flex items-center gap-3 px-5 py-3 transition-colors hover:bg-white/[0.03]"
                >
                  <span
                    className={`dot ${
                      deviceStatusTone(device.status) === "success"
                        ? "bg-emerald-400"
                        : deviceStatusTone(device.status) === "danger"
                          ? "bg-red-400"
                          : deviceStatusTone(device.status) === "warning"
                            ? "bg-amber-400"
                            : "bg-slate-500"
                    }`}
                  />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm text-mist-100">{device.display_name}</p>
                    <p className="truncate font-mono text-[11px] text-mist-500">
                      {device.ip_address ?? "no IP"}
                    </p>
                  </div>
                  <span className="text-[11px] text-mist-500">
                    {timeAgo(device.last_seen)}
                  </span>
                </Link>
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

function HealthTimeline({
  buckets,
}: {
  buckets: Array<{ time: string; state: "up" | "degraded" | "nodata" }>;
}) {
  return (
    <div className="flex h-40 items-end gap-1">
      {buckets.map((bucket) => {
        const color =
          bucket.state === "degraded" ? "bg-red-400/80" : bucket.state === "up" ? "bg-emerald-400/80" : "bg-slate-700/50";
        const height = bucket.state === "nodata" ? "18%" : bucket.state === "degraded" ? "92%" : "58%";
        return (
          <div
            key={bucket.time}
            className={`flex-1 rounded-sm ${color} transition-all duration-300`}
            style={{ height, minHeight: 6 }}
            title={`${new Date(bucket.time).toLocaleString()} — ${bucket.state}`}
          />
        );
      })}
    </div>
  );
}
