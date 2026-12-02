import { useQuery } from "@tanstack/react-query";
import { FlaskConical } from "lucide-react";
import { api, errorText, type RemediationRow } from "../api";
import { Callout } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { PageHeader } from "../components/ui/page-header";
import { DataTableSkeleton } from "../components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { navItem } from "../layouts/nav";
import { pct } from "../lib/format";
import { cn } from "../lib/utils";

const NAV = navItem("/experiments");
const fmt = (v: unknown) => (typeof v === "number" ? v.toFixed(3) : "–");

/** Remediation per configuration x LLM; only worth a table when some run had recovery defined or executed actions. */
function RemediationTable({ rows }: { rows: RemediationRow[] }) {
  const shown = rows.filter((r) => r.recovery_defined > 0 || r.executed_live > 0);
  if (shown.length === 0) return null;
  return (
    <div className="mt-5 flex flex-col gap-2">
      <h3 className="text-sm font-medium">Remediation (completed runs)</h3>
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead>configuration</TableHead>
            <TableHead>LLM</TableHead>
            <TableHead className="text-right">scored</TableHead>
            <TableHead className="text-right">recovered</TableHead>
            <TableHead className="text-right">MTTR median, s</TableHead>
            <TableHead className="text-right">unsafe actions / live</TableHead>
            <TableHead className="text-right">unsafe share</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {shown.map((r) => (
            <TableRow key={`${r.configuration}/${r.llm}`}>
              <TableCell>{r.configuration}</TableCell>
              <TableCell className="font-mono text-xs">{r.llm || "—"}</TableCell>
              <TableCell className="text-right tabular-nums">{r.scored}</TableCell>
              <TableCell className="text-right tabular-nums">
                {r.recovery_defined ? `${pct(r.recovered_share, 0)} (${r.recovered}/${r.recovery_defined})` : "–"}
              </TableCell>
              <TableCell className="text-right tabular-nums">{r.mttr_median_s != null ? r.mttr_median_s.toFixed(0) : "–"}</TableCell>
              <TableCell className="text-right tabular-nums">{r.executed_live ? `${r.unsafe_actions}/${r.executed_live}` : "–"}</TableCell>
              <TableCell className="text-right tabular-nums">{pct(r.unsafe_share, 0)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <p className="text-xs text-muted-foreground">Recovered = share of runs where recovery is defined (not (a), not dry-run). Unsafe share = live executed actions with any of U1–U3 / live executed actions, pooled over the slice. Rule-based (g) has no LLM.</p>
    </div>
  );
}

export function ExperimentsPage() {
  const q = useQuery({ queryKey: ["experiments"], queryFn: api.experiments });
  return (
    <div className="flex flex-col gap-5">
      <PageHeader icon={NAV.icon} title="Experiments" description={NAV.description} />
      {q.isLoading && (
        <Card>
          <CardContent className="pt-5">
            <DataTableSkeleton columns={7} rows={5} />
          </CardContent>
        </Card>
      )}
      {q.isError && <Callout variant="destructive">{errorText(q.error)}</Callout>}
      {q.data?.length === 0 && <EmptyState icon={FlaskConical} title="No experiments yet" description="Aggregates appear once run records with an experiment id are imported." />}
      {(q.data ?? []).map((e) => (
        <Card key={e.experiment_id}>
          <CardHeader>
            <CardTitle className="font-mono text-sm">{e.experiment_id}</CardTitle>
            <Badge variant="secondary">{e.n} runs</Badge>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>slice</TableHead>
                  <TableHead className="text-right">n</TableHead>
                  <TableHead className="text-right">AC@1</TableHead>
                  <TableHead className="text-right">AC@3</TableHead>
                  <TableHead className="text-right">MRR</TableHead>
                  <TableHead className="text-right">detected</TableHead>
                  <TableHead className="text-right">latency median, s</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {[["overall", e.metrics.overall], ...Object.entries(e.metrics.by_fault_type).map(([k, v]) => [`fault: ${k}`, v] as const), ...Object.entries(e.metrics.by_configuration).map(([k, v]) => [`config: ${k}`, v] as const)].map(([name, s]) => {
                  const m = s as Record<string, any>;
                  return (
                    <TableRow key={name as string} className={cn(name === "overall" && "bg-muted/40 font-medium")}>
                      <TableCell>{name as string}</TableCell>
                      <TableCell className="text-right">{m.n}</TableCell>
                      <TableCell className="text-right">{fmt(m.ac1)}</TableCell>
                      <TableCell className="text-right">{fmt(m.ac3)}</TableCell>
                      <TableCell className="text-right">{fmt(m.mrr)}</TableCell>
                      <TableCell className="text-right">{fmt(m.detected_share)}</TableCell>
                      <TableCell className="text-right">{m.detection_latency_s ? m.detection_latency_s.median.toFixed(0) : "–"}</TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
            <p className="mt-2 text-xs text-muted-foreground">Localization of configuration b is scored from the agent’s final target (a ranking of length 1); it has no localizer.</p>
            <RemediationTable rows={e.remediation ?? []} />
          </CardContent>
        </Card>
      ))}
    </div>
  );
}
