import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Cpu, Power, ServerCrash, ShieldCheck, Wallet, Zap } from "lucide-react";
import { useEffect, useMemo } from "react";
import { Link } from "react-router-dom";
import { api, errorText, type LiveRun, type LiveState } from "../api";
import { KillSwitchToggle } from "../components/KillSwitch";
import { Badge } from "../components/ui/badge";
import { Card, CardContent } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { Freshness } from "../components/ui/freshness";
import { PageHeader, SectionTitle } from "../components/ui/page-header";
import { DataTableSkeleton, StatCardsSkeleton } from "../components/ui/skeleton";
import { StatCard } from "../components/ui/stat-card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { type StageEvent, useLiveEvents } from "../events";
import { navItem } from "../layouts/nav";
import { hms, incidentPath, usd } from "../lib/format";
import { markFresh } from "../lib/freshness";
import { stageLabel } from "../lib/inject";
import { useIsStaff } from "../lib/me";
import { RunCard, RunStatus } from "./now/RunCard";

const NAV = navItem("/now");
const KEY = ["live"];
const TERMINAL: Record<string, LiveRun["status"]> = { record_written: "done", failed: "failed" };
const META = ["experiment_id", "scenario_id", "fault_type", "target", "configuration", "llm", "mode"] as const;

const later = (a: string, b: string) => (Date.parse(a) > Date.parse(b) ? a : b);
const isError = (v: unknown): v is { error: string } => typeof v === "object" && v !== null && typeof (v as { error?: unknown }).error === "string";

/** Patch the cached live state with one `incident.stage` event, mirroring `record_stage` in apps/control/live.py:
 * retries are dropped, meta is filled from the detail, terminal stages set the status, finished runs never reopen,
 * an unknown run is inserted. The next poll replaces the patch with the database's view. */
function applyStage(prev: LiveState | undefined, e: StageEvent): LiveState | undefined {
  if (!prev) return prev;
  const t = e.t ?? new Date().toISOString();
  const entry = { stage: e.stage, t, detail: e.detail, source: e.source ?? "" };
  const withMeta = (r: LiveRun): LiveRun => {
    if (typeof e.detail !== "object" || e.detail === null) return r;
    const d = e.detail as Record<string, unknown>;
    const out = { ...r };
    for (const k of META) if (!out[k] && d[k]) out[k] = String(d[k]);
    return out;
  };
  const i = prev.runs.findIndex((r) => r.run_id === e.run_id);
  if (i < 0) {
    const r: LiveRun = {
      run_id: e.run_id,
      source: entry.source,
      ...Object.fromEntries(META.map((k) => [k, ""])),
      stage: e.stage,
      stages: [entry],
      t_started: t,
      t_updated: t,
      status: TERMINAL[e.stage] ?? "active",
      incident: null,
    } as LiveRun;
    return { ...prev, runs: [withMeta(r), ...prev.runs] };
  }
  const old = prev.runs[i];
  const dup = old.stages.some((s) => s.stage === e.stage && JSON.stringify(s.detail) === JSON.stringify(e.detail));
  const open = old.status === "active" || old.status === "stale";
  const next = withMeta({
    ...old,
    stages: dup ? old.stages : [...old.stages, entry],
    stage: open ? e.stage : old.stage,
    status: open ? (TERMINAL[e.stage] ?? "active") : old.status,
    t_updated: later(t, old.t_updated),
  });
  return { ...prev, runs: prev.runs.map((r, j) => (j === i ? next : r)) };
}

function StatusStrip({ d, staff }: { d: LiveState; staff: boolean }) {
  const r = d.runner;
  const b = d.budget;
  const num = (k: string) => (b && !isError(b) && typeof b[k] === "number" ? (b[k] as number) : null);
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
      {r === null ? (
        <StatCard label="Runner" icon={Cpu} value="n/a" hint="staff only" />
      ) : isError(r) ? (
        <StatCard label="Runner" icon={Cpu} value="unavailable" tone="error" hint={r.error} />
      ) : r.active_run ? (
        <StatCard label="Runner" icon={Cpu} value="running" tone="info" hint={<span className="font-mono">{r.active_stage ? stageLabel(r.active_stage) : r.active_run}</span>} />
      ) : (
        <StatCard label="Runner" icon={Cpu} value="idle" />
      )}
      <StatCard label="Kill switch" icon={Power} value={staff ? <KillSwitchToggle /> : "n/a"} hint={staff ? undefined : "staff only"} />
      <StatCard
        label="Pending approvals"
        icon={ShieldCheck}
        value={d.approvals_pending}
        tone={d.approvals_pending > 0 ? "warning" : "neutral"}
        hint={staff ? <Link to="/approvals" className="underline-offset-2 hover:underline">open approvals</Link> : undefined}
      />
      <StatCard
        label="Active chaos"
        icon={Zap}
        value={d.chaos_error ? "unavailable" : d.chaos_active.length}
        tone={d.chaos_error ? "error" : d.chaos_active.length > 0 ? "warning" : "neutral"}
        hint={d.chaos_error ?? <Link to="/cluster?tab=issues" className="underline-offset-2 hover:underline">cluster issues</Link>}
      />
      {b === null ? (
        <StatCard label="Budget" icon={Wallet} value="n/a" hint="staff only" />
      ) : isError(b) ? (
        <StatCard label="Budget" icon={Wallet} value="unavailable" tone="error" hint={b.error} />
      ) : (
        <StatCard label="Budget" icon={Wallet} value={`${usd(num("spent_today_usd"))} today`} hint={`${usd(num("spent_total_usd"))} total`} />
      )}
    </div>
  );
}

function Finished({ runs }: { runs: LiveRun[] }) {
  return (
    <section className="flex flex-col gap-3">
      <SectionTitle>Recently finished</SectionTitle>
      {runs.length === 0 ? (
        <EmptyState compact title="No run finished in the last 24 h" />
      ) : (
        <Card>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Run</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Fault → target</TableHead>
                <TableHead>Finished (UTC)</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {runs.map((r) => (
                <TableRow key={r.run_id}>
                  <TableCell className="font-mono text-xs">
                    {/* A failed run may never have written a record: link only when one exists or is expected. */}
                    {r.status === "done" || r.incident !== null ? (
                      <Link to={incidentPath(r)} className="text-primary underline-offset-2 hover:underline">
                        {r.run_id}
                      </Link>
                    ) : (
                      r.run_id
                    )}
                  </TableCell>
                  <TableCell>
                    <RunStatus status={r.status} />
                  </TableCell>
                  <TableCell>{`${r.fault_type || "–"} → ${r.target || "–"}`}</TableCell>
                  <TableCell className="tabular-nums">{hms(r.t_updated)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Card>
      )}
    </section>
  );
}

/** Live view of the stand: status strip, active runs with their stage, recently finished runs.
 * Polled every 5 s; `incident.stage` events patch the cache in between, approval and kill-switch events trigger a refetch. */
export function NowPage() {
  const staff = useIsStaff();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEY, queryFn: api.live, refetchInterval: 5000 });
  useEffect(() => {
    if (q.dataUpdatedAt) markFresh("/now", q.dataUpdatedAt);
  }, [q.dataUpdatedAt]);
  useLiveEvents((e) => {
    if (e.kind === "incident.stage") qc.setQueryData<LiveState>(KEY, (prev) => applyStage(prev, e));
    else if (e.kind === "approval.requested" || e.kind === "approval.decided" || e.kind === "kill_switch.changed") void qc.invalidateQueries({ queryKey: KEY });
  });
  const d = q.data;
  const [active, finished] = useMemo(() => {
    const runs = d?.runs ?? [];
    const by = (k: "t_started" | "t_updated") => (a: LiveRun, b: LiveRun) => Date.parse(b[k]) - Date.parse(a[k]);
    return [runs.filter((r) => r.status === "active" || r.status === "stale").sort(by("t_started")), runs.filter((r) => r.status === "done" || r.status === "failed").sort(by("t_updated"))];
  }, [d]);

  const header = (
    <PageHeader
      icon={NAV.icon}
      title="Now"
      description={NAV.description}
      actions={
        d && (
          <>
            <Freshness t={new Date(q.dataUpdatedAt).toISOString()} staleAfterS={15} />
            {q.isError && <Badge variant="error">refresh failed: {errorText(q.error)}</Badge>}
            <span className="text-xs text-muted-foreground tabular-nums">updated {hms(new Date(q.dataUpdatedAt).toISOString())} UTC · every 5 s</span>
          </>
        )
      }
    />
  );

  if (q.isLoading)
    return (
      <div className="flex flex-col gap-6">
        {header}
        <p className="sr-only">Reading the live state…</p>
        <StatCardsSkeleton count={5} />
        <Card>
          <CardContent className="pt-5">
            <DataTableSkeleton columns={4} rows={4} />
          </CardContent>
        </Card>
      </div>
    );
  // A failed background refetch keeps the last state on screen (with the badge above); only a first-load failure blanks the page.
  if (!d)
    return (
      <div className="flex flex-col gap-6">
        {header}
        <EmptyState icon={ServerCrash} title="Live state unavailable" description={q.error ? errorText(q.error) : "The live endpoint returned no data."} />
      </div>
    );

  const runner = d.runner && !isError(d.runner) ? d.runner : null;
  return (
    <div className="flex flex-col gap-6">
      {header}
      <StatusStrip d={d} staff={staff} />
      <section className="flex flex-col gap-3">
        <SectionTitle>Active runs</SectionTitle>
        {active.length === 0 ? (
          <EmptyState
            icon={Activity}
            title="The stand is quiet"
            description={runner ? (runner.active_run ? `No run events yet; the runner reports ${runner.active_run}.` : "runner idle · no active runs") : "No active runs."}
          />
        ) : (
          active.map((r) => <RunCard key={r.run_id} run={r} staff={staff} />)
        )}
      </section>
      <Finished runs={finished} />
    </div>
  );
}
