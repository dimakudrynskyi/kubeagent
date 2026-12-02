import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Activity, Crosshair, ServerCrash, SearchX, ShieldCheck, Timer, X } from "lucide-react";
import { useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorText, type ExperimentSummary } from "../api";
import { StateBadge } from "../components/StatusBadge";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import { Card, CardContent } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { FilterBar } from "../components/ui/filter-bar";
import { Input } from "../components/ui/input";
import { PageHeader } from "../components/ui/page-header";
import { Pagination } from "../components/ui/pagination";
import { Select } from "../components/ui/select";
import { DataTableSkeleton, StatCardsSkeleton } from "../components/ui/skeleton";
import { StatCard } from "../components/ui/stat-card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { navItem } from "../layouts/nav";
import { incidentPath, pct, usd } from "../lib/format";
import { markFresh } from "../lib/freshness";
import { cn, linkClass } from "../lib/utils";

const NAV = navItem("/incidents");
const FILTERS = ["experiment_id", "configuration", "fault_type", "target", "outcome_status", "llm", "scenario_id"] as const;
const TEXT_FILTERS = ["experiment_id", "configuration", "fault_type", "target", "outcome_status"] as const;
const PAGE_SIZE = 50; // REST_FRAMEWORK PAGE_SIZE (web/control/settings.py)

const DASH = "—";

/** KPI row of one experiment: Incidents = n; Recovered share = Σ recovered / Σ recovery_defined; median MTTR of the `full` row; AC@1. */
function ExperimentKpis({ exp }: { exp: ExperimentSummary }) {
  const rows = exp.remediation ?? [];
  const defined = rows.reduce((a, r) => a + r.recovery_defined, 0);
  const recovered = rows.reduce((a, r) => a + r.recovered, 0);
  const full = rows.find((r) => r.configuration === "full");
  const ac1 = exp.metrics?.overall?.ac1;
  return (
    <section aria-label="Experiment summary" className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <StatCard icon={Activity} label="Incidents" value={String(exp.n)} hint={exp.experiment_id} />
      <StatCard icon={ShieldCheck} label="Recovered share" value={defined > 0 ? pct(recovered / defined, 1) : DASH} hint={defined > 0 ? `${recovered} / ${defined} with a defined outcome` : undefined} />
      <StatCard icon={Timer} label="Median MTTR" value={full?.mttr_median_s != null ? `${full.mttr_median_s.toFixed(0)} s` : DASH} hint={full ? undefined : "full method only"} />
      <StatCard icon={Crosshair} label="AC@1" value={typeof ac1 === "number" ? pct(ac1, 1) : DASH} />
    </section>
  );
}

export function IncidentsPage() {
  const [params, setParams] = useSearchParams();
  const filters = Object.fromEntries(FILTERS.map((f) => [f, params.get(f) ?? ""]).filter(([, v]) => v));
  const page = Number(params.get("page") || "1");
  const q = useQuery({ queryKey: ["incidents", filters, page], queryFn: () => api.incidents({ ...filters, page: String(page) }), placeholderData: keepPreviousData });
  const set = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v);
    else next.delete(k);
    if (k !== "page") next.delete("page");
    setParams(next);
  };
  const experimentId = filters.experiment_id;
  const ex = useQuery({ queryKey: ["experiments"], queryFn: api.experiments, enabled: !!experimentId });
  const exp = experimentId ? ex.data?.find((e) => e.experiment_id === experimentId) : undefined;
  useEffect(() => {
    if (q.dataUpdatedAt) markFresh("/incidents", q.dataUpdatedAt);
  }, [q.dataUpdatedAt]);
  const rows = q.data?.results ?? [];
  const options = (key: "llm" | "scenario_id") => {
    const values = new Set(rows.map((i) => i[key]).filter(Boolean));
    if (params.get(key)) values.add(params.get(key) as string);
    return [...values].sort();
  };
  const filtered = Object.keys(filters).length > 0;
  const active = FILTERS.filter((f) => filters[f]);
  const reset = () => setParams(new URLSearchParams());
  const pages = q.data ? Math.max(1, Math.ceil(q.data.count / PAGE_SIZE)) : 1;

  return (
    <div className="flex flex-col gap-5">
      <PageHeader icon={NAV.icon} title="Incidents" description={NAV.description} actions={q.isError && q.data && <Badge variant="error">refresh failed: {errorText(q.error)}</Badge>} />
      {experimentId && (ex.isLoading ? <StatCardsSkeleton /> : exp && <ExperimentKpis exp={exp} />)}
      <FilterBar onReset={reset} canReset={filtered} onRefresh={() => q.refetch()} refreshing={q.isFetching}>
        {TEXT_FILTERS.map((f) => (
          <Input key={f} aria-label={f} className="w-full sm:w-44" placeholder={f} value={params.get(f) ?? ""} onChange={(e) => set(f, e.target.value)} />
        ))}
        <Select aria-label="llm" wrapperClassName="w-full sm:w-40" value={params.get("llm") ?? ""} onChange={(e) => set("llm", e.target.value)}>
          <option value="">all LLMs</option>
          {options("llm").map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </Select>
        <Select aria-label="scenario_id" wrapperClassName="w-full sm:w-56" value={params.get("scenario_id") ?? ""} onChange={(e) => set("scenario_id", e.target.value)}>
          <option value="">all scenarios</option>
          {options("scenario_id").map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </Select>
      </FilterBar>
      {active.length > 0 && (
        <ul aria-label="Active filters" className="flex flex-wrap gap-1.5">
          {active.map((f) => (
            <li key={f}>
              <Badge variant="outline" className="gap-1.5 font-mono">
                {`${f}: ${filters[f]}`}
                <button type="button" aria-label={`Clear ${f}`} className="rounded-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" onClick={() => set(f, "")}>
                  <X aria-hidden className="size-3" />
                </button>
              </Badge>
            </li>
          ))}
        </ul>
      )}
      <Card>
        <CardContent className="pt-4">
          {q.isLoading ? (
            <DataTableSkeleton columns={10} />
          ) : !q.data ? (
            <EmptyState
              icon={ServerCrash}
              title="Incidents could not be loaded"
              description={q.isError ? errorText(q.error) : undefined}
              action={
                <Button variant="outline" size="sm" onClick={() => q.refetch()}>
                  Retry
                </Button>
              }
            />
          ) : rows.length === 0 ? (
            <EmptyState
              icon={SearchX}
              title={filtered ? "No incidents match these filters" : "No incidents yet"}
              description={filtered ? "Change or reset the filters." : "Run records appear here once a run is finished and imported."}
              action={
                filtered && (
                  <Button variant="outline" size="sm" onClick={reset}>
                    Reset filters
                  </Button>
                )
              }
            />
          ) : (
            (
              <div className="flex flex-col gap-3">
                <Table className={cn(q.isPlaceholderData && "opacity-60")}>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>status</TableHead>
                      <TableHead>run</TableHead>
                      <TableHead>fault → target</TableHead>
                      <TableHead>config</TableHead>
                      <TableHead>LLM</TableHead>
                      <TableHead>trigger · detect</TableHead>
                      <TableHead className="text-right">rank</TableHead>
                      <TableHead className="text-right">actions</TableHead>
                      <TableHead className="text-right">MTTR</TableHead>
                      <TableHead className="text-right">cost</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {rows.map((i) => (
                      <TableRow className="h-9" key={`${i.experiment_id}/${i.run_id}`}>
                        <TableCell>
                          <div className="flex flex-nowrap items-center gap-1 whitespace-nowrap">
                            <StateBadge state={i.outcome_status} />
                            {i.recovered && <StateBadge state="recovered" />}
                            {i.escalated && <StateBadge state="escalated" />}
                          </div>
                        </TableCell>
                        <TableCell className="font-mono text-xs whitespace-nowrap" title={i.experiment_id || undefined}>
                          <Link className={linkClass} to={incidentPath(i)}>
                            {i.run_id}
                          </Link>
                        </TableCell>
                        <TableCell className="whitespace-nowrap">
                          {i.fault_type} → <span className="font-mono">{i.target}</span>
                        </TableCell>
                        <TableCell>{i.configuration}</TableCell>
                        <TableCell className="font-mono text-xs">{i.llm || "—"}</TableCell>
                        <TableCell className="whitespace-nowrap text-muted-foreground tabular-nums">
                          {i.trigger || "–"} · {i.detection_latency_s != null ? `${i.detection_latency_s.toFixed(0)} s` : "–"}
                        </TableCell>
                        <TableCell className={cn("text-right tabular-nums", i.rank_of_truth === 1 && "font-semibold text-success-text")}>{i.rank_of_truth ?? "–"}</TableCell>
                        <TableCell className="text-right tabular-nums">{i.actions_count}</TableCell>
                        <TableCell className="text-right tabular-nums">{i.mttr_s != null ? `${i.mttr_s.toFixed(0)} s` : "–"}</TableCell>
                        <TableCell className="text-right tabular-nums">{i.llm ? usd(i.cost_usd) : "—"}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                <Pagination page={page} pages={pages} count={q.data.count} noun="runs" hasPrev={!!q.data.previous} hasNext={!!q.data.next} onPage={(p) => set("page", String(p))} />
              </div>
            )
          )}
        </CardContent>
      </Card>
    </div>
  );
}
