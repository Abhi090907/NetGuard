import { Link } from "react-router-dom";
import { Lock, Network } from "lucide-react";

import { Badge, Card, CardHeader, EmptyState } from "@/components/ui/primitives";

/**
 * Honest placeholder: the automation subsystem (approval gates, actions) is
 * planned work, not a built feature. The page explains what will exist and
 * where the boundary of approved actions lives, instead of pretending.
 */
export default function AutomationsPage() {
  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title="Automations"
          subtitle="Planned subsystem — not yet implemented in the backend"
          actions={<Badge tone="warning">planned</Badge>}
        />
        <div className="px-5 py-6">
          <div className="mb-6 flex items-start gap-3 rounded-xl border border-amber-400/20 bg-amber-400/5 px-4 py-3">
            <Lock className="mt-0.5 h-4 w-4 flex-none text-amber-300" />
            <p className="text-xs leading-relaxed text-amber-200/90">
              This section is intentionally empty rather than faked. No automation API exists in
              the backend today, so there is nothing to list, schedule or trigger. When the
              subsystem lands, this page becomes the home for automation rules and their audit
              trail.
            </p>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
              <p className="text-sm font-medium text-mist-100">What is planned</p>
              <ul className="mt-2 space-y-1.5 text-xs leading-relaxed text-mist-400">
                <li>• Rule definitions: condition (event/condition) → approved action</li>
                <li>• A strict allow-list of approved actions on the home LAN</li>
                <li>• Mandatory human approval gates for every execution</li>
                <li>• A full, immutable audit trail of requests and executions</li>
              </ul>
            </div>
            <div className="rounded-xl border border-white/5 bg-white/[0.02] p-4">
              <p className="text-sm font-medium text-mist-100">The approval boundary</p>
              <p className="mt-2 text-xs leading-relaxed text-mist-400">
                NetGuard treats its own network as a home environment, not a production plant:
                only a small, explicit set of actions (e.g. rebooting a specific router port) is
                ever pre-approved. Everything else degrades to a recommendation a human must
                perform. The allow-list and the gates are the core of the design — they will be
                surfaced here, per device class, with one-click enable per action.
              </p>
            </div>
          </div>

          <div className="mt-6">
            <EmptyState
              icon={Network}
              title="No automations configured"
              hint="Until the automation subsystem ships, use Incidents + Diagnostics as the operational loop: the platform tells you what it observed and what it would do, and you decide."
              action={
                <div className="flex gap-2">
                  <Link to="/incidents" className="btn-ghost text-xs">
                    Open incidents
                  </Link>
                  <Link to="/diagnostics" className="btn-primary text-xs">
                    Run diagnostics
                  </Link>
                </div>
              }
            />
          </div>
        </div>
      </Card>
    </div>
  );
}
