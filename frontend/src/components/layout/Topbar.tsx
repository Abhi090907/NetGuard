import { Menu } from "lucide-react";
import { useLocation } from "react-router-dom";

import { useConnectionContext } from "@/context/connection";
import { ALL_NAV_ITEMS } from "@/lib/nav";

function pageTitle(pathname: string): string {
  if (pathname.startsWith("/findings/")) return "Diagnostics";
  const match = ALL_NAV_ITEMS
    .filter((item) => pathname === item.to || pathname.startsWith(`${item.to}/`))
    .sort((a, b) => b.to.length - a.to.length)[0];
  return match ? match.label : "NetGuard";
}

const CONNECTION_META = {
  checking: { label: "Connecting", dot: "bg-mist-500", text: "text-mist-400" },
  online: { label: "API online", dot: "bg-emerald-400", text: "text-emerald-300" },
  offline: { label: "API offline", dot: "bg-red-400", text: "text-red-300" },
} as const;

export function Topbar({ onMenu }: { onMenu: () => void }) {
  const { pathname } = useLocation();
  const connection = useConnectionContext();
  const meta = CONNECTION_META[connection.state];

  return (
    <header className="sticky top-0 z-30 flex items-center gap-3 border-b border-white/5 bg-ink-950/70 px-4 py-3 backdrop-blur-xl lg:px-8">
      <button
        type="button"
        onClick={onMenu}
        className="rounded-lg p-2 text-mist-400 transition-colors hover:bg-white/5 hover:text-mist-100 lg:hidden"
        aria-label="Open navigation"
      >
        <Menu className="h-5 w-5" />
      </button>

      <h1 className="truncate text-base font-semibold tracking-tight text-mist-100">
        {pageTitle(pathname)}
      </h1>

      <div className="ml-auto flex items-center gap-3">
        <button
          type="button"
          onClick={connection.refetch}
          className={`flex items-center gap-2 rounded-full border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium transition-colors hover:border-white/20 ${meta.text}`}
          title={connection.detail ?? "Click to re-check API status"}
        >
          <span className={`dot ${meta.dot} ${connection.state === "checking" ? "dot-pulse" : ""}`} />
          {meta.label}
        </button>
      </div>
    </header>
  );
}
