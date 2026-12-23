import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, CheckCircle2, FileSearch, RotateCcw, Search } from "lucide-react";

import { FindingsTable, IncidentChips } from "@/components/domain";
import {
  Badge,
  Card,
  CardHeader,
  EmptyState,
  ErrorState,
  Skeleton,
  Spinner,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatDateTime, formatDuration, timeAgo } from "@/lib/format";

export default function IncidentDetailPage() {
  const { incidentId = "" } = useParams();
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState("");
  const [actionError, setActionError] = useState<Error | null>(null);

  const state = useApi(() => api.incident(incidentId), [incidentId], {
    refreshIntervalMs: 30_000,
  });
  const findingsState = useApi(
    () => api.incidentFindings(incidentId),
    [incidentId],
  );
  const eventsState = useApi(
    async () => {
      const detail = state.data;
      if (!detail || detail.event_ids.length === 0) return null;
      // Fetch a wide event window; filter client-side to the cited IDs.
      const page = await api.monitoringEvents({ limit: 1000 });
      const cited = new Set(detail.event_ids);
      return page.items.filter((e) => cited.has(e.id));
    },
    [incidentId, state.data?.event_ids.join(",")],
  );

  if (state.error && !state.data) {
    return (
      <Card>
        <ErrorState error={state.error} onRetry={state.refetch} />
      </Card>
    );
  }

  const incident = state.data;
  if (!incident) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-72" />
        <Skeleton className="h-40 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  const runAction = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      state.refetch();
      findingsState.refetch();
    } catch (err) {
      setActionError(err instanceof Error ? err : new Error(String(err)));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <Link to="/incidents" className="btn-ghost px-2.5 py-2" aria-label="Back to incidents">
          <ArrowLeft className="h-4 w-4" />
        </Link>
        <h2 className="min-w-0 flex-1 truncate text-lg font-semibold text-mist-100">
          {incident.title}
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          {incident.status === "open" ? (
            <button
              type="button"
              className="btn-ghost text-xs"
              disabled={busy}
              onClick={() =>
                runAction(() =>
                  api.updateIncidentStatus(incident.id, {
                    status: "investigating",
                    notes: notes || "Marked investigating.",
                  }),
                )
              }
            >
              <Search className="h-3.5 w-3.5" />
              Investigating
            </button>
          ) : null}
          {incident.status !== "resolved" ? (
            <button
              type="button"
              className="btn-primary text-xs"
              disabled={busy}
              onClick={() =>
                runAction(() =>
                  api.resolveIncident(incident.id, { notes: notes || "Resolved." }),
                )
              }
            >
              {busy ? <Spinner className="h-3.5 w-3.5" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
              Resolve
            </button>
          ) : (
            <button
              type="button"
              className="btn-ghost text-xs"
              disabled={busy}
              onClick={() =>
                runAction(() =>
                  api.reopenIncident(incident.id, { reason: notes || "Reopened." }),
                )
              }
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Reopen
            </button>
          )}
        </div>
      </div>

      {actionError ? (
        <div className="rounded-xl border border-red-400/25 bg-red-400/10 px-4 py-3">
          <p className="text-xs font-medium text-red-200">Action failed</p>
          <p className="mt-1 text-xs text-red-300/80">{actionError.message}</p>
        </div>
      ) : null}

      <Card>
        <div className="grid grid-cols-2 gap-x-6 gap-y-4 p-5 text-sm md:grid-cols-4">
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Status</p>
            <div className="mt-1.5">
              <IncidentChips incident={incident} />
            </div>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Device</p>
            <p className="mt-1 text-mist-100">{incident.device_label ?? "network-wide"}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Opened</p>
            <p className="mt-1 text-mist-100">{formatDateTime(incident.opened_at)}</p>
            <p className="text-[11px] text-mist-500">{timeAgo(incident.opened_at)}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Last observed</p>
            <p className="mt-1 text-mist-100">{formatDateTime(incident.last_observed_at)}</p>
            <p className="text-[11px] text-mist-500">
              {incident.duration_seconds !== null
                ? `duration ${formatDuration(incident.duration_seconds)}`
                : "still active"}
            </p>
          </div>
          {incident.resolved_at ? (
            <div>
              <p className="text-[11px] uppercase tracking-wider text-mist-500">Resolved</p>
              <p className="mt-1 text-mist-100">{formatDateTime(incident.resolved_at)}</p>
            </div>
          ) : null}
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Investigations</p>
            <p className="mt-1 font-mono text-mist-100">{incident.investigation_count}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Group</p>
            <p className="mt-1 font-mono text-xs text-mist-300">{incident.group_key}</p>
          </div>
        </div>
        <div className="border-t border-white/5 px-5 py-4">
          <p className="text-xs leading-relaxed text-mist-300">{incident.description}</p>
          {incident.resolution_notes ? (
            <p className="mt-3 rounded-lg border border-emerald-400/20 bg-emerald-400/5 px-3 py-2 text-xs text-emerald-200">
              <span className="font-medium">Resolution notes: </span>
              {incident.resolution_notes}
            </p>
          ) : null}
          <div className="mt-3">
            <label htmlFor="notes" className="mb-1.5 block text-[11px] uppercase tracking-wider text-mist-500">
              Notes for the next action
            </label>
            <input
              id="notes"
              className="input-dark"
              placeholder="Optional note attached to the status change…"
              value={notes}
              onChange={(event) => setNotes(event.target.value)}
            />
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader
          title="Findings"
          subtitle="Each finding states what was observed, the interpretation, alternatives and limitations — click to inspect the cited evidence"
        />
        <FindingsTable findings={findingsState.data?.items ?? []} loading={findingsState.loading} />
      </Card>

      <Card>
        <CardHeader
          title="Cited evidence events"
          subtitle="The exact monitoring events this incident was opened from"
        />
        {eventsState.loading ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 3 }).map((_, i) => (
              <Skeleton key={i} className="h-9 w-full" />
            ))}
          </div>
        ) : (eventsState.data?.length ?? 0) === 0 ? (
          <EmptyState
            icon={FileSearch}
            title="No cited events in the recent window"
            hint="The incident cites evidence by event ID; older events fall outside the 1000-event fetch window."
          />
        ) : (
          <div className="divide-y divide-white/5">
            {eventsState.data!.map((event) => (
              <div key={event.id} className="flex items-start gap-3 px-5 py-3">
                <span
                  className={`dot mt-1.5 ${
                    event.severity === "critical"
                      ? "bg-red-400"
                      : event.severity === "warning"
                        ? "bg-amber-400"
                        : "bg-sky-400"
                  }`}
                />
                <div className="min-w-0 flex-1">
                  <p className="text-xs text-mist-200">{event.message}</p>
                  <p className="mt-0.5 text-[11px] text-mist-500">
                    <span className="font-mono">{event.event_type}</span> ·{" "}
                    {formatDateTime(event.occurred_at)}
                  </p>
                </div>
                <Badge tone={event.severity === "critical" ? "danger" : event.severity === "warning" ? "warning" : "info"}>
                  {event.severity}
                </Badge>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
