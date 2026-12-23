import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { BellOff, CheckCircle2, Crosshair, RotateCcw, RotateCw, Search } from "lucide-react";

import { IncidentChips } from "@/components/domain";
import {
  Card,
  CardHeader,
  ErrorState,
  Skeleton,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatDuration, timeAgo } from "@/lib/format";
import type { IncidentSeverity, IncidentStatus } from "@/types/api";

const STATUS_OPTIONS: Array<{ value: IncidentStatus | "all" | "active"; label: string }> = [
  { value: "active", label: "Active (open + investigating)" },
  { value: "all", label: "All statuses" },
  { value: "open", label: "Open" },
  { value: "investigating", label: "Investigating" },
  { value: "resolved", label: "Resolved" },
  { value: "reopened", label: "Reopened" },
];

const SEVERITY_OPTIONS: Array<{ value: IncidentSeverity | "all"; label: string }> = [
  { value: "all", label: "All severities" },
  { value: "critical", label: "Critical" },
  { value: "high", label: "High" },
  { value: "medium", label: "Medium" },
  { value: "low", label: "Low" },
  { value: "info", label: "Info" },
];

const SEVERITY_ORDER: Record<IncidentSeverity, number> = {
  critical: 0,
  high: 1,
  medium: 2,
  low: 3,
  info: 4,
};

const STATUS_ORDER: Record<IncidentStatus, number> = {
  open: 0,
  reopened: 1,
  investigating: 2,
  resolved: 3,
};

export default function IncidentsPage() {
  const [status, setStatus] = useState<IncidentStatus | "all" | "active">("active");
  const [severity, setSeverity] = useState<IncidentSeverity | "all">("all");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<Record<string, string>>({});

  const state = useApi(
    () =>
      api.incidents({
        status: status === "all" || status === "active" ? undefined : status,
        active_only: status === "active" ? true : undefined,
        severity: severity === "all" ? undefined : severity,
      }),
    [status, severity],
    { refreshIntervalMs: 30_000 },
  );

  const filtered = useMemo(() => {
    const items = state.data?.items ?? [];
    const q = query.trim().toLowerCase();
    const base = q
      ? items.filter(
          (i) =>
            i.title.toLowerCase().includes(q) ||
            (i.device_label ?? "").toLowerCase().includes(q) ||
            i.description.toLowerCase().includes(q),
        )
      : items;
    return [...base].sort((a, b) => {
      const sa = STATUS_ORDER[a.status] - STATUS_ORDER[b.status];
      if (sa !== 0) return sa;
      const sv = SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity];
      if (sv !== 0) return sv;
      return b.opened_at.localeCompare(a.opened_at);
    });
  }, [state.data, query]);

  const runAction = async (
    incidentId: string,
    action: () => Promise<unknown>,
  ) => {
    setBusy(incidentId);
    setActionError((current) => ({ ...current, [incidentId]: "" }));
    try {
      await action();
      state.refetch();
    } catch (err) {
      setActionError((current) => ({
        ...current,
        [incidentId]: err instanceof Error ? err.message : String(err),
      }));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Incidents"
          subtitle="Incidents are evidence-backed, not conclusions — every one carries findings that separate observed facts from hypotheses"
          actions={
            <Link to="/diagnostics" className="btn-ghost text-xs">
              <Crosshair className="h-3.5 w-3.5" />
              New investigation
            </Link>
          }
        />

        <div className="flex flex-col gap-3 border-b border-white/5 px-5 py-4 md:flex-row md:items-center">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-mist-500" />
            <input
              type="search"
              className="input-dark pl-9"
              placeholder="Search title, description or device…"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              aria-label="Search incidents"
            />
          </div>
          <select
            className="input-dark md:w-52"
            value={status}
            onChange={(event) => setStatus(event.target.value as typeof status)}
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
            value={severity}
            onChange={(event) => setSeverity(event.target.value as typeof severity)}
            aria-label="Filter by severity"
          >
            {SEVERITY_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        {state.loading ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 4 }).map((_, index) => (
              <Skeleton key={index} className="h-20 w-full" />
            ))}
          </div>
        ) : state.error ? (
          <ErrorState error={state.error} onRetry={state.refetch} />
        ) : filtered.length === 0 ? (
          <div className="flex flex-col items-center gap-3 px-6 py-16 text-center">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-white/10 bg-white/5">
              <BellOff className="h-5 w-5 text-mist-500" />
            </div>
            <div>
              <p className="text-sm font-medium text-mist-200">
                {status === "active" ? "No active incidents" : "No incidents match the filters"}
              </p>
              <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-mist-500">
                Incidents are created when a diagnostic investigation finds evidence-backed
                problems and create_incidents is enabled.
              </p>
            </div>
            <Link to="/diagnostics" className="btn-primary mt-1 text-xs">
              <Crosshair className="h-3.5 w-3.5" />
              Run an investigation
            </Link>
          </div>
        ) : (
          <div className="divide-y divide-white/5">
            {filtered.map((incident) => (
              <div
                key={incident.id}
                className="group px-5 py-4 transition-colors hover:bg-white/[0.02]"
              >
                <div className="flex flex-wrap items-start gap-3">
                  <div className="min-w-0 flex-1">
                    <Link
                      to={`/incidents/${incident.id}`}
                      className="text-sm font-medium text-mist-100 transition-colors group-hover:text-brand-200"
                    >
                      {incident.title}
                    </Link>
                    <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-mist-400">
                      {incident.description}
                    </p>
                    <p className="mt-1.5 text-[11px] text-mist-500">
                      {incident.device_label ?? "network"} · opened {timeAgo(incident.opened_at)}
                      {incident.duration_seconds !== null ? (
                        <> · duration {formatDuration(incident.duration_seconds)}</>
                      ) : null}
                      {" · "}
                      {incident.finding_count} finding(s)
                    </p>
                  </div>
                  <div className="flex flex-col items-end gap-2">
                    <IncidentChips incident={incident} />
                    <div className="flex flex-wrap items-center justify-end gap-1.5">
                      {incident.status === "open" ? (
                        <button
                          type="button"
                          className="btn-ghost px-2.5 py-1 text-[11px]"
                          disabled={busy === incident.id}
                          onClick={() =>
                            runAction(incident.id, () =>
                              api.updateIncidentStatus(incident.id, {
                                status: "investigating",
                                notes: "Marked investigating from the dashboard.",
                              }),
                            )
                          }
                        >
                          Investigate
                        </button>
                      ) : null}
                      {incident.status !== "resolved" ? (
                        <button
                          type="button"
                          className="btn-ghost px-2.5 py-1 text-[11px]"
                          disabled={busy === incident.id}
                          onClick={() =>
                            runAction(incident.id, () =>
                              api.resolveIncident(incident.id, {
                                notes: "Resolved from the dashboard.",
                              }),
                            )
                          }
                        >
                          <CheckCircle2 className="h-3 w-3" />
                          Resolve
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="btn-ghost px-2.5 py-1 text-[11px]"
                          disabled={busy === incident.id}
                          onClick={() =>
                            runAction(incident.id, () =>
                              api.reopenIncident(incident.id, {
                                reason: "Reopened from the dashboard.",
                              }),
                            )
                          }
                        >
                          <RotateCcw className="h-3 w-3" />
                          Reopen
                        </button>
                      )}
                    </div>
                    {actionError[incident.id] ? (
                      <p className="max-w-[280px] text-right text-[11px] text-red-300">
                        {actionError[incident.id]}
                      </p>
                    ) : null}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>

      <p className="flex items-center gap-2 text-[11px] text-mist-600">
        <RotateCw className="h-3 w-3" />
        Lifecycle: open → investigating → resolved (or reopened). Transitions are guarded by the
        API; every change keeps its notes in the incident record.
      </p>
    </div>
  );
}
