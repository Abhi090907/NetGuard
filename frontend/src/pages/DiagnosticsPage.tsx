import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Crosshair, FileText, Play } from "lucide-react";

import { FindingsTable } from "@/components/domain";
import {
  Card,
  CardHeader,
  ErrorState,
  Skeleton,
  Spinner,
  Toggle,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import type { FindingCategory, StatementType } from "@/types/api";

const CATEGORY_OPTIONS: Array<{ value: FindingCategory | "all"; label: string }> = [
  { value: "all", label: "All categories" },
  { value: "device", label: "Device" },
  { value: "service", label: "Service" },
  { value: "network", label: "Network" },
];

const STATEMENT_OPTIONS: Array<{ value: StatementType | "all"; label: string }> = [
  { value: "all", label: "Facts + hypotheses" },
  { value: "observed_fact", label: "Observed facts only" },
  { value: "hypothesis", label: "Hypotheses only" },
];

const WINDOW_OPTIONS = [
  { seconds: 3600, label: "Last hour" },
  { seconds: 21600, label: "Last 6 hours" },
  { seconds: 86400, label: "Last 24 hours" },
];

export default function DiagnosticsPage() {
  const [searchParams] = useSearchParams();
  const preselectedDevice = searchParams.get("device_id") ?? "";

  const devicesState = useApi(() => api.devices({ limit: 200 }), []);

  // investigation form state
  const [selectedDevices, setSelectedDevices] = useState<string[]>(preselectedDevice ? [preselectedDevice] : []);
  const [windowSeconds, setWindowSeconds] = useState(21600);
  const [createIncidents, setCreateIncidents] = useState(true);
  const [autoResolve, setAutoResolve] = useState(false);
  const [investigating, setInvestigating] = useState(false);
  const [investigationError, setInvestigationError] = useState<Error | null>(null);
  const [lastReport, setLastReport] = useState<{
    id: string;
    summary: string;
    evidenceStrength: string;
    findingCount: number;
  } | null>(null);

  // findings browser state
  const [category, setCategory] = useState<FindingCategory | "all">("all");
  const [statement, setStatement] = useState<StatementType | "all">("all");

  const findingsState = useApi(
    () =>
      api.findings({
        category: category === "all" ? undefined : category,
        statement_type: statement === "all" ? undefined : statement,
        limit: 100,
      }),
    [category, statement],
    { refreshIntervalMs: 30_000 },
  );

  const runInvestigation = () => {
    setInvestigating(true);
    setInvestigationError(null);
    setLastReport(null);
    api
      .investigate({
        device_ids: selectedDevices.length > 0 ? selectedDevices : null,
        window_seconds: windowSeconds,
        create_incidents: createIncidents,
        auto_resolve: autoResolve,
      })
      .then((result) => {
        setLastReport({
          id: result.report.id,
          summary: result.report.summary,
          evidenceStrength: result.report.evidence_strength,
          findingCount: result.findings.length,
        });
        findingsState.refetch();
      })
      .catch((err: unknown) =>
        setInvestigationError(err instanceof Error ? err : new Error(String(err))),
      )
      .finally(() => setInvestigating(false));
  };

  const counts = useMemo(() => {
    const items = findingsState.data?.items ?? [];
    return {
      total: items.length,
      facts: items.filter((f) => f.statement_type === "observed_fact").length,
      hypotheses: items.filter((f) => f.statement_type === "hypothesis").length,
      unknown: items.filter((f) => f.statement_type === "unknown").length,
    };
  }, [findingsState.data]);

  return (
    <div className="space-y-5">
      <div className="grid gap-4 xl:grid-cols-3">
        {/* Investigation form */}
        <Card>
          <CardHeader
            title="Run an investigation"
            subtitle="Re-evaluates all diagnostic rules over a time window — synchronous, read-only, reproducible"
          />
          <div className="space-y-4 px-5 py-4">
            <div>
              <p className="mb-1.5 text-[11px] uppercase tracking-wider text-mist-500">
                Scope ({selectedDevices.length} device(s))
              </p>
              <div className="flex flex-wrap gap-1.5">
                {(devicesState.data?.items ?? []).map((device) => {
                  const selected = selectedDevices.includes(device.id);
                  return (
                    <button
                      key={device.id}
                      type="button"
                      onClick={() =>
                        setSelectedDevices((current) =>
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
              <p className="mt-1.5 text-[11px] text-mist-600">
                Empty scope = whole network.
              </p>
            </div>

            <div>
              <label htmlFor="window" className="mb-1.5 block text-[11px] uppercase tracking-wider text-mist-500">
                Evaluation window
              </label>
              <select
                id="window"
                className="input-dark"
                value={windowSeconds}
                onChange={(event) => setWindowSeconds(Number(event.target.value))}
              >
                {WINDOW_OPTIONS.map((option) => (
                  <option key={option.seconds} value={option.seconds}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-2.5 border-t border-white/5 pt-4">
              <label className="flex items-center justify-between text-xs text-mist-300">
                Create incidents from findings
                <Toggle checked={createIncidents} onChange={setCreateIncidents} label="Create incidents" />
              </label>
              <label className="flex items-center justify-between text-xs text-mist-300">
                Auto-resolve cleared incidents
                <Toggle checked={autoResolve} onChange={setAutoResolve} label="Auto resolve" />
              </label>
            </div>

            <button
              type="button"
              className="btn-primary w-full text-xs"
              onClick={runInvestigation}
              disabled={investigating}
            >
              {investigating ? <Spinner className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {investigating ? "Investigating…" : "Run investigation"}
            </button>

            {investigationError ? (
              <div className="rounded-xl border border-red-400/25 bg-red-400/10 px-4 py-3">
                <p className="text-xs font-medium text-red-200">Investigation failed</p>
                <p className="mt-1 text-xs text-red-300/80">{investigationError.message}</p>
              </div>
            ) : null}

            {lastReport ? (
              <div className="rounded-xl border border-emerald-400/20 bg-emerald-400/5 px-4 py-3">
                <p className="text-xs font-medium text-emerald-200">
                  Report generated · {lastReport.findingCount} finding(s) · strength{" "}
                  {lastReport.evidenceStrength}
                </p>
                <p className="mt-1 text-xs leading-relaxed text-mist-300">{lastReport.summary}</p>
                <Link
                  to={`/reports/${lastReport.id}`}
                  className="mt-2 inline-flex items-center gap-1.5 text-xs text-brand-300 hover:underline"
                >
                  <FileText className="h-3.5 w-3.5" />
                  Open full report
                </Link>
              </div>
            ) : null}
          </div>
        </Card>

        {/* Findings browser */}
        <Card className="xl:col-span-2">
          <CardHeader
            title="Findings"
            subtitle="Every finding is typed: an observed fact, a hypothesis, or 'insufficient evidence' — with the evidence strength it deserves"
            actions={
              <div className="flex gap-2">
                <select
                  className="input-dark w-36 py-1.5 text-xs"
                  value={category}
                  onChange={(event) => setCategory(event.target.value as typeof category)}
                  aria-label="Filter by category"
                >
                  {CATEGORY_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
                <select
                  className="input-dark w-40 py-1.5 text-xs"
                  value={statement}
                  onChange={(event) => setStatement(event.target.value as typeof statement)}
                  aria-label="Filter by statement type"
                >
                  {STATEMENT_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </div>
            }
          />
          {findingsState.loading ? (
            <div className="space-y-2 p-4">
              {Array.from({ length: 4 }).map((_, i) => (
                <Skeleton key={i} className="h-16 w-full" />
              ))}
            </div>
          ) : findingsState.error ? (
            <ErrorState error={findingsState.error} onRetry={findingsState.refetch} />
          ) : (
            <>
              <div className="flex flex-wrap gap-4 border-b border-white/5 px-5 py-3 text-[11px] text-mist-500">
                <span>
                  <span className="font-mono text-mist-200">{counts.total}</span> findings
                </span>
                <span>
                  <span className="font-mono text-emerald-300">{counts.facts}</span> observed facts
                </span>
                <span>
                  <span className="font-mono text-amber-300">{counts.hypotheses}</span> hypotheses
                </span>
                <span>
                  <span className="font-mono text-mist-400">{counts.unknown}</span> insufficient
                  evidence
                </span>
              </div>
              <FindingsTable findings={findingsState.data?.items ?? []} />
            </>
          )}
        </Card>
      </div>

      <div className="flex items-start gap-2 text-[11px] leading-relaxed text-mist-600">
        <Crosshair className="mt-0.5 h-3.5 w-3.5 flex-none" />
        <p>
          Findings are reproducible: the same inputs over the same window produce the same
          findings. Each finding cites the exact observations that support it, lists alternatives
          and states its limitations. Severity and evidence strength are separate axes — a
          critical-severity claim with low evidence strength says exactly that.
        </p>
      </div>
    </div>
  );
}
