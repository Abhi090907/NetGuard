import { Link } from "react-router-dom";
import { Database, FlaskConical, ScanSearch, Settings as SettingsIcon, ShieldCheck } from "lucide-react";

import { Badge, Card, CardHeader, ErrorState, Skeleton } from "@/components/ui/primitives";
import { useConnectionContext } from "@/context/connection";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";

/**
 * Settings = the platform's own runtime configuration, read-only. The backend
 * has no config-write API (it is configured via backend/.env), so this page
 * shows the truth of what is running instead of fake toggles.
 */
export default function SettingsPage() {
  const connection = useConnectionContext();
  const readiness = useApi(() => api.readiness(), [], { refreshIntervalMs: 30_000 });
  const monitoring = useApi(() => api.monitoringStatus(), [], { refreshIntervalMs: 30_000 });
  const discovery = useApi(() => api.discoveryStatus(), [], { refreshIntervalMs: 30_000 });

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Platform status"
          subtitle="Read-only view of the running API — configuration lives in backend/.env and changes take effect on restart"
        />
        {readiness.loading ? (
          <div className="grid gap-4 p-5 sm:grid-cols-2 lg:grid-cols-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-20 w-full" />
            ))}
          </div>
        ) : readiness.error ? (
          <ErrorState error={readiness.error} onRetry={readiness.refetch} />
        ) : readiness.data ? (
          <div className="grid gap-4 p-5 sm:grid-cols-2 lg:grid-cols-4">
            <Info
              icon={SettingsIcon}
              label="Service"
              value={readiness.data.service}
              detail={`version ${readiness.data.version}`}
              badge={
                <Badge tone={readiness.data.status === "ready" ? "success" : "warning"}>
                  {readiness.data.status}
                </Badge>
              }
            />
            <Info
              icon={Database}
              label="Database"
              value={readiness.data.database.status === "up" ? "up" : "down"}
              detail={readiness.data.database.detail ?? undefined}
              badge={
                <Badge tone={readiness.data.database.status === "up" ? "success" : "danger"}>
                  {readiness.data.database.status}
                </Badge>
              }
            />
            <Info
              icon={ShieldCheck}
              label="Environment"
              value={readiness.data.environment}
              detail={
                readiness.data.discovered_partitions !== undefined
                  ? `${readiness.data.discovered_partitions} discovered partition(s)`
                  : undefined
              }
            />
            <Info
              icon={ScanSearch}
              label="API connection"
              value={connection.state}
              detail={connection.detail ?? undefined}
              badge={
                <Badge
                  tone={
                    connection.state === "online"
                      ? "success"
                      : connection.state === "offline"
                        ? "danger"
                        : "neutral"
                  }
                >
                  {connection.state}
                </Badge>
              }
            />
          </div>
        ) : null}
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader
            title="Monitoring"
            actions={
              monitoring.data?.simulated ? (
                <Badge tone="violet">
                  <FlaskConical className="h-3 w-3" />
                  simulated
                </Badge>
              ) : null
            }
          />
          {monitoring.loading ? (
            <div className="p-5">
              <Skeleton className="h-28 w-full" />
            </div>
          ) : monitoring.error ? (
            <ErrorState error={monitoring.error} onRetry={monitoring.refetch} />
          ) : monitoring.data ? (
            <dl className="divide-y divide-white/5 text-xs">
              <Row k="Mode" v={monitoring.data.mode} />
              <Row k="Enabled" v={monitoring.data.enabled ? "yes" : "no"} />
              <Row k="Interval" v={`${monitoring.data.interval_seconds}s`} />
              <Row k="Probe timeout" v={`${monitoring.data.timeout_ms} ms`} />
              <Row k="Ping count" v={String(monitoring.data.ping_count)} />
              <Row k="Implicit ICMP target" v={monitoring.data.implicit_icmp ? "yes" : "no"} />
              <Row
                k="Thresholds"
                v={`latency ${monitoring.data.thresholds.latency_warning_ms} ms · loss ${monitoring.data.thresholds.packet_loss_warning_pct}% · fail ${monitoring.data.thresholds.failure_threshold} / recover ${monitoring.data.thresholds.recovery_threshold}`}
              />
            </dl>
          ) : null}
          <p className="border-t border-white/5 px-5 py-3 text-[11px] leading-relaxed text-mist-500">
            Change via backend/.env (MONITORING_*) and restart the API. See the README for the
            full list.
          </p>
        </Card>

        <Card>
          <CardHeader
            title="Discovery"
            actions={
              discovery.data?.simulated ? (
                <Badge tone="violet">
                  <FlaskConical className="h-3 w-3" />
                  simulated
                </Badge>
              ) : null
            }
          />
          {discovery.loading ? (
            <div className="p-5">
              <Skeleton className="h-28 w-full" />
            </div>
          ) : discovery.error ? (
            <ErrorState error={discovery.error} onRetry={discovery.refetch} />
          ) : discovery.data ? (
            <dl className="divide-y divide-white/5 text-xs">
              <Row k="Mode" v={discovery.data.mode} />
              <Row k="Enabled" v={discovery.data.enabled ? "yes" : "no"} />
              <Row k="Network range" v={discovery.data.network_cidr ?? "not set"} />
              <Row k="Fixture" v={discovery.data.fixture ?? "—"} />
              <Row k="Blocker" v={discovery.data.blocker ?? "none"} />
            </dl>
          ) : null}
          <p className="border-t border-white/5 px-5 py-3 text-[11px] leading-relaxed text-mist-500">
            Set NETWORK_CIDR to a range you own to scan a real LAN; without it, discovery runs
            against the bundled fixture. See the Discovery page to run a scan.{" "}
            <Link to="/discovery" className="text-brand-300 hover:underline">
              Open Discovery
            </Link>
          </p>
        </Card>
      </div>
    </div>
  );
}

function Info({
  icon: Icon,
  label,
  value,
  detail,
  badge,
}: {
  icon: typeof Database;
  label: string;
  value: string;
  detail?: string;
  badge?: React.ReactNode;
}) {
  return (
    <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
      <div className="flex items-center justify-between">
        <p className="text-[11px] uppercase tracking-wider text-mist-500">{label}</p>
        {badge}
      </div>
      <p className="mt-1.5 truncate text-sm font-medium text-mist-100">{value}</p>
      {detail ? <p className="mt-0.5 truncate text-[11px] text-mist-500">{detail}</p> : null}
      <Icon className="mt-3 h-4 w-4 text-mist-600" />
    </div>
  );
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <div className="flex items-start justify-between gap-4 px-5 py-2.5">
      <dt className="flex-none text-mist-500">{k}</dt>
      <dd className="text-right font-mono text-mist-200">{v}</dd>
    </div>
  );
}
