import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Activity, Gauge, ListFilter, Play, Waypoints } from "lucide-react";

import { EventsTable } from "@/components/domain";
import {
  Badge,
  Card,
  CardHeader,
  ErrorState,
  Skeleton,
  Spinner,
} from "@/components/ui/primitives";
import { StatCard } from "@/components/ui/StatCard";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatDuration, formatNumber, formatTime, timeAgo } from "@/lib/format";
import type {
  CycleResponse,
  DeviceRead,
  MonitoringStatusResponse,
  SimulationOutcome,
} from "@/types/api";

const SIM_OPTIONS: Array<{ value: SimulationOutcome; label: string }> = [
  { value: "ok", label: "ok — answers normally" },
  { value: "slow", label: "slow — high latency" },
  { value: "lossy", label: "lossy — packet loss" },
  { value: "unreachable", label: "unreachable — silent" },
];

export default function MonitoringPage() {
  const statusState = useApi(() => api.monitoringStatus(), [], { refreshIntervalMs: 15_000 });
  const devicesState = useApi(() => api.devices({ limit: 200 }), [], { refreshIntervalMs: 60_000 });
  const eventsState = useApi(() => api.monitoringEvents({ limit: 200 }), [], {
    refreshIntervalMs: 15_000,
  });

  const [running, setRunning] = useState(false);
  const [cycleResult, setCycleResult] = useState<CycleResponse | null>(null);
  const [cycleError, setCycleError] = useState<Error | null>(null);
  const [scenarios, setScenarios] = useState<Record<string, SimulationOutcome>>({});
  const [scenarioOpen, setScenarioOpen] = useState(false);

  const status = statusState.data as MonitoringStatusResponse | null;
  const deviceById = useMemo(() => {
    const map = new Map<string, DeviceRead>();
    for (const device of devicesState.data?.items ?? []) map.set(device.id, device);
    return map;
  }, [devicesState.data]);

  const targetsTotal = status ? Object.values(status.targets).reduce((a, b) => a + b, 0) : 0;

  const runCycle = () => {
    setRunning(true);
    setCycleError(null);
    const simulate = Object.keys(scenarios).length > 0 ? scenarios : null;
    api
      .runCycle({ simulate })
      .then((result) => {
        setCycleResult(result);
        statusState.refetch();
        eventsState.refetch();
        devicesState.refetch();
      })
      .catch((err: unknown) => setCycleError(err instanceof Error ? err : new Error(String(err))))
      .finally(() => setRunning(false));
  };

  const conditionsByType = status ? Object.entries(status.open_conditions_by_type) : [];
  const targetsByType = status ? Object.entries(status.targets) : [];

  return (
    <div className="space-y-5">
      {/* KPIs */}
      <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
        <StatCard
          loading={statusState.loading}
          label="Monitoring"
          value={status ? (status.enabled ? "active" : "stopped") : "…"}
          sub={
            status?.simulated ? (
              <Badge tone="violet">simulated mode — no live traffic</Badge>
            ) : (
              <span>{status?.mode ?? "—"} mode</span>
            )
          }
          icon={Activity}
          tone={status?.enabled ? "success" : "danger"}
        />
        <StatCard
          loading={statusState.loading}
          label="Targets"
          value={formatNumber(targetsTotal)}
          sub={
            targetsByType.length > 0
              ? targetsByType.map(([type, count]) => `${type}: ${count}`).join(" · ")
              : "none configured"
          }
          icon={Waypoints}
          tone="info"
        />
        <StatCard
          loading={statusState.loading}
          label="Open conditions"
          value={formatNumber(status?.open_conditions ?? 0)}
          sub={
            conditionsByType.length > 0
              ? conditionsByType.map(([type, count]) => `${type}×${count}`).join(", ")
              : "network is quiet"
          }
          icon={ListFilter}
          tone={(status?.open_conditions ?? 0) > 0 ? "warning" : "success"}
        />
        <StatCard
          loading={statusState.loading}
          label="Scheduler"
          value={
            status?.scheduler.running ? `every ${status.interval_seconds}s` : "not running"
          }
          sub={
            status
              ? `${formatNumber(status.scheduler.cycles_completed)} cycles · ${formatNumber(
                  status.scheduler.cycles_failed,
                )} failed`
              : "—"
          }
          icon={Gauge}
          tone={status?.scheduler.running ? "brand" : "neutral"}
        />
      </div>

      {/* Cycle runner */}
      <Card>
        <CardHeader
          title="Run a monitoring cycle"
          subtitle="Executes synchronously and reports exactly what it measured — errors and skips included"
          actions={
            <button type="button" className="btn-primary text-xs" onClick={runCycle} disabled={running}>
              {running ? <Spinner className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {running ? "Probing…" : "Run cycle now"}
            </button>
          }
        />
        <div className="px-5 py-4">
          <div className="flex flex-col gap-3 lg:flex-row lg:items-start">
            <div className="flex-1">
              <div className="flex items-center gap-3">
                <p className="text-xs text-mist-500">
                  {status?.simulated
                    ? "Simulated mode: you can force each target to behave a specific way — the response is computed, no live traffic."
                    : "Live mode: probes real ICMP/TCP/HTTP endpoints from this host. Force-scenarios are unavailable."}
                </p>
              </div>
              {status?.simulated ? (
                <div className="mt-3 max-w-md">
                  <button
                    type="button"
                    className="btn-ghost text-xs"
                    onClick={() => setScenarioOpen((open) => !open)}
                    aria-expanded={scenarioOpen}
                  >
                    Force scenarios ({Object.keys(scenarios).length} set)
                  </button>
                  {scenarioOpen ? (
                    <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
                      {(devicesState.data?.items ?? [])
                        .filter((device) => device.ip_address)
                        .slice(0, 12)
                        .map((device) => (
                          <div key={device.id} className="flex items-center gap-2">
                            <span className="w-24 truncate text-xs text-mist-300">
                              {device.display_name}
                            </span>
                            <select
                              className="input-dark flex-1 py-1.5 text-xs"
                              value={scenarios[device.ip_address ?? ""] ?? ""}
                              onChange={(event) => {
                                const value = event.target.value as SimulationOutcome | "";
                                const next = { ...scenarios };
                                if (value) next[device.ip_address ?? ""] = value;
                                else delete next[device.ip_address ?? ""];
                                setScenarios(next);
                              }}
                              aria-label={`Force scenario for ${device.display_name}`}
                            >
                              <option value="">normal</option>
                              {SIM_OPTIONS.map((option) => (
                                <option key={option.value} value={option.value}>
                                  {option.label}
                                </option>
                              ))}
                            </select>
                          </div>
                        ))}
                      {Object.keys(scenarios).length > 0 ? (
                        <button
                          type="button"
                          className="text-xs text-mist-500 underline hover:text-mist-300"
                          onClick={() => setScenarios({})}
                        >
                          Clear scenarios
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          </div>

          {running ? (
            <div className="mt-4 flex items-center gap-3 rounded-xl border border-indigo-400/20 bg-indigo-400/5 px-4 py-3 text-xs text-indigo-200">
              <Spinner className="h-4 w-4" />
              Probing {targetsTotal} target(s)…
            </div>
          ) : null}

          {cycleError ? (
            <div className="mt-4 rounded-xl border border-red-400/25 bg-red-400/10 px-4 py-3">
              <p className="text-xs font-medium text-red-200">Cycle failed</p>
              <p className="mt-1 text-xs text-red-300/80">{cycleError.message}</p>
            </div>
          ) : null}

          {cycleResult && !running ? (
            <div className="mt-4 rounded-xl border border-emerald-400/20 bg-emerald-400/5 px-4 py-4">
              <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs">
                <span className="font-medium text-emerald-200">Cycle complete</span>
                <span className="text-mist-400">
                  {formatNumber(cycleResult.targets_probed)}/{formatNumber(cycleResult.targets_total)}{" "}
                  probed
                </span>
                <span className="text-emerald-300">{formatNumber(cycleResult.probes_succeeded)} succeeded</span>
                <span className="text-amber-300">{formatNumber(cycleResult.probes_failed)} failed</span>
                <span className="text-mist-400">
                  {formatNumber(cycleResult.probes_errored)} errored ·{" "}
                  {formatNumber(cycleResult.metrics_written)} metric rows written
                </span>
                <span className="text-mist-500">
                  {formatDuration(cycleResult.duration_ms / 1000)} · finished{" "}
                  {formatTime(cycleResult.finished_at)}
                </span>
              </div>
              {cycleResult.errors.length > 0 ? (
                <ul className="mt-3 list-inside list-disc text-xs text-amber-300/90">
                  {cycleResult.errors.map((error) => (
                    <li key={error}>{error}</li>
                  ))}
                </ul>
              ) : null}
              {cycleResult.events.length > 0 ? (
                <div className="mt-3 space-y-1.5 border-t border-white/5 pt-3">
                  {cycleResult.events.map((event) => (
                    <p key={event.id} className="text-xs text-mist-300">
                      <span
                        className={`dot mr-2 inline-block ${
                          event.severity === "critical"
                            ? "bg-red-400"
                            : event.severity === "warning"
                              ? "bg-amber-400"
                              : "bg-sky-400"
                        }`}
                      />
                      {event.message}
                    </p>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </Card>

      <div className="grid gap-4 xl:grid-cols-3">
        {/* Scheduler + status */}
        <div className="space-y-4">
          <Card>
            <CardHeader title="Scheduler" />
            {statusState.loading ? (
              <div className="p-5">
                <Skeleton className="h-24 w-full" />
              </div>
            ) : statusState.error ? (
              <ErrorState error={statusState.error} onRetry={statusState.refetch} />
            ) : status ? (
              <div className="space-y-3 px-5 py-4 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-mist-500">Enabled</span>
                  <span
                    className={`font-mono text-mist-200 ${status.scheduler.enabled ? "" : "text-mist-500"}`}
                  >
                    {status.scheduler.enabled ? "true" : "false"}
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-mist-500">Running</span>
                  <span className={`font-mono text-mist-200 ${status.scheduler.running ? "" : "text-mist-500"}`}>
                    {status.scheduler.running ? "true" : "false"}
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-mist-500">Interval</span>
                  <span className="font-mono text-mist-200">{status.interval_seconds}s</span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-mist-500">Cycles completed / skipped / failed</span>
                  <span className="font-mono text-mist-200">
                    {status.scheduler.cycles_completed} / {status.scheduler.cycles_skipped} /{" "}
                    {status.scheduler.cycles_failed}
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-mist-500">Last cycle</span>
                  <span className="text-mist-200">
                    {status.last_cycle_at ? timeAgo(status.last_cycle_at) : "never"}
                  </span>
                </div>
                {status.scheduler.last_error ? (
                  <div className="rounded-lg border border-red-400/20 bg-red-400/10 px-3 py-2">
                    <p className="text-[11px] font-medium text-red-200">Last error</p>
                    <p className="mt-0.5 break-words text-[11px] text-red-300/80">
                      {status.scheduler.last_error}
                    </p>
                  </div>
                ) : null}
                {status.blocker ? (
                  <div className="rounded-lg border border-amber-400/20 bg-amber-400/10 px-3 py-2">
                    <p className="text-[11px] font-medium text-amber-200">Blocker</p>
                    <p className="mt-0.5 text-[11px] text-amber-300/80">{status.blocker}</p>
                  </div>
                ) : null}
                <p className="border-t border-white/5 pt-3 text-[11px] leading-relaxed text-mist-500">
                  The scheduler runs in the API process. To run it persistently, start the backend
                  with MONITORING_SCHEDULER=1 (see backend/.env.example).
                </p>
              </div>
            ) : null}
          </Card>

          <Card>
            <CardHeader
              title="Last cycle detail"
              subtitle="Raw counters reported by the most recent cycle"
            />
            {statusState.loading ? (
              <div className="p-5">
                <Skeleton className="h-24 w-full" />
              </div>
            ) : status && status.last_cycle_details ? (
              <pre className="max-h-64 overflow-auto whitespace-pre-wrap px-5 py-4 font-mono text-[11px] leading-relaxed text-mist-300">
                {JSON.stringify(status.last_cycle_details, null, 2)}
              </pre>
            ) : (
              <div className="px-5 py-6 text-center text-xs text-mist-500">
                No cycle has run yet in this process.
              </div>
            )}
          </Card>
        </div>

        {/* Events */}
        <Card className="xl:col-span-2">
          <CardHeader
            title="Monitoring events"
            subtitle="State changes observed by probes — paired open/recover events per condition"
            actions={
              <Link to="/metrics" className="text-xs text-brand-300 hover:underline">
                Explore metrics
              </Link>
            }
          />
          <EventsTable
            events={eventsState.data?.items ?? []}
            deviceById={deviceById}
            loading={eventsState.loading}
            limit={25}
          />
        </Card>
      </div>
    </div>
  );
}
