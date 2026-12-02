import { ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";
import type { LiveRun } from "../../api";
import { Badge, type BadgeVariant } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Card, CardContent } from "../../components/ui/card";
import { SeverityPill } from "../../components/ui/severity-pill";
import { StageStepper } from "../../components/ui/stage-stepper";
import { compact } from "../../lib/format";
import { BRAIN_STAGES, RUNNER_STAGES, stageLabel } from "../../lib/inject";
import { useNow } from "../../lib/useNow";

const STATUS_VARIANT: Record<Exclude<LiveRun["status"], "stale">, BadgeVariant> = { active: "info", done: "success", failed: "destructive" };

/** Run status as a word badge (`stale` uses the shared severity pill). */
export function RunStatus({ status }: { status: LiveRun["status"] }) {
  return status === "stale" ? <SeverityPill severity="stale" /> : <Badge variant={STATUS_VARIANT[status]}>{status}</Badge>;
}

const REMEDIATING = RUNNER_STAGES.indexOf("remediating");
const BRAIN = new Set(BRAIN_STAGES);

/** Stepper input: runner stages with the brain stages actually observed in `run.stages` inlined after `remediating`
 * (nothing predicted: no approval step in auto mode, no rollback unless one happened). A brain stage seen several times
 * (verifying → rollback → verifying, a second decision) is placed at its last occurrence, so every step before the
 * current one has really completed and the current step never moves backwards. `current` = `run.stage`; a `failed`
 * run marks the stage it failed in (the last one before `failed`). */
function stepperOf(run: LiveRun): { stages: string[]; current: string | null; failed: boolean } {
  const failed = run.status === "failed" || run.stage === "failed";
  const current = run.stage === "failed" ? ([...run.stages].reverse().find((s) => s.stage !== "failed")?.stage ?? null) : run.stage;
  const seen = run.stages.map((s) => s.stage).filter((s) => BRAIN.has(s));
  const brain = seen.filter((s, i) => seen.lastIndexOf(s) === i);
  return { stages: [...RUNNER_STAGES.slice(0, REMEDIATING + 1), ...brain, ...RUNNER_STAGES.slice(REMEDIATING + 1)], current, failed };
}

const cut = (s: string) => (s.length > 120 ? `${s.slice(0, 119)}…` : s);
const yesNo = (v: unknown) => (v === true ? "yes" : v === false ? "no" : compact(v));

/** One line from a stage's `detail`, keyed to the payloads the runner and brain send (≤ 120 chars):
 * ranked → top-3, policy → verdict, acting → action → target, done → recovered (status), else compact JSON. */
function detailText(stage: string, detail: unknown): string | null {
  if (detail == null) return null;
  if (typeof detail === "object" && !Array.isArray(detail)) {
    const d = detail as Record<string, unknown>;
    if (Object.keys(d).length === 0) return null;
    if (stage === "ranked" && Array.isArray(d.top3)) return cut(d.top3.map(String).join(" › "));
    if (stage === "policy" && "passed" in d) return cut(`policy passed: ${String(d.passed)}`);
    if (stage === "acting" && typeof d.action === "string") return cut(d.target ? `${d.action} → ${compact(d.target)}` : d.action);
    if (stage === "done" && "recovered" in d) return cut(`recovered: ${yesNo(d.recovered)}${d.status ? ` (${compact(d.status)})` : ""}`);
  }
  return cut(compact(detail));
}

/** "42 s", "3 min 05 s", "1 h 02 min". */
function age(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
  return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`;
}

function StageAge({ since }: { since: string }) {
  const now = useNow(1000);
  const t = Date.parse(since);
  if (!Number.isFinite(t)) return null;
  return <span className="tabular-nums">in this stage for {age((now - t) / 1000)}</span>;
}

/** An active (or stale) run: identity, meta, stage stepper, time in stage, last detail and the approval shortcut. */
export function RunCard({ run, staff }: { run: LiveRun; staff: boolean }) {
  const step = stepperOf(run);
  const last = run.stages.at(-1);
  const since = [...run.stages].reverse().find((s) => s.stage === run.stage)?.t ?? run.t_updated;
  const detail = last ? detailText(last.stage, last.detail) : null;
  const ft = run.fault_type || run.target ? `${run.fault_type || "–"} → ${run.target || "–"}` : "";
  const meta = [ft, run.configuration, run.llm, run.mode].filter(Boolean).join(" · ");
  const awaiting = run.stage === "awaiting_approval";
  return (
    <Card role="article" aria-label={`run ${run.run_id}`}>
      <CardContent className="flex flex-col gap-3 pt-5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 truncate font-mono text-sm font-semibold">{run.run_id}</span>
          <RunStatus status={run.status} />
          {awaiting &&
            (staff ? (
              <Button asChild size="sm" className="ml-auto">
                <Link to={`/approvals?run_id=${encodeURIComponent(run.run_id)}`}>
                  <ShieldCheck aria-hidden />
                  Open approval
                </Link>
              </Button>
            ) : (
              <span className="ml-auto text-xs text-muted-foreground">waiting for an operator</span>
            ))}
        </div>
        {meta && <p className="text-sm text-muted-foreground">{meta}</p>}
        <StageStepper stages={step.stages} current={step.current} failed={step.failed} labels={stageLabel} />
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-sm">
          <StageAge since={since} />
          {last && detail && (
            <span className="min-w-0 break-all">
              <span className="text-muted-foreground">{stageLabel(last.stage)}: </span>
              <span className="font-mono break-all">{detail}</span>
            </span>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
