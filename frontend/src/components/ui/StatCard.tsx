import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Card, Skeleton, type Tone } from "./primitives";

const TONE_TILE: Record<Tone, string> = {
  neutral: "from-slate-400/20 to-slate-500/5 text-slate-300 border-slate-400/20",
  brand: "from-indigo-400/25 to-violet-500/10 text-indigo-300 border-indigo-400/25",
  success: "from-emerald-400/25 to-emerald-500/5 text-emerald-300 border-emerald-400/25",
  warning: "from-amber-400/25 to-amber-500/5 text-amber-300 border-amber-400/25",
  danger: "from-red-400/25 to-red-500/5 text-red-300 border-red-400/25",
  info: "from-sky-400/25 to-sky-500/5 text-sky-300 border-sky-400/25",
  violet: "from-violet-400/25 to-violet-500/5 text-violet-300 border-violet-400/25",
};

/**
 * KPI card for the overview: label, big value, optional subline and icon.
 */
export function StatCard({
  label,
  value,
  sub,
  icon: Icon,
  tone = "brand",
  loading = false,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  icon: LucideIcon;
  tone?: Tone;
  loading?: boolean;
}) {
  if (loading) {
    return (
      <Card className="p-5">
        <Skeleton className="h-3 w-24" />
        <Skeleton className="mt-4 h-8 w-20" />
        <Skeleton className="mt-3 h-3 w-28" />
      </Card>
    );
  }

  return (
    <Card hover className="p-5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium uppercase leading-snug tracking-wider text-mist-400">
            {label}
          </p>
          <p className="mt-2 truncate text-2xl font-semibold tracking-tight text-mist-100 sm:text-3xl">
            {value}
          </p>
          {sub ? <div className="mt-2 text-xs text-mist-300">{sub}</div> : null}
        </div>
        <div
          className={`flex h-10 w-10 flex-none items-center justify-center rounded-xl border bg-gradient-to-br ${TONE_TILE[tone]}`}
        >
          <Icon className="h-5 w-5" />
        </div>
      </div>
    </Card>
  );
}
