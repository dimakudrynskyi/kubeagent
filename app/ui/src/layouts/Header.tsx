import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Menu, Moon, RefreshCw, Sun } from "lucide-react";
import { Fragment } from "react";
import { Link, useLocation } from "react-router-dom";
import { api, type RunnerStatus } from "../api";
import { KillSwitchToggle } from "../components/KillSwitch";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Tooltip } from "../components/ui/tooltip";
import { useSocketStatus } from "../events";
import { useFreshness } from "../lib/freshness";
import { useIsStaff } from "../lib/me";
import { useNow } from "../lib/useNow";
import { cn } from "../lib/utils";
import { useTheme } from "../theme/theme";
import { routeMeta } from "./nav";

function SocketDot() {
  const s = useSocketStatus();
  const label = s === "open" ? "live" : s === "connecting" ? "connecting" : "offline";
  return (
    <Tooltip content={`Live events (WebSocket): ${s}`} side="bottom">
      <span tabIndex={0} className="flex items-center gap-1.5 rounded-full border border-border px-2 py-0.5 text-xs text-muted-foreground">
        <span className="relative flex size-2">
          {s === "open" && <span className="absolute inline-flex size-full animate-ping rounded-full bg-success opacity-60" />}
          <span className={cn("relative inline-flex size-2 rounded-full", s === "open" ? "bg-success" : s === "connecting" ? "bg-warning" : "bg-neutral-400")} />
        </span>
        {label}
      </span>
    </Tooltip>
  );
}

/** Age of the last successful page fetch: live / stale (> 30 s) / offline (stale and the socket is closed). */
function LiveAge() {
  const { last } = useFreshness();
  const { pathname } = useLocation();
  const now = useNow(1000);
  const s = useSocketStatus();
  // Only the page that reported the fetch shows its age ("/incidents/xyz" belongs to "/incidents").
  if (!last || last.key !== `/${pathname.split("/")[1]}`) return null;
  const sec = Math.max(0, Math.round((now - last.at) / 1000));
  const stale = sec > 30;
  const offline = s === "closed" && stale;
  const tone = offline ? "text-destructive-text" : stale ? "text-warning-text" : "text-success-text";
  return (
    <span role="status" aria-atomic className={cn("text-xs tabular-nums", tone)}>
      {offline ? "Offline" : stale ? `Stale (${sec}s)` : `Live (${sec}s)`}
    </span>
  );
}

function FixtureBadge() {
  const { fixture } = useFreshness();
  return fixture ? <Badge variant="warning">Fixture data</Badge> : null;
}

function RunnerBadge() {
  const staff = useIsStaff();
  const q = useQuery({ queryKey: ["runner-status"], queryFn: api.runnerStatus, refetchInterval: 15_000, retry: false, enabled: staff });
  const d = q.data as RunnerStatus | undefined;
  if (!d) return null;
  const mode = typeof d.mode === "string" && d.mode ? ` · ${d.mode}` : "";
  return <Badge variant={d.active_run ? "info" : "secondary"}>{(d.active_run ? `running · ${d.active_stage ?? "…"}` : "runner idle") + mode}</Badge>;
}

function RefreshButton() {
  const qc = useQueryClient();
  return (
    <Tooltip content="Refresh all data" side="bottom">
      <Button variant="ghost" size="icon-sm" onClick={() => void qc.invalidateQueries()} aria-label="Refresh all data">
        <RefreshCw aria-hidden />
      </Button>
    </Tooltip>
  );
}

function ThemeToggle() {
  const { theme, toggle } = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <Tooltip content={`Switch to ${next} theme`} side="bottom">
      <Button variant="ghost" size="icon-sm" onClick={toggle} aria-label={`Switch to ${next} theme`}>
        {theme === "dark" ? <Sun aria-hidden /> : <Moon aria-hidden />}
      </Button>
    </Tooltip>
  );
}

function UserChip({ username, staff }: { username: string; staff: boolean }) {
  return (
    <Tooltip content={`Signed in as ${username}${staff ? " (staff)" : ""}`} side="bottom" align="end">
      <span tabIndex={0} className="flex items-center gap-2 rounded-full py-0.5 pr-1 pl-0.5 text-sm">
        <span className="flex size-7 items-center justify-center rounded-full bg-primary-bg text-xs font-semibold text-primary uppercase">{username.slice(0, 2)}</span>
        <span className="hidden font-medium lg:inline">{username}</span>
      </span>
    </Tooltip>
  );
}

/** Top bar (§12.1): 56 px, breadcrumb, live dot, kill switch, theme toggle, user. */
export function Header({ username, staff, onOpenMobile }: { username: string; staff: boolean; onOpenMobile: () => void }) {
  const { pathname } = useLocation();
  const { crumbs } = routeMeta(pathname);
  return (
    <header className="flex h-[var(--header-height)] shrink-0 items-center gap-3 border-b border-border bg-background/85 px-4 backdrop-blur md:px-6">
      <Button variant="ghost" size="icon-sm" className="md:hidden" onClick={onOpenMobile} aria-label="Open navigation">
        <Menu aria-hidden />
      </Button>
      <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-sm">
        <Link to="/" className="hidden text-muted-foreground transition-colors hover:text-foreground sm:inline">
          rcagent
        </Link>
        {crumbs.map((c, i) => (
          <Fragment key={i}>
            <ChevronRight aria-hidden className={cn("size-3.5 shrink-0 text-muted-foreground", i === 0 && "hidden sm:block")} />
            {c.to ? (
              <Link to={c.to} className="text-muted-foreground transition-colors hover:text-foreground">
                {c.label}
              </Link>
            ) : (
              <span className={cn("truncate font-medium", i > 0 && "font-mono text-xs")} aria-current="page">
                {c.label}
              </span>
            )}
          </Fragment>
        ))}
      </nav>
      <div className="ml-auto flex min-w-0 items-center gap-2">
        <LiveAge />
        <FixtureBadge />
        {staff && (
          <span className="hidden md:flex">
            <RunnerBadge />
          </span>
        )}
        <RefreshButton />
        {staff && (
          <span className="hidden md:flex">
            <SocketDot />
          </span>
        )}
        {staff && (
          <span className="hidden md:flex">
            <KillSwitchToggle />
          </span>
        )}
        <ThemeToggle />
        <span className="mx-1 hidden h-5 w-px bg-border sm:block" aria-hidden />
        <UserChip username={username} staff={staff} />
      </div>
    </header>
  );
}
