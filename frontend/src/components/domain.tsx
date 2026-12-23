import { Link } from "react-router-dom";

import {
  Badge,
  EmptyState,
  Skeleton,
  eventSeverityTone,
  incidentSeverityTone,
  incidentStatusTone,
  statementTone,
  strengthTone,
} from "@/components/ui/primitives";
import { formatNumber, formatTime, shortId } from "@/lib/format";
import type {
  DeviceRead,
  EventRead,
  FindingSummary,
  IncidentRead,
  StatementType,
} from "@/types/api";

const STATEMENT_LABELS: Record<StatementType, string> = {
  observed_fact: "Observed fact",
  hypothesis: "Hypothesis",
  unknown: "Insufficient evidence",
};

/** Chips that keep "fact vs hypothesis" and evidence strength visible everywhere. */
export function FindingChips({ finding }: { finding: FindingSummary }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Badge tone={statementTone(finding.statement_type)}>
        {STATEMENT_LABELS[finding.statement_type]}
      </Badge>
      <Badge tone={strengthTone(finding.evidence_strength)}>
        {finding.evidence_strength} evidence
      </Badge>
      <Badge tone={incidentSeverityTone(finding.severity)}>{finding.severity}</Badge>
    </div>
  );
}

export function IncidentChips({ incident }: { incident: IncidentRead }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Badge tone={incidentStatusTone(incident.status)}>{incident.status}</Badge>
      <Badge tone={incidentSeverityTone(incident.severity)}>{incident.severity}</Badge>
      <Badge tone="neutral">{incident.group_class}</Badge>
    </div>
  );
}

/**
 * Findings table with evidence-honesty chips. Rows link to the finding detail
 * page, where the cited observations live.
 */
export function FindingsTable({
  findings,
  loading = false,
  showDevice = true,
}: {
  findings: FindingSummary[];
  loading?: boolean;
  showDevice?: boolean;
}) {
  if (loading) {
    return (
      <div className="space-y-2 p-4">
        {Array.from({ length: 3 }).map((_, index) => (
          <Skeleton key={index} className="h-14 w-full" />
        ))}
      </div>
    );
  }

  if (findings.length === 0) {
    return (
      <EmptyState
        title="No findings"
        hint="Run an investigation or a monitoring cycle to produce evidence-based findings."
      />
    );
  }

  return (
    <div className="divide-y divide-white/5">
      {findings.map((finding) => (
        <Link
          key={finding.id}
          to={`/findings/${finding.id}`}
          className="block px-5 py-4 transition-colors hover:bg-white/[0.03]"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] text-mist-500">{shortId(finding.id)}</span>
            <span className="text-sm font-medium text-mist-100">{finding.title}</span>
            {showDevice && finding.device_label ? (
              <span className="text-xs text-mist-500">· {finding.device_label}</span>
            ) : null}
            <span className="ml-auto text-[11px] text-mist-500">
              {formatNumber(finding.observation_count)} observation(s)
            </span>
          </div>
          <p className="mt-1.5 text-xs leading-relaxed text-mist-400">{finding.observed}</p>
          <div className="mt-2.5">
            <FindingChips finding={finding} />
          </div>
        </Link>
      ))}
    </div>
  );
}

/** Compact monitoring-event table used by several pages. */
export function EventsTable({
  events,
  deviceById,
  loading = false,
  limit = 12,
}: {
  events: EventRead[];
  deviceById?: Map<string, DeviceRead>;
  loading?: boolean;
  limit?: number;
}) {
  if (loading) {
    return (
      <div className="space-y-2 p-4">
        {Array.from({ length: 4 }).map((_, index) => (
          <Skeleton key={index} className="h-9 w-full" />
        ))}
      </div>
    );
  }

  if (events.length === 0) {
    return (
      <EmptyState
        title="No events yet"
        hint="Monitoring events appear here after a cycle observes a change — an outage, a recovery, high latency or packet loss."
      />
    );
  }

  const shown = events.slice(0, limit);
  return (
    <div className="divide-y divide-white/5">
      {shown.map((event) => {
        const device = event.device_id ? deviceById?.get(event.device_id) : undefined;
        return (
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
              <p className="truncate text-xs leading-relaxed text-mist-200" title={event.message}>
                {event.message}
              </p>
              <p className="mt-0.5 text-[11px] text-mist-500">
                <span className="font-mono">{event.event_type}</span>
                {device ? <span> · {device.display_name}</span> : null}
                {event.source ? <span> · via {event.source}</span> : null}
              </p>
            </div>
            <div className="flex flex-none flex-col items-end gap-1">
              <span className="text-[11px] text-mist-400">{formatTime(event.occurred_at)}</span>
              <Badge tone={eventSeverityTone(event.severity)} className="px-2 py-0 text-[10px]">
                {event.severity}
              </Badge>
            </div>
          </div>
        );
      })}
    </div>
  );
}
