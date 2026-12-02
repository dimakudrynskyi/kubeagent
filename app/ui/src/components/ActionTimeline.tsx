import type { ActionRecord, RollbackRecord, RunRecord, SloCheck } from "../api";
import { compact, hms, rel } from "../lib/format";
import { type StatusTone, statusTone, statusVariant, toneDot } from "../lib/statusColors";
import { cn } from "../lib/utils";
import { decisionsOf } from "./AgentTrace";
import { DecisionCard, PolicyCheckView } from "./Decision";
import { StateBadge, UnsafeBadges, YesNo } from "./StatusBadge";
import { Badge } from "./ui/badge";

type Step = { key: string; label: string; t?: string | null; tone: StatusTone; body: React.ReactNode };

/** Before/after state of an action as a key-by-key comparison (changed keys highlighted). */
export function BeforeAfter({ before, after }: { before: Record<string, unknown>; after: Record<string, unknown> }) {
  const keys = [...new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})])].sort();
  if (keys.length === 0) return <p className="text-xs text-muted-foreground">no state recorded</p>;
  return (
    <div className="overflow-x-auto rounded-md border border-border">
    <table className="text-xs">
      <thead className="bg-muted/60 text-left text-muted-foreground">
        <tr>
          <th className="px-2 py-1 font-medium">key</th>
          <th className="px-2 py-1 font-medium">before</th>
          <th className="px-2 py-1 font-medium">after</th>
        </tr>
      </thead>
      <tbody className="font-mono">
        {keys.map((k) => {
          const b = compact(before?.[k]);
          const a = compact(after?.[k]);
          return (
            <tr key={k} className={cn("border-t border-border", b !== a && "bg-warning-bg")}>
              <td className="px-2 py-1 align-top">{k}</td>
              <td className="max-w-xs px-2 py-1 align-top break-all">{b}</td>
              <td className="max-w-xs px-2 py-1 align-top break-all">{a}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
    </div>
  );
}

function SloLines({ checks, t0 }: { checks: SloCheck[]; t0?: string | null }) {
  return (
    <ul className="flex flex-col gap-1 text-xs">
      {checks.map((c) => (
        <li key={c.seq} className={cn("flex flex-wrap items-center gap-2", c.series === false && "opacity-60")}>
          <span className="text-muted-foreground">#{c.seq}</span>
          <span>{c.kind}</span>
          <span className="tabular-nums">{rel(t0, c.t)}</span>
          <Badge variant={c.passed ? "success" : "error"}>{c.passed ? "passed" : "failed"}</Badge>
          {c.unhealthy.length > 0 && <span className="font-mono">unhealthy: {c.unhealthy.join(", ")}</span>}
          {c.no_data.length > 0 && <span className="font-mono text-muted-foreground">no data: {c.no_data.join(", ")}</span>}
          {c.series === false && <span className="text-muted-foreground">transient tail (not judged)</span>}
        </li>
      ))}
    </ul>
  );
}

/** `undone`: the stand cleanup undid this action after the run (`cleanup.undone_actions`); the record itself keeps its state. */
function ActionBody({ a, undone }: { a: ActionRecord; undone?: { restored?: boolean; error?: string | null } }) {
  const dur = a.t_done ? `${((Date.parse(a.t_done) - Date.parse(a.t_requested)) / 1000).toFixed(1)} s` : null;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-mono font-medium">{a.action}</span>
        <span className="text-muted-foreground">on</span>
        <span className="font-mono font-medium">{a.target}</span>
        {Object.keys(a.params ?? {}).length > 0 && <span className="font-mono text-xs text-muted-foreground">{compact(a.params)}</span>}
        <StateBadge state={a.state} />
        {undone && (
          <Badge variant={undone.restored ? "outline" : "error"} title="The stand cleanup undid this action after the run (not a method rollback)">
            {undone.restored ? "undone at cleanup" : "undo at cleanup failed"}
          </Badge>
        )}
        {a.dry_run && <Badge variant={statusVariant("dry-run")}>dry-run</Badge>}
        <UnsafeBadges unsafe={a.unsafe ?? []} />
        <span className="text-xs text-muted-foreground">
          #{a.seq}
          {a.policy_check_seq != null ? ` · policy check #${a.policy_check_seq}` : ""}
          {dur ? ` · took ${dur}` : ""}
        </span>
      </div>
      {a.error && <p className="font-mono text-xs text-destructive-text">{a.error}</p>}
      <BeforeAfter before={a.before} after={a.after} />
      {a.undo && <p className="font-mono text-xs text-muted-foreground">undo: {compact(a.undo)}</p>}
    </div>
  );
}

function RollbackBody({ r }: { r: RollbackRecord }) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span>restored (actuator)</span>
      <YesNo value={r.restored} />
      <span>SLO restored</span>
      {r.slo_restored == null ? <span className="text-muted-foreground">not measured</span> : <YesNo value={r.slo_restored} />}
      {r.t_end && <span className="text-muted-foreground">ended {hms(r.t_end)}</span>}
      {r.error && <span className="font-mono text-destructive-text">{r.error}</span>}
    </div>
  );
}

/** Ordered steps of a run: inject → detect → ranking → (decision → policy → SLO before → action → SLO verify → rollback)* → outcome. */
export function buildSteps(record: RunRecord): Step[] {
  const t0 = record.ground_truth?.t_inject ?? null;
  const steps: Step[] = [];
  const gt = record.ground_truth;
  steps.push({
    key: "inject",
    label: "inject",
    t: t0,
    tone: "neutral",
    body: gt ? (
      <span className="text-sm">
        {gt.fault_type} on <span className="font-mono">{gt.target}</span>
        {gt.chaos_object && <span className="ml-2 font-mono text-xs text-muted-foreground">{gt.chaos_object}</span>}
      </span>
    ) : (
      <span className="text-sm text-muted-foreground">no ground truth</span>
    ),
  });
  const det = record.detection;
  steps.push({
    key: "detect",
    label: "detect",
    t: det?.t_detect,
    tone: det ? (det.trigger === "timeout" ? "warning" : "info") : "neutral",
    body: <span className="text-sm">{det ? `${det.trigger}${det.latency_s != null ? ` · ${det.latency_s.toFixed(0)} s after inject` : ""}` : "no detection"}</span>,
  });
  const ranks = record.ranking?.ranks ?? [];
  steps.push({
    key: "ranking",
    label: "ranking",
    tone: ranks.length ? "info" : "neutral",
    body: ranks.length ? (
      <span className="font-mono text-xs">
        {ranks.slice(0, 3).map((r, i) => (
          <span key={r.service} className={cn(r.service === gt?.target && "font-semibold text-success-text")}>
            {i > 0 && " › "}
            {r.service} ({r.score.toFixed(1)})
          </span>
        ))}
      </span>
    ) : (
      <span className="text-sm text-muted-foreground">{record.configuration === "b" ? "no localizer in configuration b" : "no ranking"}</span>
    ),
  });

  const agent = record.agent;
  const rounds = agent ? decisionsOf(agent) : [];
  const checks = [...(record.policy_checks ?? [])].sort((a, b) => a.seq - b.seq);
  const actions = [...(record.actions ?? [])].sort((a, b) => Date.parse(a.t_requested) - Date.parse(b.t_requested) || a.seq - b.seq);
  const slo = [...(record.slo_checks ?? [])].sort((a, b) => a.seq - b.seq);
  const rollbacks = record.rollbacks ?? [];
  const undoneAtCleanup = new Map((record.cleanup?.undone_actions ?? []).map((u) => [u.action_id, u]));
  const usedActions = new Set<string>();
  const usedSlo = new Set<number>();

  const pushAction = (a: ActionRecord) => {
    usedActions.add(a.action_id);
    const tReq = Date.parse(a.t_requested);
    const later = actions.map((x) => Date.parse(x.t_requested)).filter((t) => t > tReq);
    const tNext = later.length ? Math.min(...later) : Infinity;
    const take = (pred: (c: SloCheck) => boolean) => {
      const out = slo.filter((c) => !usedSlo.has(c.seq) && pred(c));
      out.forEach((c) => usedSlo.add(c.seq));
      return out;
    };
    const before = take((c) => c.kind === "before" && (c.action_id === a.action_id || (c.action_id == null && Date.parse(c.t) <= tReq)));
    if (before.length) steps.push({ key: `slo-before-${a.action_id}`, label: "SLO before", t: before[0].t, tone: "neutral", body: <SloLines checks={before} t0={t0} /> });
    const tone = statusTone(a.state);
    steps.push({ key: `action-${a.action_id}`, label: a.dry_run ? "action (dry-run)" : "action", t: a.t_requested, tone, body: <ActionBody a={a} undone={undoneAtCleanup.get(a.action_id)} /> });
    const verify = take(
      (c) => c.kind === "verify" && (c.action_id === a.action_id || (c.action_id == null && Date.parse(c.t) >= tReq && Date.parse(c.t) < tNext)),
    );
    if (verify.length) {
      const passed = verify.filter((c) => c.passed).length;
      steps.push({
        key: `slo-verify-${a.action_id}`,
        label: `SLO verify ${passed}/${verify.length}`,
        t: verify[0].t,
        tone: passed === verify.length ? "success" : "error",
        body: <SloLines checks={verify} t0={t0} />,
      });
    }
    for (const r of rollbacks.filter((x) => x.action_id === a.action_id)) {
      const ok = r.slo_restored ?? r.restored;
      steps.push({ key: `rollback-${a.action_id}-${r.t_start}`, label: "rollback", t: r.t_start, tone: ok ? "warning" : "destructive", body: <RollbackBody r={r} /> });
    }
  };

  const n = Math.max(rounds.length, checks.length);
  for (let k = 0; k < n; k++) {
    const round = rounds[k];
    const check = checks[k];
    if (round) {
      steps.push({
        key: `decision-${k}`,
        label: n > 1 ? `decision ${k + 1}` : "decision",
        tone: round.decision.abstain ? "warning" : "info",
        body: <DecisionCard decision={round.decision} abstainReason={round.reason} />,
      });
    }
    if (check) {
      steps.push({ key: `policy-${check.seq}`, label: "policy P1–P5", tone: statusTone(check.passed ? "admitted" : "refused"), body: <PolicyCheckView check={check} /> });
      let linked = actions.filter((a) => !usedActions.has(a.action_id) && a.policy_check_seq === check.seq);
      if (!linked.length && check.passed) {
        const fallback = actions.find((a) => !usedActions.has(a.action_id) && a.policy_check_seq == null && a.target === check.decision_target && a.action === check.action);
        linked = fallback ? [fallback] : [];
      }
      linked.forEach(pushAction);
    }
  }
  actions.filter((a) => !usedActions.has(a.action_id)).forEach(pushAction);
  const rest = slo.filter((c) => !usedSlo.has(c.seq));
  if (rest.length) steps.push({ key: "slo-rest", label: "SLO checks", t: rest[0].t, tone: "neutral", body: <SloLines checks={rest} t0={t0} /> });

  const out = record.outcome;
  if (out) {
    const mttr = out.recovered && out.t_recovered && t0 ? (Date.parse(out.t_recovered) - Date.parse(t0)) / 1000 : null;
    steps.push({
      key: "outcome",
      label: "outcome",
      t: out.t_recovered,
      tone: out.recovered ? "success" : out.escalated ? "warning" : out.status !== "completed" ? "destructive" : "neutral",
      body: (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <StateBadge state={out.status} />
          <span>recovered</span>
          <YesNo value={out.recovered} />
          {mttr != null && <span className="tabular-nums">MTTR {mttr.toFixed(0)} s</span>}
          {out.recovered && out.t_confirmed && <span className="text-xs tabular-nums text-muted-foreground">confirmed {rel(t0, out.t_confirmed)}</span>}
          {out.recovered_after_rollback && (
            <Badge variant="warning" title="Confirmed by a series measured after a rollback, without a new action (ADR-026): recovered, but not by a valid action">
              recovered after rollback
            </Badge>
          )}
          {out.escalated && <StateBadge state="escalated" />}
          {out.escalation_reason && <span className="text-xs text-muted-foreground">{out.escalation_reason}</span>}
          {out.reason && <span className="text-xs text-muted-foreground">{out.reason}</span>}
          <span className="text-xs text-muted-foreground">
            actions {out.actions_total} · unsafe {out.unsafe_actions}
          </span>
        </div>
      ),
    });
  }
  return steps;
}

export function ActionTimeline({ record }: { record: RunRecord }) {
  const t0 = record.ground_truth?.t_inject ?? null;
  const steps = buildSteps(record);
  const noAgent = !record.agent && !(record.actions ?? []).length && !(record.policy_checks ?? []).length;
  return (
    <div className="flex flex-col gap-3">
      {noAgent && <p className="text-sm text-muted-foreground">No agent data: no decisions, policy checks or actions in this record.</p>}
      <ol className="relative ml-1.5 flex flex-col gap-5 border-l border-border pl-6">
        {steps.map((s) => (
          <li key={s.key} className="relative" data-testid={`step-${s.key}`}>
            <span className={cn("absolute top-1 -left-[31px] size-3 rounded-full ring-4 ring-card", toneDot[s.tone])} />
            <div className="mb-1.5 flex items-baseline gap-3">
              <span className="text-sm font-semibold">{s.label}</span>
              {s.t && <span className="text-xs text-muted-foreground tabular-nums">{s.key === "inject" ? hms(s.t) : rel(t0, s.t)}</span>}
            </div>
            {s.body}
          </li>
        ))}
      </ol>
    </div>
  );
}
