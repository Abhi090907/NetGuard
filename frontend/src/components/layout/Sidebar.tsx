import { motion } from "framer-motion";
import { ChevronLeft, ShieldCheck } from "lucide-react";
import { NavLink } from "react-router-dom";

import { NAV_SECTIONS } from "@/lib/nav";

export function Logo({ collapsed = false }: { collapsed?: boolean }) {
  return (
    <div className="flex items-center gap-3 overflow-hidden">
      <div className="glow-ring flex h-9 w-9 flex-none items-center justify-center rounded-xl border border-indigo-400/30 bg-gradient-to-br from-ink-750 to-ink-900">
        <ShieldCheck className="h-5 w-5 text-brand-300" />
      </div>
      {!collapsed ? (
        <div className="min-w-0">
          <p className="truncate text-sm font-semibold tracking-wide text-mist-100">
            Net<span className="text-gradient">Guard</span>
          </p>
          <p className="truncate text-[10px] uppercase tracking-[0.18em] text-mist-500">
            Network Operations
          </p>
        </div>
      ) : null}
    </div>
  );
}

function NavItems({ collapsed }: { collapsed: boolean }) {
  return (
    <nav className="flex-1 space-y-5 overflow-y-auto px-3 pb-4" aria-label="Primary">
      {NAV_SECTIONS.map((section) => (
        <div key={section.label}>
          {!collapsed ? (
            <p className="mb-1.5 px-2 text-[10px] font-semibold uppercase tracking-[0.16em] text-mist-500">
              {section.label}
            </p>
          ) : null}
          <ul className="space-y-0.5">
            {section.items.map((item) => (
              <li key={item.to}>
                <NavLink
                  to={item.to}
                  title={collapsed ? item.label : undefined}
                  className={({ isActive }) =>
                    `nav-item ${isActive ? "active" : ""} ${collapsed ? "justify-center px-0" : ""}`
                  }
                >
                  {({ isActive }) => (
                    <>
                      <motion.span
                        layout={collapsed ? false : undefined}
                        className="relative flex-none"
                        initial={false}
                      >
                        <item.icon className="h-[18px] w-[18px]" />
                        {isActive ? (
                          <motion.span
                            className="absolute -left-3.5 top-1/2 h-4 w-1 -translate-y-1/2 rounded-full bg-gradient-to-b from-brand-300 to-violet-400"
                            initial={{ opacity: 0, scaleY: 0.4 }}
                            animate={{ opacity: 1, scaleY: 1 }}
                            exit={{ opacity: 0, scaleY: 0.4 }}
                            transition={{ duration: 0.18 }}
                          />
                        ) : null}
                      </motion.span>
                      {!collapsed ? <span className="truncate">{item.label}</span> : null}
                    </>
                  )}
                </NavLink>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </nav>
  );
}

export function Sidebar({
  collapsed,
  onToggle,
}: {
  collapsed: boolean;
  onToggle: () => void;
}) {
  return (
    <aside
      className={`sticky top-0 flex h-screen flex-none flex-col border-r border-white/5 bg-ink-900/70 backdrop-blur-xl transition-[width] duration-200 ease-out ${
        collapsed ? "w-[76px]" : "w-64"
      }`}
    >
      <div className={`flex items-center border-b border-white/5 py-4 ${collapsed ? "justify-center px-2" : "px-5"}`}>
        <Logo collapsed={collapsed} />
      </div>

      <NavItems collapsed={collapsed} />

      <div className="border-t border-white/5 p-3">
        <button
          type="button"
          onClick={onToggle}
          className="nav-item w-full"
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          <ChevronLeft
            className={`h-[18px] w-[18px] transition-transform duration-200 ${collapsed ? "rotate-180" : ""}`}
          />
          {!collapsed ? <span>Collapse</span> : null}
        </button>
      </div>
    </aside>
  );
}
