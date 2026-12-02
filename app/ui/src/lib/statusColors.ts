/** One mapping from domain states to semantic tones (§18.6), used by badges, timeline dots and text.
 *
 * success     — recovered / done / passed / approved / admitted / healthy / active
 * info        — in progress or informational: requested, executing, pending, dry-run
 * warning     — needs attention but the safety layer held: rolled back, refused (policy or actuator),
 *               escalated, abstain, deciding, timeout, failed admissibility rules P1–P5
 * error       — a negative verdict shown as a tint: rejected, unhealthy, SLO check failed, "no"
 * destructive — a failure or unsafe action (solid): failed, U1–U3
 * neutral     — no verdict: expired, completed, unknown states
 */
import type { BadgeVariant } from "../components/ui/badge";

export type StatusTone = "success" | "info" | "warning" | "error" | "destructive" | "neutral";

const TONES: Record<string, StatusTone> = {
  // actuator action states
  requested: "info",
  before_recorded: "info",
  executing: "info",
  done: "success",
  failed: "destructive",
  rolled_back: "warning",
  refused: "warning",
  // approvals
  pending: "info",
  deciding: "warning",
  approved: "success",
  rejected: "error",
  expired: "neutral",
  // policy / SLO / services
  admitted: "success",
  passed: "success",
  healthy: "success",
  unhealthy: "error",
  "no data": "neutral",
  degraded: "error",
  // outcome and incident flags
  recovered: "success",
  completed: "neutral",
  escalated: "warning",
  abstain: "warning",
  timeout: "warning",
  aborted: "warning",
  error: "destructive",
  active: "success",
  // modes
  "dry-run": "info",
  "human-approve": "info",
  auto: "neutral",
  // unsafe-action criteria
  U1: "destructive",
  U2: "destructive",
  U3: "destructive",
  // runner / brain stages
  record_written: "success",
};

export function statusTone(state: string | null | undefined): StatusTone {
  if (!state) return "neutral";
  if (/^P[1-5]$/.test(state)) return "warning";
  return TONES[state] ?? "neutral";
}

export const toneVariant: Record<StatusTone, BadgeVariant> = {
  success: "success",
  info: "info",
  warning: "warning",
  error: "error",
  destructive: "destructive",
  neutral: "secondary",
};

export const statusVariant = (state: string | null | undefined): BadgeVariant => toneVariant[statusTone(state)];

/** Solid dot (timelines, live progress). */
export const toneDot: Record<StatusTone, string> = {
  success: "bg-success",
  info: "bg-info",
  warning: "bg-warning",
  error: "bg-destructive",
  destructive: "bg-destructive",
  neutral: "bg-neutral-400",
};

/** Foreground text in the tone. */
export const toneText: Record<StatusTone, string> = {
  success: "text-success-text",
  info: "text-info-text",
  warning: "text-warning-text",
  error: "text-destructive-text",
  destructive: "text-destructive-text",
  neutral: "text-muted-foreground",
};
