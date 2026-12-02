import { Check, X } from "lucide-react";
import { cn } from "../../lib/utils";

/** Pipeline progress. Each state has its own shape: check (done), filled dot (current, pulsing unless reduced motion; X when failed), empty ring (ahead). */
export function StageStepper({ stages, current, failed = false, labels }: { stages: string[]; current: string | null; failed?: boolean; labels?: (s: string) => string }) {
  const currentIdx = current === null ? -1 : stages.indexOf(current);
  return (
    <ol className="flex flex-wrap items-center gap-x-4 gap-y-2">
      {stages.map((s, idx) => {
        const state = idx < currentIdx ? "done" : idx === currentIdx ? "current" : "future";
        return (
          <li key={s} aria-current={state === "current" ? "step" : undefined} className={cn("flex items-center gap-1.5 text-sm", state === "future" ? "text-muted-foreground" : "text-foreground", state === "current" && "font-semibold")}>
            {state === "done" && (
              <span data-testid="step-done" className="flex size-4 shrink-0 items-center justify-center rounded-full bg-success text-primary-foreground" aria-hidden>
                <Check className="size-3" strokeWidth={3} />
              </span>
            )}
            {state === "current" && failed && (
              <span data-testid="step-failed" className="flex size-4 shrink-0 items-center justify-center rounded-full bg-destructive text-destructive-foreground" aria-hidden>
                <X className="size-3" strokeWidth={3} />
              </span>
            )}
            {state === "current" && !failed && <span data-testid="step-current" className="size-3 shrink-0 rounded-full bg-info motion-safe:animate-pulse" aria-hidden />}
            {state === "future" && <span data-testid="step-future" className="size-3 shrink-0 rounded-full border border-border" aria-hidden />}
            <span>{labels ? labels(s) : s}</span>
            {state === "current" && failed ? <span className="text-xs font-medium text-destructive-text">failed</span> : <span className="sr-only">({state})</span>}
          </li>
        );
      })}
    </ol>
  );
}
