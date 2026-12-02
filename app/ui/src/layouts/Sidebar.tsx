import { useQuery } from "@tanstack/react-query";
import { Activity, PanelLeftClose, PanelLeftOpen, X } from "lucide-react";
import { NavLink } from "react-router-dom";
import { api } from "../api";
import { Button } from "../components/ui/button";
import { Tooltip } from "../components/ui/tooltip";
import { cn } from "../lib/utils";
import { useApprovalsLive } from "../pages/Approvals";
import { NAV_GROUPS } from "./nav";

/** Number of open approvals (pending), kept fresh by live events and a 15 s refetch. */
function usePendingCount(enabled: boolean): number {
  useApprovalsLive();
  const q = useQuery({ queryKey: ["approvals", { status: "pending" }], queryFn: () => api.approvals({ status: "pending" }), refetchInterval: 15_000, retry: false, enabled });
  return q.data?.length ?? 0;
}

function PendingBadge({ n, collapsed }: { n: number; collapsed: boolean }) {
  if (n <= 0) return null;
  return collapsed ? (
    <span className="absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-primary px-1 text-[10px] leading-none font-semibold text-primary-foreground tabular-nums">{n}</span>
  ) : (
    <span className="ml-auto rounded-full bg-primary px-1.5 py-0.5 text-[11px] leading-none font-semibold text-primary-foreground tabular-nums" aria-label={`${n} pending`}>
      {n}
    </span>
  );
}

type Props = { staff: boolean; collapsed: boolean; onToggleCollapsed: () => void; mobileOpen: boolean; onCloseMobile: () => void };

/** Left navigation (§12.1): 240 px, collapsible to 64 px (desktop); an off-canvas drawer below md. */
export function Sidebar({ staff, collapsed, onToggleCollapsed, mobileOpen, onCloseMobile }: Props) {
  const pending = usePendingCount(staff);
  const groups = NAV_GROUPS.map((g) => ({ ...g, items: g.items.filter((n) => staff || !n.staff) })).filter((g) => g.items.length > 0);
  // The drawer (mobile) is always expanded; the collapsed rail applies from md up.
  const rail = collapsed && !mobileOpen;

  return (
    <>
      {mobileOpen && <div className="fixed inset-0 z-[var(--z-fixed)] animate-fade-in bg-overlay md:hidden" onClick={onCloseMobile} aria-hidden />}
      <aside
        aria-label="Main navigation"
        className={cn(
          "fixed inset-y-0 left-0 z-[var(--z-fixed)] flex w-[var(--sidebar-width)] flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-[width,translate] duration-[var(--duration-normal)] ease-out",
          "md:sticky md:top-0 md:h-dvh md:translate-x-0",
          mobileOpen ? "translate-x-0 shadow-xl" : "-translate-x-full",
          rail && "md:w-[var(--sidebar-width-collapsed)]",
        )}
      >
        <div className={cn("flex h-[var(--header-height)] shrink-0 items-center gap-2.5 border-b border-sidebar-border px-4", rail && "md:justify-center md:px-0")}>
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground shadow-xs">
            <Activity className="size-4.5" aria-hidden />
          </span>
          <div className={cn("min-w-0 leading-tight", rail && "md:hidden")}>
            <div className="text-md font-bold tracking-tight">rcagent</div>
            <div className="truncate text-xs text-muted-foreground">control plane</div>
          </div>
          <Button variant="ghost" size="icon-sm" className="ml-auto md:hidden" onClick={onCloseMobile} aria-label="Close navigation">
            <X aria-hidden />
          </Button>
        </div>

        <nav className="flex flex-1 flex-col gap-0.5 overflow-y-auto p-3">
          {groups.map((g) => (
            <div key={g.label} className="flex flex-col gap-0.5">
              <div className={cn("px-3 pt-4 pb-1 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase", rail && "md:sr-only")}>{g.label}</div>
              {g.items.map((n) => {
                const Icon = n.icon;
                const link = (
                  <NavLink
                    to={n.to}
                    end={n.to === "/"}
                    onClick={onCloseMobile}
                    className={({ isActive }) =>
                      cn(
                        "group relative flex h-9 items-center gap-3 rounded-md px-3 text-sm font-medium transition-colors focus-visible:ring-[3px] focus-visible:ring-ring/30 focus-visible:outline-none",
                        isActive ? "bg-sidebar-accent text-sidebar-accent-foreground" : "hover:bg-sidebar-accent hover:text-sidebar-accent-foreground",
                        rail && "md:justify-center md:px-0",
                      )
                    }
                  >
                    {({ isActive }) => (
                      <>
                        {isActive && <span className="absolute top-1.5 bottom-1.5 left-0 w-0.5 rounded-full bg-sidebar-primary" aria-hidden />}
                        <span className="relative">
                          <Icon className={cn("size-4.5 shrink-0", isActive ? "text-sidebar-primary" : "text-muted-foreground group-hover:text-sidebar-accent-foreground")} aria-hidden />
                          {n.to === "/approvals" && rail && <PendingBadge n={pending} collapsed />}
                        </span>
                        <span className={cn("truncate", rail && "md:sr-only")}>{n.label}</span>
                        {n.to === "/approvals" && !rail && <PendingBadge n={pending} collapsed={false} />}
                      </>
                    )}
                  </NavLink>
                );
                return rail ? (
                  <Tooltip key={n.to} content={n.to === "/approvals" && pending > 0 ? `${n.label} (${pending} pending)` : n.label} side="right" delayDuration={0}>
                    {link}
                  </Tooltip>
                ) : (
                  <div key={n.to}>{link}</div>
                );
              })}
            </div>
          ))}
        </nav>

        <div className={cn("hidden shrink-0 border-t border-sidebar-border p-3 md:block", rail && "md:px-0")}>
          <Tooltip content={collapsed ? "Expand sidebar" : "Collapse sidebar"} side="right" disabled={!collapsed}>
            <Button variant="ghost" size="sm" className={cn("w-full justify-start text-muted-foreground", rail && "justify-center")} onClick={onToggleCollapsed} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}>
              {collapsed ? <PanelLeftOpen aria-hidden /> : <PanelLeftClose aria-hidden />}
              {!collapsed && "Collapse"}
            </Button>
          </Tooltip>
        </div>
      </aside>
    </>
  );
}
