import { Boxes, FlaskConical, LayoutDashboard, type LucideIcon, Radio, ScrollText, Settings, ShieldCheck, Siren, Zap } from "lucide-react";

export type NavItem = { to: string; label: string; icon: LucideIcon; staff?: boolean; description: string };
export type NavGroup = { label: string; items: NavItem[] };

/** Sidebar groups, in order; `staff` entries are hidden for non-staff users (their APIs are staff-only). */
export const NAV_GROUPS: NavGroup[] = [
  {
    label: "Respond",
    items: [
      { to: "/now", label: "Now", icon: Radio, description: "What is happening on the stand right now: active runs, runner, kill switch, approvals, chaos." },
      { to: "/incidents", label: "Incidents", icon: Siren, description: "Imported run records: localization, remediation and outcome per run." },
      { to: "/approvals", label: "Approvals", icon: ShieldCheck, staff: true, description: "Agent decisions waiting for an operator in mode human-approve." },
    ],
  },
  {
    label: "Agent",
    items: [
      { to: "/", label: "Overview", icon: LayoutDashboard, description: "User-facing SLO, services and the dependency graph." },
      { to: "/chaos", label: "Chaos", icon: Zap, staff: true, description: "Inject a fault into the stand and follow the run live." },
      { to: "/audit", label: "Audit", icon: ScrollText, staff: true, description: "Every actuator action with its before/after state and rollback." },
      { to: "/experiments", label: "Experiments", icon: FlaskConical, description: "Aggregated localization metrics per experiment (AC@1, AC@3, MRR, detection)." },
    ],
  },
  {
    label: "Cluster",
    items: [{ to: "/cluster", label: "Cluster", icon: Boxes, description: "Nodes, pods, workloads, capacity and issues of the k3s stand (read-only)." }],
  },
  {
    label: "Manage",
    items: [{ to: "/settings", label: "Settings", icon: Settings, description: "Versioned configs of the detector, LLMs, policy and experiments." }],
  },
];

/** Flat list in sidebar order, for lookups. */
export const NAV: NavItem[] = NAV_GROUPS.flatMap((g) => g.items);

export const navItem = (to: string) => NAV.find((n) => n.to === to)!;

/** Title + breadcrumb of the current route (header). */
export function routeMeta(pathname: string): { title: string; crumbs: Array<{ label: string; to?: string }> } {
  const detail = /^\/incidents\/(.+)$/.exec(pathname);
  if (detail) return { title: decodeURIComponent(detail[1]), crumbs: [{ label: "Incidents", to: "/incidents" }, { label: decodeURIComponent(detail[1]) }] };
  const item = NAV.find((n) => n.to === pathname) ?? (pathname === "/" ? NAV[0] : null);
  return item ? { title: item.label, crumbs: [{ label: item.label }] } : { title: "rcagent", crumbs: [] };
}
