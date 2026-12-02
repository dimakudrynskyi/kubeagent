import type { Configuration, Mode } from "../api";

/** Inject rules of `InjectSerializer` (apps/control/serializers.py):
 * (a), (g): no LLM is used → llm null, mode auto; (b), (full): llm required, any mode;
 * (v): llm required, mode dry-run (a recommendation is never executed). */
export function injectRules(conf: Configuration): { llm: boolean; modes: Mode[]; note: string | null } {
  if (conf === "a" || conf === "g") return { llm: false, modes: ["auto"], note: `configuration ${conf} uses no LLM and has nothing to approve or simulate: LLM none, mode auto` };
  if (conf === "v") return { llm: true, modes: ["dry-run"], note: "configuration v only recommends: mode dry-run" };
  return { llm: true, modes: ["dry-run", "human-approve", "auto"], note: null };
}

/** Friendly labels of `incident.stage` stages (runner, then brain). */
export const STAGE_LABELS: Record<string, string> = {
  queued: "Queued",
  baseline: "Measuring baseline",
  injected: "Fault injected",
  detecting: "Detecting",
  detected: "Anomaly detected",
  ranked: "Ranked by the localizer",
  remediating: "Remediating",
  slo_before: "SLO before the action",
  deciding: "Agent deciding",
  policy: "Policy check P1–P5",
  awaiting_approval: "Awaiting approval",
  acting: "Executing the action",
  verifying: "Verifying the SLO",
  rollback: "Rolling back",
  done: "Remediation done",
  cleanup: "Cleaning up",
  record_written: "Record written",
  failed: "Failed",
};
/** Pipeline order of the runner's stages (`failed` can follow any of them). */
export const RUNNER_STAGES = ["queued", "baseline", "injected", "detecting", "detected", "ranked", "remediating", "cleanup", "record_written"];
/** Pipeline order of the brain's stages while the runner is `remediating` (`rollback` only when the SLO got worse). */
export const BRAIN_STAGES = ["slo_before", "deciding", "policy", "awaiting_approval", "acting", "verifying", "rollback", "done"];
export const stageLabel = (stage: string) => STAGE_LABELS[stage] ?? stage;
