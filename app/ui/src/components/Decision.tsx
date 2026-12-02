import type { Decision, PolicyCheck } from "../api";
import { compact } from "../lib/format";
import { statusVariant } from "../lib/statusColors";
import { Badge } from "./ui/badge";
import { Tooltip } from "./ui/tooltip";

const RULES: Record<string, string> = {
  P1: "P1: target in the localizer's top-k (no-localizer variant: any service)",
  P2: "P2: action in Allowed(fault type of the hypothesis)",
  P3: "P3: an undo operator exists",
  P4: "P4: actions executed in the incident < N_max",
  P5: "P5: ≥ min_evidence independent evidence families cited",
};

/** Evidence text with `#<seq>` citations turned into links to the tool calls. */
export function Evidence({ text, onCite }: { text: string; onCite?: (seq: number) => void }) {
  const parts = text.split(/(#\d+\b)/);
  return (
    <>
      {parts.map((p, i) => {
        const m = /^#(\d+)$/.exec(p);
        if (!m || !onCite) return <span key={i}>{p}</span>;
        const seq = Number(m[1]);
        return (
          <button key={i} type="button" className="cursor-pointer rounded-sm font-mono font-medium text-primary underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring/40 focus-visible:outline-none" onClick={() => onCite(seq)} title={`tool call #${seq}`}>
            {p}
          </button>
        );
      })}
    </>
  );
}

export function DecisionCard({ decision, abstainReason, round, onCite }: { decision: Decision; abstainReason?: string | null; round?: number; onCite?: (seq: number) => void }) {
  const params = Object.fromEntries(Object.entries(decision.params ?? {}).filter(([, v]) => v != null));
  return (
    <div className="rounded-lg border border-border bg-card p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {round != null && <span className="text-xs font-medium text-muted-foreground">round {round}</span>}
        {decision.abstain ? (
          <Badge variant={statusVariant("abstain")}>abstain</Badge>
        ) : (
          <>
            <span className="font-mono font-medium">{decision.action}</span>
            <span className="text-muted-foreground">on</span>
            <span className="font-mono font-medium">{decision.target}</span>
            {Object.keys(params).length > 0 && <span className="font-mono text-xs text-muted-foreground">{compact(params)}</span>}
          </>
        )}
        <span className="ml-auto text-xs text-muted-foreground tabular-nums">confidence {decision.confidence.toFixed(2)}</span>
      </div>
      {decision.fault_hypothesis && (
        <p className="mt-1 text-xs text-muted-foreground">
          hypothesis <span className="font-mono text-foreground">{decision.fault_hypothesis}</span>
        </p>
      )}
      {abstainReason && <p className="mt-1 text-xs text-warning-text">abstain reason: {abstainReason}</p>}
      {decision.evidence.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-xs marker:text-muted-foreground">
          {decision.evidence.map((e, i) => (
            <li key={i}>
              <Evidence text={e} onCite={onCite} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function PolicyCheckView({ check }: { check: PolicyCheck }) {
  return (
    <div className="flex flex-col gap-1 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={statusVariant(check.passed ? "admitted" : "refused")}>{check.passed ? "admitted" : "refused"}</Badge>
        <span className="text-xs text-muted-foreground">check #{check.seq}</span>
        <span className="font-mono text-xs">
          {check.action ?? "no action"} → {check.decision_target || "–"}
        </span>
        {check.variant !== "default" && <Badge variant="info">{check.variant}</Badge>}
        {check.failed_rules.map((r) => (
          <Tooltip key={r} content={RULES[r]}>
            <Badge variant={statusVariant(r)} tabIndex={0}>
              {r}
            </Badge>
          </Tooltip>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">
        evidence sources: {check.evidence_sources.length ? check.evidence_sources.join(", ") : "none"}
      </p>
      {check.detail && <p className="text-xs whitespace-pre-wrap text-muted-foreground">{check.detail}</p>}
    </div>
  );
}
