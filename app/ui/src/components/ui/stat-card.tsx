import type { LucideIcon } from "lucide-react";
import { cn } from "../../lib/utils";
import { type StatusTone, toneText } from "../../lib/statusColors";

/** KPI tile (§12.3 stats row). `tone` colours the value (success / destructive …). */
export function StatCard({ label, value, tone = "neutral", icon: Icon, hint, className }: { label: string; value: React.ReactNode; tone?: StatusTone; icon?: LucideIcon; hint?: React.ReactNode; className?: string }) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-1 rounded-xl border border-border bg-card p-4 shadow-sm", className)}>
      <div className="flex items-center gap-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">
        {Icon && <Icon className="size-3.5 shrink-0" aria-hidden />}
        <span className="truncate">{label}</span>
      </div>
      <div className={cn("truncate text-xl font-semibold tabular-nums", tone === "neutral" ? "text-foreground" : toneText[tone])} title={typeof value === "string" ? value : undefined}>
        {value}
      </div>
      {hint && <div className="text-xs text-muted-foreground">{hint}</div>}
    </div>
  );
}
