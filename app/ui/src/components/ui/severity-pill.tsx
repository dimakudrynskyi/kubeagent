import { Badge, type BadgeVariant } from "./badge";

export type SeverityLevel = "critical" | "warning" | "info" | "healthy" | "stale" | "degraded";

const VARIANT: Record<SeverityLevel, BadgeVariant> = {
  critical: "destructive",
  warning: "warning",
  info: "info",
  healthy: "success",
  stale: "secondary",
  degraded: "warning",
};

/** Severity or health word as a badge; the text always carries the meaning, colour only reinforces it. */
export function SeverityPill({ severity }: { severity: SeverityLevel }) {
  return <Badge variant={VARIANT[severity]}>{severity}</Badge>;
}
