import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { Activity, CircleAlert, Network, Server, ServerCrash, Timer } from "lucide-react";
import { api, errorText } from "../api";
import { DependencyGraph } from "../components/DependencyGraph";
import { StateBadge } from "../components/StatusBadge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { PageHeader } from "../components/ui/page-header";
import { DataTableSkeleton, StatCardsSkeleton } from "../components/ui/skeleton";
import { StatCard } from "../components/ui/stat-card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { hms } from "../lib/format";
import { markFresh } from "../lib/freshness";
import { cn } from "../lib/utils";
import { navItem } from "../layouts/nav";

const NAV = navItem("/");

const fmt = (v: number | null, digits: number) => (v === null ? "–" : v.toFixed(digits));

export function OverviewPage() {
  const q = useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 5000 });
  useEffect(() => {
    if (q.dataUpdatedAt) markFresh("/", q.dataUpdatedAt);
  }, [q.dataUpdatedAt]);
  const d = q.data;
  const header = (
    <PageHeader
      icon={NAV.icon}
      title="Overview"
      description={NAV.description}
      actions={d?.t && <span className="text-xs text-muted-foreground tabular-nums">updated {hms(d.t)} UTC · every 5 s</span>}
    />
  );

  if (q.isLoading)
    return (
      <div className="flex flex-col gap-6">
        {header}
        <p className="sr-only">Reading the stand…</p>
        <StatCardsSkeleton />
        <Card>
          <CardContent className="pt-5">
            <DataTableSkeleton columns={8} rows={8} />
          </CardContent>
        </Card>
      </div>
    );
  if (q.isError || !d)
    return (
      <div className="flex flex-col gap-6">
        {header}
        <EmptyState icon={ServerCrash} title="Overview unavailable" description={q.error ? errorText(q.error) : String(q.error)} />
      </div>
    );

  const ready = d.nodes.filter((n) => n.ready).length;
  const degraded = (d.services ?? []).filter((s) => s.degraded);

  return (
    <div className="flex flex-col gap-6">
      {header}
      <section className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatCard icon={Timer} label="frontend p99" value={d.frontend ? `${d.frontend.p99_ms.toFixed(0)} ms` : "–"} />
        <StatCard icon={CircleAlert} label="frontend 5xx" value={d.frontend ? `${(d.frontend.error_rate * 100).toFixed(2)} %` : "–"} tone={d.frontend && d.frontend.error_rate >= 0.01 ? "destructive" : "success"} />
        <StatCard icon={Activity} label="frontend rps" value={d.frontend ? d.frontend.rps.toFixed(1) : "–"} />
        <StatCard icon={Server} label="nodes ready" value={`${ready}/${d.nodes.length}`} tone={d.nodes.length && ready === d.nodes.length ? "success" : "warning"} />
      </section>

      <Card>
        <CardHeader>
          <CardTitle>Services</CardTitle>
          {degraded.length > 0 && <StateBadge state="degraded" className="ml-auto" />}
          <CardDescription>CPU and memory per service; p50/p99 latency (ms) against the reference p99 (p90 over the last 30 min); share of failed calls. Degraded = unhealthy by the SLO checker; services with too few calls are not judged.</CardDescription>
        </CardHeader>
        <CardContent>
          {(d.services ?? []).length === 0 ? (
            <EmptyState compact icon={Server} title="No service metrics" description={d.error ?? "Prometheus returned no series."} />
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>service</TableHead>
                  <TableHead>traced</TableHead>
                  <TableHead className="text-right">cpu</TableHead>
                  <TableHead className="text-right">mem</TableHead>
                  <TableHead className="text-right">p50</TableHead>
                  <TableHead className="text-right">p99</TableHead>
                  <TableHead className="text-right">p99 ref</TableHead>
                  <TableHead className="text-right">5xx</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(d.services ?? []).map((s) => (
                  <TableRow key={s.service} className={cn(s.degraded && "bg-destructive-bg hover:bg-destructive-bg")}>
                    <TableCell className="font-mono">
                      <span className="inline-flex items-center gap-2">
                        <span className={cn("size-1.5 rounded-full", s.degraded ? "bg-destructive" : "bg-success")} aria-hidden />
                        {s.service}
                      </span>
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {s.traced ? "yes" : "client-side"}
                      {s.insufficient_data && <span className="ml-2 text-xs">· too few calls</span>}
                    </TableCell>
                    <TableCell className="text-right">{(s.cpu_ratio * 100).toFixed(0)} %</TableCell>
                    <TableCell className="text-right">{(s.mem_bytes / 2 ** 20).toFixed(0)} Mi</TableCell>
                    <TableCell className="text-right">{s.p50_ms.toFixed(1)}</TableCell>
                    <TableCell className={cn("text-right", s.degraded && "font-semibold text-destructive-text")}>{fmt(s.p99_ms, 1)}</TableCell>
                    <TableCell className="text-right text-muted-foreground">{fmt(s.p99_ref_ms, 1)}</TableCell>
                    <TableCell className="text-right">{s.error_rate === null ? "–" : `${(s.error_rate * 100).toFixed(2)} %`}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Network className="size-4 text-muted-foreground" aria-hidden />
            Dependency graph
          </CardTitle>
          <CardDescription>Jaeger, last 10 min; edge labels are call counts, degraded services are outlined.</CardDescription>
        </CardHeader>
        <CardContent>
          <DependencyGraph nodes={d.graph.nodes} edges={d.graph.edges} degraded={new Set(degraded.map((s) => s.service))} />
        </CardContent>
      </Card>
    </div>
  );
}
