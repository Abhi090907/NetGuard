import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Copy, RotateCw } from "lucide-react";

import { FindingsTable } from "@/components/domain";
import {
  Badge,
  Card,
  CardHeader,
  ErrorState,
  Skeleton,
  Spinner,
  strengthTone,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatDateTime, formatDuration } from "@/lib/format";

export default function ReportDetailPage() {
  const { reportId = "" } = useParams();
  const [copied, setCopied] = useState(false);
  const [reproducing, setReproducing] = useState(false);
  const [reproduceResult, setReproduceResult] = useState<{
    identical: boolean;
    summary: string;
  } | null>(null);
  const [reproduceError, setReproduceError] = useState<Error | null>(null);

  const state = useApi(() => api.report(reportId), [reportId]);

  const copySummary = async () => {
    if (!state.data) return;
    try {
      await navigator.clipboard.writeText(state.data.summary);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Clipboard unavailable (permissions) — silently ignore.
    }
  };

  const reproduce = () => {
    setReproducing(true);
    setReproduceError(null);
    setReproduceResult(null);
    api
      .reproduceReport(reportId)
      .then((result) => {
        const identical = result.report.summary === state.data?.summary;
        setReproduceResult({ identical, summary: result.report.summary });
      })
      .catch((err: unknown) =>
        setReproduceError(err instanceof Error ? err : new Error(String(err))),
      )
      .finally(() => setReproducing(false));
  };

  if (state.loading && !state.data) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-36 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (state.error || !state.data) {
    return (
      <Card>
        <ErrorState
          error={state.error ?? new Error("Report not found")}
          onRetry={state.refetch}
        />
      </Card>
    );
  }

  const report = state.data;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <Link to="/reports" className="btn-ghost px-2.5 py-2" aria-label="Back to reports">
          <ArrowLeft className="h-4 w-4" />
        </Link>
        <h2 className="min-w-0 flex-1 truncate text-lg font-semibold text-mist-100">
          Diagnostic report
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="btn-ghost text-xs" onClick={copySummary}>
            <Copy className="h-3.5 w-3.5" />
            {copied ? "Copied" : "Copy summary"}
          </button>
          <button
            type="button"
            className="btn-primary text-xs"
            onClick={reproduce}
            disabled={reproducing}
            title="Re-runs the exact same parameters and reports the outcome"
          >
            {reproducing ? <Spinner className="h-3.5 w-3.5" /> : <RotateCw className="h-3.5 w-3.5" />}
            Reproduce
          </button>
        </div>
      </div>

      {reproduceError ? (
        <div className="rounded-xl border border-red-400/25 bg-red-400/10 px-4 py-3">
          <p className="text-xs font-medium text-red-200">Reproduction failed</p>
          <p className="mt-1 text-xs text-red-300/80">{reproduceError.message}</p>
        </div>
      ) : null}
      {reproduceResult ? (
        <div
          className={`rounded-xl border px-4 py-3 text-xs ${
            reproduceResult.identical
              ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-200"
              : "border-amber-400/25 bg-amber-400/10 text-amber-200"
          }`}
        >
          {reproduceResult.identical
            ? "Reproduction confirms: the same parameters over the same window produce the same report."
            : "Reproduction produced a different summary — new monitoring data has arrived since the original run. Compare:"}
          {!reproduceResult.identical ? (
            <p className="mt-2 whitespace-pre-wrap text-mist-300">{reproduceResult.summary}</p>
          ) : null}
        </div>
      ) : null}

      <Card>
        <div className="grid grid-cols-2 gap-x-6 gap-y-4 p-5 text-sm md:grid-cols-4">
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Generated</p>
            <p className="mt-1 text-mist-100">{formatDateTime(report.generated_at)}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Evaluation window</p>
            <p className="mt-1 text-mist-100">{formatDuration(report.window_seconds)}</p>
            <p className="text-[11px] text-mist-500">
              {formatDateTime(report.window_start)} → {formatDateTime(report.window_end)}
            </p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Findings</p>
            <p className="mt-1 font-mono text-mist-100">{report.finding_count}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wider text-mist-500">
              Evidence strength
            </p>
            <div className="mt-1.5">
              <Badge tone={strengthTone(report.evidence_strength)}>
                {report.evidence_strength}
              </Badge>
            </div>
          </div>
          <div className="col-span-2 md:col-span-4">
            <p className="text-[11px] uppercase tracking-wider text-mist-500">Summary</p>
            <p className="mt-1.5 whitespace-pre-wrap text-sm leading-relaxed text-mist-200">
              {report.summary}
            </p>
          </div>
        </div>
        {report.limitations.length > 0 ? (
          <div className="border-t border-white/5 px-5 py-4">
            <p className="text-[11px] uppercase tracking-wider text-mist-500">
              Stated limitations
            </p>
            <ul className="mt-2 list-inside list-disc space-y-1 text-xs leading-relaxed text-mist-400">
              {report.limitations.map((limitation) => (
                <li key={limitation}>{limitation}</li>
              ))}
            </ul>
          </div>
        ) : null}
        <div className="border-t border-white/5 px-5 py-4">
          <p className="mb-2 text-[11px] uppercase tracking-wider text-mist-500">
            Exact parameters (reproducible)
          </p>
          <pre className="max-h-56 overflow-auto whitespace-pre-wrap rounded-lg border border-white/5 bg-ink-950/60 p-3 font-mono text-[11px] leading-relaxed text-mist-300">
            {JSON.stringify(report.parameters, null, 2)}
          </pre>
        </div>
      </Card>

      <Card>
        <CardHeader
          title="Findings in this report"
          subtitle="Open a finding to inspect its cited observations and the reasoning behind it"
        />
        <FindingsTable findings={report.findings} showDevice />
      </Card>
    </div>
  );
}
