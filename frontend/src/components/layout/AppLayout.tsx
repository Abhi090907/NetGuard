import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { useEffect, useState } from "react";
import { Outlet, useLocation } from "react-router-dom";

import { ConnectionContext } from "@/context/connection";
import { useConnection } from "@/hooks/useApi";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";

const SIDEBAR_KEY = "netguard.sidebar.collapsed";

export default function AppLayout() {
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem(SIDEBAR_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [mobileOpen, setMobileOpen] = useState(false);
  const { pathname } = useLocation();
  const reduceMotion = useReducedMotion();
  const connection = useConnection();

  const toggleSidebar = () => {
    setCollapsed((value) => {
      try {
        localStorage.setItem(SIDEBAR_KEY, value ? "0" : "1");
      } catch {
        // Storage may be unavailable; the sidebar still works.
      }
      return !value;
    });
  };

  // Close the mobile drawer whenever the route changes.
  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  return (
    <ConnectionContext.Provider value={connection}>
      <div className="flex min-h-screen">
        {/* Desktop sidebar */}
        <div className="hidden lg:flex">
          <Sidebar collapsed={collapsed} onToggle={toggleSidebar} />
        </div>

        {/* Mobile drawer */}
        <AnimatePresence>
          {mobileOpen ? (
            <motion.div
              className="fixed inset-0 z-40 lg:hidden"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.16 }}
            >
              <div
                className="absolute inset-0 bg-ink-950/70 backdrop-blur-sm"
                onClick={() => setMobileOpen(false)}
                aria-hidden="true"
              />
              <motion.div
                className="absolute inset-y-0 left-0"
                initial={reduceMotion ? false : { x: -280 }}
                animate={{ x: 0 }}
                exit={reduceMotion ? undefined : { x: -280 }}
                transition={{ type: "spring", stiffness: 360, damping: 34 }}
              >
                <div className="h-full">
                  <Sidebar collapsed={false} onToggle={() => setMobileOpen(false)} />
                </div>
              </motion.div>
            </motion.div>
          ) : null}
        </AnimatePresence>

        {/* Main column */}
        <div className="flex min-w-0 flex-1 flex-col">
          <Topbar onMenu={() => setMobileOpen(true)} />
          <main className="flex-1 px-4 py-6 lg:px-8">
            <AnimatePresence mode="wait">
              <motion.div
                key={pathname}
                initial={reduceMotion ? false : { opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={reduceMotion ? undefined : { opacity: 0, y: -6 }}
                transition={{ duration: 0.22, ease: "easeOut" }}
              >
                <Outlet />
              </motion.div>
            </AnimatePresence>
          </main>
          <footer className="border-t border-white/5 px-4 py-3 text-center text-[11px] text-mist-600 lg:px-8">
            NetGuard · network reliability, diagnostics and automation · all timestamps local
          </footer>
        </div>
      </div>
    </ConnectionContext.Provider>
  );
}
