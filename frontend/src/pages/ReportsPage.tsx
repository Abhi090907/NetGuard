import { Link } from "react-router-dom";
import { FileText } from "lucide-react";

import {
  Badge,
  Card,
  CardHeader,
  EmptyState,
  ErrorState,
  Skeleton,
  strengthTone,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatDateTime, formatDuration, formatNumber } from "@/lib/format";

export default function ReportsPage() {
  const state = useApi(() => api.reports({ limit: 50 }), [], { refreshIntervalMs: 30_000 });

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Diagnostic reports"
          subtitle="Every investigation produces a report: the window, the parameters, the summary and the evidence strength of the conclusions"
          actions={
            <Link to="/diagnostics" className="btn-ghost text-xs">
              Run a new investigation
            </Link>
          }
        />
        {state.loading ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 5 }).map((_, i) => (
              <Skeleton key={i} className="h-16 w-full" />
            ))}
          </div>
        ) : state.error ? (
          <ErrorState error={state.error} onRetry={state.refetch} />
        ) : (state.data?.items.length ?? 0) === 0 ? (
          <EmptyState
            icon={FileText}
            title="No reports yet"
            hint="Reports are created when you run an investigation from the Diagnostics page."
            action={
              <Link to="/diagnostics" className="btn-primary mt-1 text-xs">
                Go to Diagnostics
              </Link>
            }
          />
        ) : (
          <div className="divide-y divide-white/5">
            {state.data!.items.map((report) => (
              <Link
                key={report.id}
                to={`/reports/${report.id}`}
                className="group flex flex-wrap items-center gap-3 px-5 py-4 transition-colors hover:bg-white/[0.02]"
              >
                <div className="flex h-10 w-10 flex-none items-center justify-center rounded-xl border border-white/10 bg-white/5">
                  <FileText className="h-4.5 w-4.5 text-brand-300" />
                </div>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium text-mist-100 group-hover:text-brand-200">
                    {report.summary || `Report ${report.id.slice(0, 8)}`}
                  </p>
                  <p className="mt-0.5 text-[11px] text-mist-500">
                    window {formatDuration(report.window_seconds)} ·{" "}
                    {formatDateTime(report.generated_at)} ·{" "}
                    {formatNumber(report.finding_count)} finding(s) ·{" "}
                    {formatNumber(report.device_ids.length)} device(s)
                  </p>
                </div>
                <Badge tone={strengthTone(report.evidence_strength)}>
                  {report.evidence_strength} strength
                </Badge>
              </Link>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
