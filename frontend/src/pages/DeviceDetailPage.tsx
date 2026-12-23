import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { motion } from "framer-motion";
import { ArrowLeft, Bell, Crosshair, Gauge, MonitorCheck, TrendingDown, Waypoints } from "lucide-react";

import {
  Badge,
  Card,
  CardHeader,
  EmptyState,
  ErrorState,
  Skeleton,
  Spinner,
  deviceStatusTone,
  statusDotClass,
  type Tone,
} from "@/components/ui/primitives";
import { StatCard } from "@/components/ui/StatCard";
import { TimeSeriesChart, type ChartPoint } from "@/components/ui/charts";
import { EventsTable } from "@/components/domain";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import {
  formatDateTime,
  formatDuration,
  formatMs,
  formatNumber,
  formatPercent,
  timeAgo,
} from "@/lib/format";
import type { DeviceMonitoringSummary, MetricRead, ProbeStats, SimulationOutcome } from "@/types/api";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "metrics", label: "Metrics" },
  { id: "monitoring", label: "Monitoring" },
] as const;

type TabId = (typeof TABS)[number]["id"];

const WINDOW_OPTIONS = [
  { seconds: 3600, label: "1 hour" },
  { seconds: 21600, label: "6 hours" },
  { seconds: 86400, label: "24 hours" },
  { seconds: 604800, label: "7 days" },
];

const LATENCY_SERIES = { key: "latency", name: "Ping latency", color: "#818cf8" };
const LOSS_SERIES = { key: "loss", name: "Packet loss", color: "#f59e0b" };
const TCP_SERIES = { key: "tcp", name: "TCP connect", color: "#22d3ee" };
const HTTP_SERIES = { key: "http", name: "HTTP response", color: "#a78bfa" };

const PROBE_AVAILABILITY_TONE: (v: number) => Tone = (v) =>
  v >= 99 ? "success" : v >= 90 ? "warning" : "danger";

function groupMetrics(
  metrics: MetricRead[],
): Record<string, Array<{ recorded_at: string; value: number; probe_status: string }>> {
  const grouped: Record<string, Array<{ recorded_at: string; value: number; probe_status: string }>> = {};
  for (const metric of metrics) {
    (grouped[metric.metric_type] ??= []).push({
      recorded_at: metric.recorded_at,
      value: metric.value,
      probe_status: metric.probe_status,
    });
  }
  return grouped;
}

function availabilityTimeline(
  metrics: Array<{ recorded_at: string; value: number }>,
): Array<{ time: string; availability: number }> {
  return metrics.map((metric) => ({
    time: metric.recorded_at,
    availability: metric.value <= 0.001 ? 100 : 0,
  }));
}

function ProbeCard({ probe, windowSeconds }: { probe: ProbeStats; windowSeconds: number }) {
  return (
    <Card className="p-5">
      <div className="flex items-center justify-between">
        <p className="text-xs font-semibold uppercase tracking-wider text-mist-400">
          {probe.probe_type} probe
        </p>
        <Badge tone={probe.availability_pct === null ? "neutral" : PROBE_AVAILABILITY_TONE(probe.availability_pct)}>
          {probe.availability_pct === null ? "no data" : `${formatPercent(probe.availability_pct, 1)} available`}
        </Badge>
      </div>

      <p className="mt-3 text-xs text-mist-500">
        {formatNumber(probe.probes_total)} probes in window
        {probe.last_probe_at ? ` · last ${timeAgo(probe.last_probe_at)}` : ""}
      </p>

      <div className="mt-4 grid grid-cols-2 gap-3 text-xs">
        {probe.latency_ms ? (
          <>
            <div>
              <p className="text-mist-500">Avg latency</p>
              <p className="mt-0.5 font-mono text-sm text-mist-100">
                {formatMs(probe.latency_ms.avg)}
              </p>
            </div>
            <div>
              <p className="text-mist-500">p95 latency</p>
              <p className="mt-0.5 font-mono text-sm text-mist-100">
                {formatMs(probe.latency_ms.p95)}
              </p>
            </div>
            <div>
              <p className="text-mist-500">Min / max</p>
              <p className="mt-0.5 font-mono text-mist-300">
                {formatMs(probe.latency_ms.min)} / {formatMs(probe.latency_ms.max)}
              </p>
            </div>
            <div>
              <p className="text-mist-500">Samples</p>
              <p className="mt-0.5 font-mono text-mist-300">{probe.latency_ms.samples}</p>
            </div>
          </>
        ) : (
          <div className="col-span-2 text-mist-500">No successful latency samples in window.</div>
        )}
        {probe.packet_loss_pct ? (
          <div className="col-span-2 border-t border-white/5 pt-3">
            <p className="text-mist-500">
              Average packet loss{" "}
              <span className="font-mono text-mist-100">
                {formatPercent(probe.packet_loss_pct.avg)}
              </span>{" "}
              · max {formatPercent(probe.packet_loss_pct.max)} ·{" "}
              {formatNumber(probe.packet_loss_pct.failed_probes)} failed probe(s)
            </p>
          </div>
        ) : null}
      </div>
      <p className="mt-3 text-[10px] leading-relaxed text-mist-600">
        Statistics cover the last {formatDuration(windowSeconds)} of recorded measurements.
        Probe errors are excluded from availability — a broken monitor is not a broken device.
      </p>
    </Card>
  );
}

export default function DeviceDetailPage() {
  const { deviceId = "" } = useParams();
  const [tab, setTab] = useState<TabId>("overview");
  const [windowSeconds, setWindowSeconds] = useState(3600);
  const [scenario, setScenario] = useState("");

  const deviceState = useApi(() => api.device(deviceId), [deviceId]);
  const summaryState = useApi(
    () => api.deviceMonitoring(deviceId, windowSeconds),
    [deviceId, windowSeconds],
  );
  const metricsState = useApi(
    () => api.deviceMetrics(deviceId, { limit: 1000 }),
    [deviceId],
  );
  const eventsState = useApi(
    () => api.monitoringEvents({ device_id: deviceId, limit: 100 }),
    [deviceId],
  );
  const incidentsState = useApi(
    () => api.incidents({ device_id: deviceId, limit: 10 }),
    [deviceId],
  );

  const groupedMetrics = useMemo(
    () => groupMetrics(metricsState.data?.items ?? []),
    [metricsState.data],
  );

  const latencyChart = useMemo(
    () =>
      (groupedMetrics["ping_latency_ms"] ?? []).map((m) => ({
        time: m.recorded_at,
        latency: m.value,
      })),
    [groupedMetrics],
  );
  const lossChart = useMemo(
    () =>
      (groupedMetrics["ping_packet_loss_pct"] ?? []).map((m) => ({
        time: m.recorded_at,
        loss: m.value,
      })),
    [groupedMetrics],
  );
  const tcpChart = useMemo(
    () =>
      (groupedMetrics["tcp_connect_ms"] ?? []).map((m) => ({
        time: m.recorded_at,
        tcp: m.value,
      })),
    [groupedMetrics],
  );
  const httpChart = useMemo(
    () =>
      (groupedMetrics["http_response_ms"] ?? []).map((m) => ({
        time: m.recorded_at,
        http: m.value,
      })),
    [groupedMetrics],
  );
  const icmpAvailability = useMemo(() => {
    const lossRows = groupedMetrics["ping_packet_loss_pct"] ?? [];
    return availabilityTimeline(lossRows);
  }, [groupedMetrics]);

  if (deviceState.error && !deviceState.data) {
    return (
      <Card>
        {deviceState.error instanceof Error && deviceState.error.message.includes("404") ? (
          <EmptyState
            title="Device not found"
            hint="It may have been removed from the inventory."
            action={
              <Link to="/devices" className="btn-primary mt-1 text-xs">
                Back to devices
              </Link>
            }
          />
        ) : (
          <ErrorState error={deviceState.error} onRetry={deviceState.refetch} />
        )}
      </Card>
    );
  }

  const device = deviceState.data;
  const summary: DeviceMonitoringSummary | null = summaryState.data;
  const thresholds = summary?.thresholds;

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center gap-3">
        <Link
          to="/devices"
          className="btn-ghost px-2.5 py-2"
          aria-label="Back to device list"
        >
          <ArrowLeft className="h-4 w-4" />
        </Link>
        {deviceState.loading || !device ? (
          <Skeleton className="h-9 w-64" />
        ) : (
          <>
            <h2 className="flex items-center gap-2.5 text-lg font-semibold text-mist-100">
              <span className={statusDotClass(deviceStatusTone(device.status))} />
              {device.display_name}
              {device.is_gateway ? (
                <Badge tone="brand">gateway</Badge>
              ) : null}
              <Badge tone={deviceStatusTone(device.status)}>{device.status}</Badge>
            </h2>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <Link to={`/diagnostics?device_id=${device.id}`} className="btn-ghost text-xs">
                <Crosshair className="h-3.5 w-3.5" />
                Investigate
              </Link>
              <button
                type="button"
                className="btn-primary text-xs"
                onClick={() => {
                  void (
                    api
                      .runCycle(
                        scenario
                            ? { simulate: { [device.ip_address ?? ""]: scenario as SimulationOutcome } }
                            : undefined,
                      )
                      .then(() => {
                        metricsState.refetch();
                        summaryState.refetch();
                        eventsState.refetch();
                      })
                      .catch(() => undefined)
                  );
                }}
                title={
                  scenario
                    ? `Run one cycle (simulated mode: this device behaves as “${scenario}”)`
                    : "Run one monitoring cycle for all targets"
                }
              >
                <MonitorCheck className="h-3.5 w-3.5" />
                Run cycle
              </button>
            </div>
          </>
        )}
      </div>

      {device ? (
        <Card className="grid grid-cols-2 gap-x-6 gap-y-4 p-5 text-sm md:grid-cols-4">
          <Fact label="IP address" value={device.ip_address ?? "—"} mono />
          <Fact label="MAC address" value={device.mac_address ?? "—"} mono />
          <Fact label="Hostname" value={device.hostname ?? "—"} />
          <Fact label="Vendor" value={device.vendor ?? "—"} />
          <Fact label="Type" value={device.device_kind} />
          <Fact label="First seen" value={formatDateTime(device.first_seen)} />
          <Fact label="Last seen" value={timeAgo(device.last_seen)} />
          <Fact
            label="User approved"
            value={device.is_user_approved ? "yes" : "no"}
          />
        </Card>
      ) : null}

      {/* Tabs */}
      <div className="flex gap-1 rounded-xl border border-white/5 bg-white/[0.03] p-1">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => setTab(t.id)}
            className={`relative flex-1 rounded-lg px-4 py-2 text-sm font-medium transition-colors ${
              tab === t.id ? "text-mist-100" : "text-mist-500 hover:text-mist-300"
            }`}
          >
            {tab === t.id ? (
              <motion.span
                layoutId="device-tab"
                className="absolute inset-0 rounded-lg bg-gradient-to-r from-indigo-500/20 to-violet-500/10 border border-indigo-400/20"
                transition={{ type: "spring", stiffness: 400, damping: 32 }}
              />
            ) : null}
            <span className="relative">{t.label}</span>
          </button>
        ))}
      </div>

      {tab === "overview" ? (
        <div className="space-y-4">
          {(() => {
            const icmp = summary?.probes["icmp"];
            const availability = icmp?.availability_pct ?? null;
            return (
              <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
                <StatCard
                  loading={summaryState.loading}
                  label="Availability"
                  value={availability === null ? "—" : formatPercent(availability)}
                  sub={`ICMP · ${formatDuration(windowSeconds)}`}
                  icon={Waypoints}
                  tone={availability === null ? "neutral" : PROBE_AVAILABILITY_TONE(availability)}
                />
                <StatCard
                  loading={summaryState.loading}
                  label="Avg latency"
                  value={icmp?.latency_ms ? formatMs(icmp.latency_ms.avg) : "—"}
                  sub={
                    thresholds
                      ? `warning threshold ${formatMs(thresholds.latency_warning_ms)}`
                      : "ping"
                  }
                  icon={Gauge}
                  tone="info"
                />
                <StatCard
                  loading={summaryState.loading}
                  label="Packet loss"
                  value={icmp?.packet_loss_pct ? formatPercent(icmp.packet_loss_pct.avg) : "—"}
                  sub={
                    thresholds
                      ? `warning threshold ${formatPercent(thresholds.packet_loss_warning_pct)}`
                      : "ping"
                  }
                  icon={TrendingDown}
                  tone={
                    icmp?.packet_loss_pct
                      ? icmp.packet_loss_pct.avg < 5
                        ? "success"
                        : "warning"
                      : "neutral"
                  }
                />
                <StatCard
                  loading={incidentsState.loading}
                  label="Incidents"
                  value={formatNumber(incidentsState.data?.total ?? 0)}
                  sub={
                    <Link to="/incidents" className="text-brand-300 hover:underline">
                      for this device
                    </Link>
                  }
                  icon={Bell}
                  tone={incidentsState.data && incidentsState.data.total > 0 ? "warning" : "success"}
                />
              </div>
            );
          })()}

          {summary && summary.open_conditions.length > 0 ? (
            <Card className="border-amber-400/30 p-4">
              <p className="text-sm font-medium text-amber-200">Open conditions</p>
              <div className="mt-2 flex flex-wrap gap-2">
                {summary.open_conditions.map((condition) => (
                  <Badge key={condition} tone="warning">
                    {condition}
                  </Badge>
                ))}
              </div>
              <p className="mt-3 text-xs leading-relaxed text-mist-400">
                A condition is open when the newest event of its pair is the opening one —
                evidence, not a conclusion. It clears after {thresholds?.recovery_threshold ?? 1}{" "}
                consecutive success(es).
              </p>
            </Card>
          ) : null}

          <Card>
            <CardHeader title="Recent events" subtitle="Monitoring events for this device" />
            <EventsTable
              events={eventsState.data?.items ?? []}
              loading={eventsState.loading}
              limit={12}
            />
          </Card>

          <Card>
            <CardHeader
              title="Findings"
              subtitle="Evidence-based diagnostic findings that concern this device"
            />
            {incidentsState.loading ? (
              <div className="p-4">
                <Skeleton className="h-16 w-full" />
              </div>
            ) : (incidentsState.data?.items.length ?? 0) === 0 ? (
              <EmptyState
                title="No incidents for this device"
                hint="Run an investigation from the Diagnostics page to generate findings."
              />
            ) : (
              <div className="divide-y divide-white/5">
                {incidentsState.data!.items.map((incident) => (
                  <Link
                    key={incident.id}
                    to={`/incidents/${incident.id}`}
                    className="block px-5 py-4 transition-colors hover:bg-white/[0.03]"
                  >
                    <p className="text-sm font-medium text-mist-100">{incident.title}</p>
                    <p className="mt-1 text-xs text-mist-500">
                      {incident.finding_count} finding(s) · opened {timeAgo(incident.opened_at)}
                    </p>
                  </Link>
                ))}
              </div>
            )}
          </Card>
        </div>
      ) : null}

      {tab === "metrics" ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-xs text-mist-500">
              {formatNumber(metricsState.data?.total ?? 0)} stored measurement(s)
            </p>
            <div className="ml-auto flex items-center gap-2">
              <label htmlFor="scenario" className="text-xs text-mist-500">
                Cycle scenario
              </label>
              <select
                id="scenario"
                className="input-dark w-44"
                value={scenario}
                onChange={(event) => setScenario(event.target.value)}
              >
                <option value="">(all targets, normal)</option>
                <option value="ok">force: ok</option>
                <option value="slow">force: slow</option>
                <option value="lossy">force: lossy</option>
                <option value="unreachable">force: unreachable</option>
              </select>
            </div>
          </div>

          <div className="grid gap-4 xl:grid-cols-2">
            <Card>
              <CardHeader
                title="Ping latency"
                subtitle="Recorded round-trip time; a silence is not a fabricated 0"
              />
              <div className="p-4">
                {latencyChart.length === 0 ? (
                  <EmptyState title="No latency samples yet" hint="Successful pings write a latency sample." />
                ) : (
                  <TimeSeriesChart
                    data={latencyChart as ChartPoint[]}
                    series={[LATENCY_SERIES]}
                    height={240}
                    formatValue={(v) => formatMs(v)}
                    references={
                      thresholds
                        ? [
                            {
                              y: thresholds.latency_warning_ms,
                              label: "warning",
                            },
                          ]
                        : []
                    }
                  />
                )}
              </div>
            </Card>
            <Card>
              <CardHeader
                title="Packet loss"
                subtitle="ICMP spine metric — one row per probe, 100 when silent"
              />
              <div className="p-4">
                {lossChart.length === 0 ? (
                  <EmptyState title="No loss samples yet" hint="Each probe writes a loss measurement." />
                ) : (
                  <TimeSeriesChart
                    data={lossChart as ChartPoint[]}
                    series={[LOSS_SERIES]}
                    height={240}
                    formatValue={(v) => formatPercent(v)}
                    yDomain={[0, 100]}
                    references={
                      thresholds
                        ? [{ y: thresholds.packet_loss_warning_pct, label: "warning" }]
                        : []
                    }
                  />
                )}
              </div>
            </Card>
            <Card>
              <CardHeader title="TCP connect" subtitle="Connection duration, successful or refused" />
              <div className="p-4">
                {tcpChart.length === 0 ? (
                  <EmptyState
                    title="No TCP measurements"
                    hint="Configure a TCP target (with port) for this device in Monitoring configuration."
                  />
                ) : (
                  <TimeSeriesChart
                    data={tcpChart as ChartPoint[]}
                    series={[TCP_SERIES]}
                    height={240}
                    formatValue={(v) => formatMs(v)}
                  />
                )}
              </div>
            </Card>
            <Card>
              <CardHeader title="HTTP response" subtitle="Request duration, including failures" />
              <div className="p-4">
                {httpChart.length === 0 ? (
                  <EmptyState
                    title="No HTTP measurements"
                    hint="Configure an HTTP target (with URL) for this device in Monitoring configuration."
                  />
                ) : (
                  <TimeSeriesChart
                    data={httpChart as ChartPoint[]}
                    series={[HTTP_SERIES]}
                    height={240}
                    formatValue={(v) => formatMs(v)}
                  />
                )}
              </div>
            </Card>
          </div>
        </div>
      ) : null}

      {tab === "monitoring" ? (
        <div className="space-y-4">
          <div className="flex items-center gap-3">
            <label htmlFor="window" className="text-xs text-mist-500">
              Statistics window
            </label>
            <select
              id="window"
              className="input-dark w-36"
              value={windowSeconds}
              onChange={(event) => setWindowSeconds(Number(event.target.value))}
            >
              {WINDOW_OPTIONS.map((option) => (
                <option key={option.seconds} value={option.seconds}>
                  {option.label}
                </option>
              ))}
            </select>
            {summaryState.refreshing ? <Spinner className="h-4 w-4" /> : null}
          </div>

          {summaryState.loading ? (
            <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton key={i} className="h-64 w-full" />
              ))}
            </div>
          ) : summaryState.error ? (
            <Card>
              <ErrorState error={summaryState.error} onRetry={summaryState.refetch} />
            </Card>
          ) : summary ? (
            <div className="space-y-4">
              {Object.keys(summary.probes).length === 0 ? (
                <Card>
                  <EmptyState
                    title="No probe data in this window"
                    hint="Run a monitoring cycle to collect measurements, or widen the window."
                  />
                </Card>
              ) : (
                <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                  {Object.values(summary.probes).map((probe) => (
                    <ProbeCard key={probe.probe_type} probe={probe} windowSeconds={windowSeconds} />
                  ))}
                </div>
              )}

              <Card>
                <CardHeader
                  title="ICMP availability timeline"
                  subtitle="Per-probe reachability derived from the loss spine metric"
                />
                <div className="p-4">
                  {icmpAvailability.length === 0 ? (
                    <EmptyState title="No probe data yet" />
                  ) : (
                    <TimeSeriesChart
                      data={icmpAvailability as ChartPoint[]}
                      series={[{ key: "availability", name: "Available", color: "#34d399" }]}
                      type="area"
                      height={200}
                      yDomain={[0, 100]}
                      formatValue={(v) => formatPercent(v, 0)}
                    />
                  )}
                </div>
              </Card>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function Fact({ label, value, mono = false }: { label: string; value: string; mono?: boolean }) {
  return (
    <div>
      <p className="text-[11px] uppercase tracking-wider text-mist-500">{label}</p>
      <p className={`mt-1 truncate text-sm text-mist-100 capitalize ${mono ? "font-mono normal-case" : ""}`}>
        {value}
      </p>
    </div>
  );
}
