import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Eye, Lightbulb, HelpCircle } from "lucide-react";

import {
  Badge,
  Card,
  CardHeader,
  ErrorState,
  Skeleton,
  incidentSeverityTone,
  statementTone,
  strengthTone,
} from "@/components/ui/primitives";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { formatDateTime, formatNumber } from "@/lib/format";

export default function FindingDetailPage() {
  const { findingId = "" } = useParams();
  const findingState = useApi(() => api.finding(findingId), [findingId]);
  const evidenceState = useApi(() => api.findingEvidence(findingId, { limit: 100 }), [findingId]);

  if (findingState.loading && !findingState.data) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-72" />
        <Skeleton className="h-40 w-full" />
        <Skeleton className="h-60 w-full" />
      </div>
    );
  }

  if (findingState.error || !findingState.data) {
    return (
      <Card>
        <ErrorState
          error={findingState.error ?? new Error("Finding not found")}
          onRetry={findingState.refetch}
        />
      </Card>
    );
  }

  const finding = findingState.data;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <Link
          to={finding.incident_id ? `/incidents/${finding.incident_id}` : "/diagnostics"}
          className="btn-ghost px-2.5 py-2"
          aria-label="Back"
        >
          <ArrowLeft className="h-4 w-4" />
        </Link>
        <h2 className="min-w-0 flex-1 truncate text-lg font-semibold text-mist-100">
          {finding.title}
        </h2>
      </div>

      <Card className="p-5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={statementTone(finding.statement_type)}>
            {finding.statement_type === "observed_fact" ? (
              <Eye className="h-3 w-3" />
            ) : finding.statement_type === "hypothesis" ? (
              <Lightbulb className="h-3 w-3" />
            ) : (
              <HelpCircle className="h-3 w-3" />
            )}
            {finding.statement_type === "observed_fact"
              ? "Observed fact"
              : finding.statement_type === "hypothesis"
                ? "Hypothesis"
                : "Insufficient evidence"}
          </Badge>
          <Badge tone={strengthTone(finding.evidence_strength)}>
            {finding.evidence_strength} evidence
          </Badge>
          <Badge tone={incidentSeverityTone(finding.severity)}>{finding.severity}</Badge>
          <Badge tone="neutral">{finding.category}</Badge>
          <Badge tone="brand">
            rule <span className="font-mono">{finding.rule_id}</span>
          </Badge>
        </div>

        <div className="mt-5 grid gap-5 lg:grid-cols-2">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
              What was observed
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-mist-200">{finding.observed}</p>

            {finding.interpretation ? (
              <>
                <p className="mt-5 text-[11px] font-semibold uppercase tracking-wider text-mist-400">
                  Interpretation
                </p>
                <p className="mt-1.5 text-sm leading-relaxed text-mist-300">
                  {finding.interpretation}
                </p>
              </>
            ) : null}
          </div>

          <div className="space-y-5">
            {finding.alternatives.length > 0 ? (
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-wider text-mist-400">
                  Alternative explanations
                </p>
                <ul className="mt-1.5 list-inside list-disc space-y-1 text-sm leading-relaxed text-mist-300">
                  {finding.alternatives.map((alternative) => (
                    <li key={alternative}>{alternative}</li>
                  ))}
                </ul>
              </div>
            ) : null}

            {finding.next_checks.length > 0 ? (
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-wider text-mist-400">
                  Next checks
                </p>
                <ul className="mt-1.5 list-inside list-disc space-y-1 text-sm leading-relaxed text-mist-300">
                  {finding.next_checks.map((check) => (
                    <li key={check}>{check}</li>
                  ))}
                </ul>
              </div>
            ) : null}

            {finding.limitations.length > 0 ? (
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-wider text-mist-400">
                  Limitations
                </p>
                <ul className="mt-1.5 list-inside list-disc space-y-1 text-sm leading-relaxed text-mist-400">
                  {finding.limitations.map((limitation) => (
                    <li key={limitation}>{limitation}</li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        </div>

        <div className="mt-6 grid grid-cols-2 gap-x-6 gap-y-3 border-t border-white/5 pt-4 text-xs md:grid-cols-4">
          <Meta label="Device" value={finding.device_label ?? "—"} />
          <Meta label="Observations" value={formatNumber(finding.observation_count)} />
          <Meta
            label="First observed"
            value={finding.first_observed_at ? formatDateTime(finding.first_observed_at) : "—"}
          />
          <Meta
            label="Last observed"
            value={finding.last_observed_at ? formatDateTime(finding.last_observed_at) : "—"}
          />
        </div>
      </Card>

      <Card>
        <CardHeader
          title="Cited observations"
          subtitle="The raw evidence behind this finding — events, metric rows and device facts, in observation order"
        />
        {evidenceState.loading ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-12 w-full" />
            ))}
          </div>
        ) : evidenceState.error ? (
          <ErrorState error={evidenceState.error} onRetry={evidenceState.refetch} />
        ) : (evidenceState.data?.items.length ?? 0) === 0 ? (
          <div className="px-5 py-12 text-center text-xs text-mist-500">
            No stored observations for this finding.
          </div>
        ) : (
          <div className="divide-y divide-white/5">
            {evidenceState.data!.items.map((evidence) => (
              <div key={evidence.id} className="flex items-start gap-3 px-5 py-3.5">
                <span
                  className={`dot mt-1.5 ${
                    evidence.kind === "event"
                      ? "bg-sky-400"
                      : evidence.kind === "metric"
                        ? "bg-violet-400"
                        : "bg-emerald-400"
                  }`}
                />
                <div className="min-w-0 flex-1">
                  <p className="text-xs leading-relaxed text-mist-200">{evidence.summary}</p>
                  <p className="mt-0.5 text-[11px] text-mist-500">
                    <span className="font-mono">{evidence.kind}</span>
                    {evidence.device_label ? ` · ${evidence.device_label}` : null} ·{" "}
                    {formatDateTime(evidence.observed_at)}
                  </p>
                </div>
                <div className="flex-none text-right">
                  {evidence.value !== null ? (
                    <p className="font-mono text-xs text-mist-100">
                      {evidence.value.toLocaleString(undefined, { maximumFractionDigits: 2 })}
                      {evidence.unit ? ` ${evidence.unit}` : ""}
                    </p>
                  ) : null}
                  <Badge tone="neutral" className="mt-1 px-2 py-0 text-[10px]">
                    {evidence.kind}
                  </Badge>
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-[11px] uppercase tracking-wider text-mist-500">{label}</p>
      <p className="mt-0.5 text-mist-200">{value}</p>
    </div>
  );
}
