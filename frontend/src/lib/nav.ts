import {
  Activity,
  Bell,
  Crosshair,
  FileText,
  LayoutDashboard,
  Network,
  Plug,
  ScanSearch,
  Settings,
  Server,
  Waypoints,
  type LucideIcon,
} from "lucide-react";

export interface NavSection {
  label: string;
  items: Array<{ to: string; label: string; icon: LucideIcon }>;
}

/**
 * The 11 sections of the NetGuard sidebar. Every entry maps to a real route;
 * Automations/Integrations render honest "planned" states because those
 * backend subsystems are not built yet.
 */
export const NAV_SECTIONS: NavSection[] = [
  {
    label: "Operate",
    items: [
      { to: "/overview", label: "Overview", icon: LayoutDashboard },
      { to: "/devices", label: "Devices", icon: Server },
      { to: "/discovery", label: "Discovery", icon: ScanSearch },
    ],
  },
  {
    label: "Observe",
    items: [
      { to: "/monitoring", label: "Monitoring", icon: Activity },
      { to: "/metrics", label: "Metrics", icon: Waypoints },
    ],
  },
  {
    label: "Investigate",
    items: [
      { to: "/incidents", label: "Incidents", icon: Bell },
      { to: "/diagnostics", label: "Diagnostics", icon: Crosshair },
      { to: "/reports", label: "Reports", icon: FileText },
    ],
  },
  {
    label: "Platform",
    items: [
      { to: "/automations", label: "Automations", icon: Network },
      { to: "/integrations", label: "Integrations", icon: Plug },
      { to: "/settings", label: "Settings", icon: Settings },
    ],
  },
];

export const ALL_NAV_ITEMS = NAV_SECTIONS.flatMap((section) => section.items);
