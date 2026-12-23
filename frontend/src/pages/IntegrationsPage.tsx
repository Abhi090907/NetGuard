import { Link } from "react-router-dom";
import { Bell, Calendar, FileText, Link2, Mail, Plug } from "lucide-react";

import { Badge, Card, CardHeader, EmptyState } from "@/components/ui/primitives";
import { useConnectionContext } from "@/context/connection";
import { useApi } from "@/hooks/useApi";
import { api } from "@/lib/api";

/**
 * Honest status page for the integration surface that exists today (the local
 * HTTP API) plus clearly-labelled planned channels.
 */
export default function IntegrationsPage() {
  const connection = useConnectionContext();
  const readiness = useApi(() => api.readiness(), [], { refreshIntervalMs: 30_000 });

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Integrations"
          subtitle="What the platform exposes and consumes today — and what is planned"
        />
        <div className="space-y-4 px-5 py-5">
          {/* The one real integration: the local API */}
          <div className="rounded-xl border border-emerald-400/20 bg-emerald-400/5 p-4">
            <div className="flex flex-wrap items-center gap-2">
              <Link2 className="h-4 w-4 text-emerald-300" />
              <p className="text-sm font-medium text-mist-100">HTTP API (this dashboard)</p>
              <Badge tone="success">live</Badge>
            </div>
            <p className="mt-2 text-xs leading-relaxed text-mist-400">
              The dashboard talks to the NetGuard API at <code className="font-mono text-mist-200">/api/v1</code>{" "}
              (proxied by Vite in development). Version{" "}
              <span className="font-mono text-mist-200">{readiness.data?.version ?? "—"}</span>,
              environment{" "}
              <span className="font-mono text-mist-200">{readiness.data?.environment ?? "—"}</span>.
              Current status:{" "}
              <span
                className={
                  connection.state === "online"
                    ? "text-emerald-300"
                    : connection.state === "offline"
                      ? "text-red-300"
                      : "text-mist-400"
                }
              >
                {connection.state === "online"
                  ? `online (${connection.detail ?? "database ok"})`
                  : connection.state === "offline"
                    ? "offline"
                    : "checking…"}
              </span>
            </p>
          </div>

          {/* Planned channels */}
          <div className="grid gap-3 md:grid-cols-2">
            <PlannedChannel
              icon={Bell}
              name="Alert channel (e.g. webhooks / chat bots)"
              note="Push incident-opened and recovered notifications out. Not implemented — incidents are browsed in the dashboard today."
            />
            <PlannedChannel
              icon={Calendar}
              name="Scheduling / calendar"
              note="Maintainance-window awareness so diagnostics can flag 'expected' outages. Not implemented."
            />
            <PlannedChannel
              icon={Mail}
              name="Email reporting"
              note="Scheduled digest of incidents and availability. Not implemented — reports are browsable in the Reports section."
            />
            <PlannedChannel
              icon={FileText}
              name="Ticket export"
              note="Export an incident with its findings and evidence to an external tracker. Not implemented."
            />
          </div>

          <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
            <p className="text-xs leading-relaxed text-mist-400">
              Design rule: every future integration is read-most. NetGuard never pushes
              destructive actions through an integration without the same approval gates that
              the automation subsystem will enforce.
            </p>
            <Link
              to="/settings"
              className="mt-2 inline-block text-xs text-brand-300 hover:underline"
            >
              See platform settings →
            </Link>
          </div>
        </div>
      </Card>

      <Card>
        <EmptyState
          icon={Plug}
          title="No external channels connected"
          hint="All operational visibility is in-product today. External channels arrive with the automation phase."
        />
      </Card>
    </div>
  );
}

function PlannedChannel({
  icon: Icon,
  name,
  note,
}: {
  icon: typeof Bell;
  name: string;
  note: string;
}) {
  return (
    <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
      <div className="flex items-center gap-2">
        <Icon className="h-4 w-4 text-mist-500" />
        <p className="text-sm text-mist-200">{name}</p>
        <Badge tone="neutral" className="ml-auto">
          planned
        </Badge>
      </div>
      <p className="mt-2 text-xs leading-relaxed text-mist-500">{note}</p>
    </div>
  );
}
