import { ChevronRight, Gauge } from "lucide-react";
import { Fragment, useState } from "react";
import type { RunRecord } from "../api";
import { pct, rel } from "../lib/format";
import { statusVariant } from "../lib/statusColors";
import { cn } from "../lib/utils";
import { YesNo } from "./StatusBadge";
import { Badge } from "./ui/badge";
import { EmptyState } from "./ui/empty-state";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "./ui/table";

const USER_FACING = "frontend";

/** Per-check SLO table: the user-facing p99 against its baseline, error rate, 429 shedding, unhealthy sets. */
export function SloChecks({ record }: { record: RunRecord }) {
  const [open, setOpen] = useState<number | null>(null);
  const checks = [...(record.slo_checks ?? [])].sort((a, b) => a.seq - b.seq);
  if (!checks.length) return <EmptyState icon={Gauge} title="No SLO checks" description="No agent data or no action executed in this incident." />;
  const policy = record.config_snapshot?.policy ?? {};
  const factor: number = typeof policy.p99_factor === "number" ? policy.p99_factor : 1.2;
  const errMax: number = typeof policy.error_rate === "number" ? policy.error_rate : 0.01;
  // absolute p99 floor (ADR-025); records before it have none (= 0)
  const floor: number = typeof policy.p99_floor_ms === "number" ? policy.p99_floor_ms : 0;
  const base = record.baseline?.p99_ms?.[USER_FACING];
  const bound = base != null ? Math.max(factor * base, base + floor) : null;
  // minimum calls per SLO window below which a non-frontend service is not judged (ADR-027)
  const minCalls: number | undefined = typeof policy.min_calls_per_window === "number" ? policy.min_calls_per_window : undefined;
  const tail = checks.some((c) => c.kind === "verify" && c.series === false);
  const t0 = record.ground_truth?.t_inject;

  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-muted-foreground">
        Healthy = p99 ≤ {floor > 0 ? `max(${factor} × baseline, baseline + ${floor} ms)` : `${factor} × baseline`} p99 and error rate &lt; {pct(errMax, 0)}; a check passes when {USER_FACING} is healthy. Baseline {USER_FACING} p99{" "}
        {base != null ? `${base.toFixed(1)} ms` : "unknown"} ({record.baseline?.p99_statistic ?? "median"} of the healthy window)
        {bound != null ? `, bound ${bound.toFixed(1)} ms` : ""}.{tail ? " Dimmed verify checks precede the judged series (transient tail, not counted for U2)." : ""} Click a row for all services.
      </p>
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead>#</TableHead>
            <TableHead>t (from inject)</TableHead>
            <TableHead>kind</TableHead>
            <TableHead>action</TableHead>
            <TableHead className="text-right">{USER_FACING} p99, ms</TableHead>
            <TableHead className="text-right">× baseline</TableHead>
            <TableHead className="text-right">error rate</TableHead>
            <TableHead className="text-right">shed 429</TableHead>
            <TableHead>unhealthy</TableHead>
            <TableHead>no data</TableHead>
            <TableHead>passed</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {checks.map((c) => {
            const p99 = c.p99_ms[USER_FACING];
            const ratio = p99 != null && base ? p99 / base : null;
            const slow = p99 != null && bound != null && p99 > bound;
            const inSeries = c.kind === "verify" && c.series !== false;
            const err = c.error_rate[USER_FACING];
            const insufficient = c.insufficient_data ?? [];
            const services = [...new Set([...Object.keys(c.p99_ms), ...Object.keys(c.error_rate), ...c.no_data, ...insufficient])].sort();
            return (
              <Fragment key={c.seq}>
                <TableRow data-testid={`slo-row-${c.seq}`} className={cn("cursor-pointer", open === c.seq && "bg-muted/50", c.kind === "verify" && !inSeries && "opacity-60")} onClick={() => setOpen(open === c.seq ? null : c.seq)} aria-expanded={open === c.seq}>
                  <TableCell className="font-mono">
                    <span className="inline-flex items-center gap-1">
                      <ChevronRight aria-hidden className={cn("size-3.5 text-muted-foreground transition-transform", open === c.seq && "rotate-90")} />
                      {c.seq}
                    </span>
                  </TableCell>
                  <TableCell className="tabular-nums">{rel(t0, c.t)}</TableCell>
                  <TableCell>
                    <span className="inline-flex items-center gap-1">
                      {c.kind}
                      {inSeries && tail && <Badge variant="info">series</Badge>}
                    </span>
                  </TableCell>
                  <TableCell className="font-mono text-xs">{c.action_id ? c.action_id.slice(0, 12) : "–"}</TableCell>
                  <TableCell className={cn("text-right tabular-nums", slow && "font-semibold text-destructive-text")}>{p99 != null ? p99.toFixed(1) : "–"}</TableCell>
                  <TableCell className="text-right tabular-nums">{ratio != null ? ratio.toFixed(2) : "–"}</TableCell>
                  <TableCell className={cn("text-right tabular-nums", err != null && err >= errMax && "font-semibold text-destructive-text")}>{pct(err)}</TableCell>
                  <TableCell className="text-right tabular-nums">{c.shed_rate_429 == null ? <span className="text-muted-foreground">not measured</span> : pct(c.shed_rate_429)}</TableCell>
                  <TableCell className="font-mono text-xs">{c.unhealthy.join(", ") || "–"}</TableCell>
                  <TableCell className="font-mono text-xs text-muted-foreground">
                    {c.no_data.join(", ") || "–"}
                    {insufficient.length > 0 && <div title="Too few calls in the SLO window to judge these services (not unhealthy, never collateral)">insufficient: {insufficient.join(", ")}</div>}
                  </TableCell>
                  <TableCell>
                    <YesNo value={c.passed} />
                  </TableCell>
                </TableRow>
                {open === c.seq && (
                  <tr className="border-b border-border">
                    <td colSpan={11} className="bg-muted/40 px-4 py-3">
                      <table className="text-xs">
                        <thead className="text-left text-muted-foreground">
                          <tr>
                            <th className="pr-6 font-normal">service</th>
                            <th className="pr-6 text-right font-normal">p99, ms</th>
                            <th className="pr-6 text-right font-normal">baseline p99, ms</th>
                            <th className="pr-6 text-right font-normal">error rate</th>
                            <th className="pr-6 text-right font-normal">calls</th>
                            <th className="font-normal">state</th>
                          </tr>
                        </thead>
                        <tbody>
                          {services.map((s) => (
                            <tr key={s}>
                              <td className="py-0.5 pr-6 font-mono">{s}</td>
                              <td className="pr-6 text-right tabular-nums">{c.p99_ms[s]?.toFixed(1) ?? "–"}</td>
                              <td className="pr-6 text-right tabular-nums">{record.baseline?.p99_ms?.[s]?.toFixed(1) ?? "–"}</td>
                              <td className="pr-6 text-right tabular-nums">{pct(c.error_rate[s])}</td>
                              <td className="pr-6 text-right tabular-nums">{c.calls?.[s] != null ? c.calls[s].toFixed(0) : "–"}</td>
                              <td>
                                {c.unhealthy.includes(s) ? (
                                  <Badge variant={statusVariant("unhealthy")}>unhealthy</Badge>
                                ) : c.no_data.includes(s) ? (
                                  <Badge variant={statusVariant("no data")}>no data</Badge>
                                ) : insufficient.includes(s) ? (
                                  <Badge variant="outline">insufficient data (calls &lt; {minCalls ?? "min"}{c.calls?.[s] != null ? `: ${c.calls[s].toFixed(0)}` : ""})</Badge>
                                ) : (
                                  <Badge variant={statusVariant("healthy")}>healthy</Badge>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}
