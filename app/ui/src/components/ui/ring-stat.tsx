import type { LucideIcon } from "lucide-react";
import { type StatusTone, toneText } from "../../lib/statusColors";
import { cn } from "../../lib/utils";

const RADIUS = 16;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

const toneStroke: Record<StatusTone, string> = {
  success: "stroke-success",
  info: "stroke-info",
  warning: "stroke-warning",
  error: "stroke-destructive",
  destructive: "stroke-destructive",
  neutral: "stroke-muted-foreground",
};

/** Ring when the share of a total matters (4 of 4 pods running); a plain number otherwise. */
export function RingStat({ label, value, total, icon: Icon, hint, tone, className }: { label: string; value: number; total?: number; icon?: LucideIcon; hint?: string; tone?: StatusTone; className?: string }) {
  const hasRing = total !== undefined;
  const pct = hasRing && total > 0 ? Math.min(100, Math.floor((value / total) * 100)) : 0;
  const ringTone: StatusTone = tone ?? (!hasRing || total <= 0 ? "neutral" : value === 0 ? "destructive" : value >= total ? "success" : "warning");
  const base = hasRing ? `${label} ${value} of ${total} (${pct} %)` : `${label} ${value}`;
  const ariaLabel = hint ? `${base} — ${hint}` : base;
  return (
    <div role="img" aria-label={ariaLabel} className={cn("flex min-w-0 items-center gap-3 rounded-xl border border-border bg-card p-4", className)}>
      {hasRing && (
        <svg viewBox="0 0 40 40" className="size-12 shrink-0 -rotate-90" aria-hidden>
          <circle cx="20" cy="20" r={RADIUS} fill="none" strokeWidth="4" className="stroke-muted" />
          <circle
            cx="20"
            cy="20"
            r={RADIUS}
            fill="none"
            strokeWidth="4"
            strokeLinecap="round"
            strokeDasharray={CIRCUMFERENCE}
            strokeDashoffset={CIRCUMFERENCE * (1 - pct / 100)}
            className={cn(toneStroke[ringTone], "transition-[stroke-dashoffset] duration-[var(--duration-slow)]")}
          />
        </svg>
      )}
      <div className="flex min-w-0 flex-col gap-0.5">
        <div className="flex items-center gap-1.5 text-xs font-medium tracking-wide text-muted-foreground uppercase">
          {Icon && <Icon className="size-3.5 shrink-0" aria-hidden />}
          <span className="truncate">{label}</span>
        </div>
        <div className="flex items-baseline gap-1 tabular-nums">
          <span className={cn("text-[28px] leading-8 font-semibold", tone && tone !== "neutral" ? toneText[tone] : "text-foreground")}>{value}</span>
          {hasRing && <span className="text-sm text-muted-foreground">/ {total}</span>}
        </div>
        {hint && <div className="truncate text-xs text-muted-foreground">{hint}</div>}
      </div>
    </div>
  );
}
