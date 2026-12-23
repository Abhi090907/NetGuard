import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import type { LucideIcon } from "lucide-react";
import { AlertTriangle, Inbox, Loader2, RotateCw, X } from "lucide-react";
import type { ReactNode } from "react";

import type {
  DeviceStatus,
  EvidenceStrength,
  IncidentSeverity,
  IncidentStatus,
  Severity,
  StatementType,
} from "@/types/api";

// --- tones -------------------------------------------------------------------

export type Tone = "neutral" | "brand" | "success" | "warning" | "danger" | "info" | "violet";

export const TONE_BADGE: Record<Tone, string> = {
  neutral: "bg-slate-400/10 text-mist-300 border-slate-400/20",
  brand: "bg-indigo-400/10 text-indigo-300 border-indigo-400/25",
  success: "bg-emerald-400/10 text-emerald-300 border-emerald-400/25",
  warning: "bg-amber-400/10 text-amber-300 border-amber-400/25",
  danger: "bg-red-400/10 text-red-300 border-red-400/25",
  info: "bg-sky-400/10 text-sky-300 border-sky-400/25",
  violet: "bg-violet-400/10 text-violet-300 border-violet-400/25",
};

export const TONE_DOT: Record<Tone, string> = {
  neutral: "bg-slate-400",
  brand: "bg-indigo-400",
  success: "bg-emerald-400",
  warning: "bg-amber-400",
  danger: "bg-red-400",
  info: "bg-sky-400",
  violet: "bg-violet-400",
};

export function statusDotClass(tone: Tone): string {
  return `dot ${TONE_DOT[tone]}`;
}

export function deviceStatusTone(status: DeviceStatus): Tone {
  switch (status) {
    case "online":
      return "success";
    case "unreachable":
      return "danger";
    case "offline":
      return "neutral";
    case "unknown":
      return "warning";
  }
}

export function incidentStatusTone(status: IncidentStatus): Tone {
  switch (status) {
    case "open":
      return "danger";
    case "investigating":
      return "warning";
    case "resolved":
      return "success";
    case "reopened":
      return "brand";
  }
}

export function incidentSeverityTone(severity: IncidentSeverity): Tone {
  switch (severity) {
    case "info":
      return "info";
    case "low":
      return "neutral";
    case "medium":
      return "warning";
    case "high":
      return "violet";
    case "critical":
      return "danger";
  }
}

export function eventSeverityTone(severity: Severity): Tone {
  switch (severity) {
    case "info":
      return "info";
    case "warning":
      return "warning";
    case "critical":
      return "danger";
  }
}

export function statementTone(type: StatementType): Tone {
  switch (type) {
    case "observed_fact":
      return "success";
    case "hypothesis":
      return "warning";
    case "unknown":
      return "neutral";
  }
}

export function strengthTone(strength: EvidenceStrength): Tone {
  switch (strength) {
    case "insufficient":
      return "neutral";
    case "low":
      return "info";
    case "medium":
      return "brand";
    case "high":
      return "success";
  }
}

// --- primitives ----------------------------------------------------------------

export function Card({
  children,
  className = "",
  hover = false,
  glow = false,
}: {
  children: ReactNode;
  className?: string;
  hover?: boolean;
  glow?: boolean;
}) {
  return (
    <div
      className={`glass-card ${hover ? "card-hover" : ""} ${glow ? "glow-ring" : ""} ${className}`}
    >
      {children}
    </div>
  );
}

export function CardHeader({
  title,
  subtitle,
  actions,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3 border-b border-white/5 px-5 py-4">
      <div className="min-w-0">
        <h2 className="text-sm font-semibold tracking-wide text-mist-100">{title}</h2>
        {subtitle ? <p className="mt-0.5 text-xs text-mist-500">{subtitle}</p> : null}
      </div>
      {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
    </div>
  );
}

export function Badge({
  tone = "neutral",
  children,
  className = "",
}: {
  tone?: Tone;
  children: ReactNode;
  className?: string;
}) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium tracking-wide ${TONE_BADGE[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

export function StatusDot({
  tone = "neutral",
  pulse = false,
}: {
  tone?: Tone;
  pulse?: boolean;
}) {
  return <span className={`dot ${TONE_DOT[tone]} ${pulse ? "dot-pulse" : ""}`} />;
}

export function Spinner({ className = "h-4 w-4" }: { className?: string }) {
  return <Loader2 className={`animate-spin text-indigo-300 ${className}`} aria-label="Loading" />;
}

export function Skeleton({ className = "h-4 w-24" }: { className?: string }) {
  return <div className={`skeleton ${className}`} aria-hidden="true" />;
}

export function EmptyState({
  icon: Icon = Inbox,
  title,
  hint,
  action,
}: {
  icon?: LucideIcon;
  title: string;
  hint?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-6 py-14 text-center">
      <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-white/10 bg-white/5">
        <Icon className="h-5 w-5 text-mist-500" />
      </div>
      <div>
        <p className="text-sm font-medium text-mist-200">{title}</p>
        {hint ? <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-mist-500">{hint}</p> : null}
      </div>
      {action}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-6 py-14 text-center" role="alert">
      <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-red-400/20 bg-red-400/10">
        <AlertTriangle className="h-5 w-5 text-red-300" />
      </div>
      <div>
        <p className="text-sm font-medium text-red-200">Something went wrong</p>
        <p className="mx-auto mt-1 max-w-md break-words text-xs leading-relaxed text-mist-400">
          {error.message}
        </p>
      </div>
      {onRetry ? (
        <button type="button" className="btn-ghost mt-1 text-xs" onClick={onRetry}>
          <RotateCw className="h-3.5 w-3.5" />
          Retry
        </button>
      ) : null}
    </div>
  );
}

// --- modal --------------------------------------------------------------------

export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  wide = false,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
}) {
  const reduceMotion = useReducedMotion();

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          initial={reduceMotion ? false : { opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={reduceMotion ? undefined : { opacity: 0 }}
          transition={{ duration: 0.18 }}
        >
          <div
            className="absolute inset-0 bg-ink-950/70 backdrop-blur-sm"
            onClick={onClose}
            aria-hidden="true"
          />
          <motion.div
            role="dialog"
            aria-modal="true"
            className={`glass-card glow-ring relative z-10 w-full ${wide ? "max-w-3xl" : "max-w-lg"} max-h-[85vh] overflow-y-auto`}
            initial={reduceMotion ? false : { opacity: 0, scale: 0.96, y: 14 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={reduceMotion ? undefined : { opacity: 0, scale: 0.97, y: 8 }}
            transition={{ type: "spring", stiffness: 320, damping: 28 }}
          >
            <div className="flex items-center justify-between border-b border-white/5 px-5 py-4">
              <h3 className="text-sm font-semibold text-mist-100">{title}</h3>
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg p-1.5 text-mist-500 transition-colors hover:bg-white/5 hover:text-mist-200"
                aria-label="Close dialog"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="px-5 py-4">{children}</div>
            {footer ? (
              <div className="flex justify-end gap-2 border-t border-white/5 px-5 py-4">{footer}</div>
            ) : null}
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}

// --- toggle ---------------------------------------------------------------------

export function Toggle({
  checked,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-6 w-11 flex-none items-center rounded-full border transition-colors duration-200 ${
        checked
          ? "border-indigo-400/50 bg-indigo-500/60"
          : "border-slate-500/30 bg-slate-500/20"
      } ${disabled ? "cursor-not-allowed opacity-40" : "cursor-pointer"}`}
    >
      <span
        className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform duration-200 ${
          checked ? "translate-x-6" : "translate-x-1"
        }`}
      />
    </button>
  );
}
