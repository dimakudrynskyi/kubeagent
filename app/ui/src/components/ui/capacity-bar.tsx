import { cn } from "../../lib/utils";

type Format = (n: number | null) => string;

const share = (n: number | null, of: number | null): number | null => (n === null || of === null || of <= 0 ? null : Math.max(0, Math.min(100, Math.round((n / of) * 100))));

function Row({ label, value, pct, format, strong }: { label: string; value: number | null; pct: number | null; format: Format; strong?: boolean }) {
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="text-muted-foreground">{label}</span>
        <span className="tabular-nums text-foreground">
          {format(value)}
          <span className="ml-2 text-muted-foreground">{pct === null ? "—" : `${pct} % of allocatable`}</span>
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-muted">
        <div className={cn("h-full rounded-full transition-[width] duration-[var(--duration-slow)]", strong ? "bg-primary" : "bg-primary/50")} style={{ width: `${pct ?? 0}%` }} />
      </div>
    </div>
  );
}

function Cell({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="truncate text-sm font-medium tabular-nums text-foreground">{children}</span>
    </div>
  );
}

/** Node or cluster capacity: usage and request reservation against allocatable. Unknown values render "—". */
export function CapacityBar({ title, used, requested, limited, allocatable, format }: { title: string; used: number | null; requested: number | null; limited: number | null; allocatable: number | null; format: Format }) {
  const usedPct = share(used, allocatable);
  const requestedPct = share(requested, allocatable);
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
      <h3 className="text-sm font-semibold text-foreground">{title}</h3>
      <div role="meter" aria-label={`${title} usage`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={usedPct ?? undefined} aria-valuetext={usedPct === null ? "unknown" : `${usedPct} % of allocatable`} className="flex flex-col gap-3">
        <Row label="In use" value={used} pct={usedPct} format={format} strong />
        <Row label="Reserved by requests" value={requested} pct={requestedPct} format={format} />
      </div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Cell label="Requested">{format(requested)}</Cell>
        <Cell label="Limited">{format(limited)}</Cell>
        <Cell label="Allocatable">{format(allocatable)}</Cell>
        <Cell label="Usage">{usedPct === null ? "—" : `${usedPct} %`}</Cell>
      </div>
    </div>
  );
}
