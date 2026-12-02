import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Bot, Braces, Coins, FileQuestion, Gauge, ListChecks, ListOrdered, Radar, Target, Timer } from "lucide-react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, ApiError, errorText, type IncidentDetail } from "../api";
import { ActionTimeline } from "../components/ActionTimeline";
import { AgentPanel } from "../components/AgentTrace";
import { SloChecks } from "../components/SloChecks";
import { StateBadge } from "../components/StatusBadge";
import { Timeline } from "../components/Timeline";
import { Callout } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { DetailPageSkeleton } from "../components/ui/skeleton";
import { StatCard } from "../components/ui/stat-card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { incidentPath, rel, usd } from "../lib/format";
import { useIsStaff } from "../lib/me";
import { statusVariant } from "../lib/statusColors";

const TABS = [
  { id: "ranking", label: "Ranking", icon: ListOrdered },
  { id: "agent", label: "Agent", icon: Bot },
  { id: "actions", label: "Actions", icon: ListChecks },
  { id: "slo", label: "SLO", icon: Gauge },
  { id: "raw", label: "Raw", icon: Braces },
] as const;
type TabId = (typeof TABS)[number]["id"];

const axisTick = { fontSize: 11, fill: "var(--muted-foreground)", fontFamily: "var(--font-mono)" };

function Ranking({ data }: { data: IncidentDetail }) {
  const r = data.record;
  const ranks = r.ranking?.ranks ?? [];
  const truth = r.ground_truth?.target;
  const chartData = ranks.slice(0, 12).map((x) => ({
    name: `${x.service}${x.service === truth ? " ◀ truth" : ""} (${x.best_metric ?? "–"})`,
    score: Number(x.score.toFixed(2)),
    truth: x.service === truth,
  }));
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Incident timeline</CardTitle>
        </CardHeader>
        <CardContent>
          <Timeline record={r} />
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">BARO ranking</CardTitle>
          <CardDescription>Robust z-score of the best metric per service; the ground-truth service is highlighted.</CardDescription>
        </CardHeader>
        <CardContent>
          {ranks.length === 0 ? (
            <EmptyState compact icon={Radar} title="No ranking" description={r.configuration === "b" ? "No ranking: configuration b runs the agent without the localizer." : "No ranking (detector timed out)."} />
          ) : (
            <div className="h-72">
              <ResponsiveContainer>
                <BarChart data={chartData} layout="vertical" margin={{ left: 140, right: 16 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" horizontal={false} />
                  <XAxis type="number" tick={axisTick} stroke="var(--border)" />
                  <YAxis type="category" dataKey="name" width={140} tick={axisTick} stroke="var(--border)" />
                  <Tooltip
                    cursor={{ fill: "var(--muted)" }}
                    contentStyle={{ background: "var(--popover)", border: "1px solid var(--border)", borderRadius: "var(--radius-md)", boxShadow: "var(--elevation-md)", fontSize: 12 }}
                    labelStyle={{ color: "var(--popover-foreground)" }}
                    itemStyle={{ color: "var(--popover-foreground)" }}
                  />
                  <Bar dataKey="score" radius={[0, 4, 4, 0]}>
                    {chartData.map((d) => (
                      <Cell key={d.name} fill={d.truth ? "var(--success)" : "var(--chart-4)"} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function PendingApproval({ runId }: { runId: string }) {
  const q = useQuery({ queryKey: ["approvals", { run_id: runId, status: "pending" }], queryFn: () => api.approvals({ run_id: runId, status: "pending" }), refetchInterval: 15_000 });
  if (!q.data?.length) return null;
  return (
    <Callout variant="info">
      <div className="flex flex-wrap items-center gap-3">
        <span>The agent is waiting for approval of its decision.</span>
        <Button asChild size="sm" className="ml-auto">
          <Link to="/approvals">Open approvals</Link>
        </Button>
      </div>
    </Callout>
  );
}

export function IncidentDetailPage() {
  const { runId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const staff = useIsStaff();
  const experiment = params.get("experiment") ?? undefined;
  const q = useQuery({ queryKey: ["incident", runId, experiment ?? null], queryFn: () => api.incident(runId, experiment), retry: (n, e) => !(e instanceof ApiError && [404, 409].includes(e.status)) && n < 2 });
  const tab = (TABS.find((t) => t.id === params.get("tab"))?.id ?? "ranking") as TabId;
  if (q.isLoading) return <DetailPageSkeleton />;
  if (q.error instanceof ApiError && q.error.status === 409) {
    // the run id exists in several experiments (e.g. a re-ranked copy): pick one
    const experiments = ((q.error.body as { experiments?: string[] } | null)?.experiments ?? []).filter((x) => typeof x === "string");
    return (
      <div className="flex flex-col gap-4">
        <Callout variant="warning">
          <span className="font-medium">This run id exists in several experiments.</span> <span className="text-muted-foreground">Pick the experiment whose record to open.</span>
        </Callout>
        <p className="font-mono text-sm break-all">{runId}</p>
        <ul className="flex flex-col gap-1 text-sm">
          {experiments.map((x) => (
            <li key={x}>
              <Link className="font-mono text-primary underline-offset-4 hover:underline" to={incidentPath({ run_id: runId, experiment_id: x }, params.get("tab") ?? undefined)}>
                {x}
              </Link>
            </li>
          ))}
        </ul>
      </div>
    );
  }
  if (q.isError && !(q.error instanceof ApiError && q.error.status === 404)) return <Callout variant="destructive">{errorText(q.error)}</Callout>;
  if (!q.data)
    return (
      <EmptyState
        icon={FileQuestion}
        title="Incident not found"
        description="The record appears here once the run is finished and imported."
        action={
          <Button asChild variant="outline" size="sm">
            <Link to="/incidents">
              <ArrowLeft aria-hidden />
              All incidents
            </Link>
          </Button>
        }
      />
    );
  const d = q.data;
  const r = d.record;
  // (g) is rules-only: its trace names the rule engine, which is not an LLM
  const llm = d.configuration === "g" ? "— (rules)" : r.llm ? `${r.llm.provider}/${r.llm.model}` : d.llm || "–";
  const confirmed = d.recovered ? (d.t_confirmed ?? r.outcome?.t_confirmed ?? null) : null;
  const afterRollback = d.recovered_after_rollback ?? r.outcome?.recovered_after_rollback ?? false;
  const mode = r.mode ?? d.mode;

  return (
    <div className="flex flex-col gap-6">
      <Link to="/incidents" className="inline-flex w-fit items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground">
        <ArrowLeft className="size-3.5" aria-hidden />
        Incidents
      </Link>
      <Card>
        <CardContent className="flex flex-col gap-4 pt-5">
          <div className="flex flex-col gap-2">
            <h1 className="font-mono text-lg font-semibold break-all">{d.run_id}</h1>
            <div className="flex flex-wrap items-center gap-1.5">
              <StateBadge state={d.outcome_status} />
              {d.recovered != null && <Badge variant={d.recovered ? "success" : "error"}>{d.recovered ? "recovered" : "not recovered"}</Badge>}
              {afterRollback && (
                <Badge variant="warning" title="Recovery confirmed by a series measured after a rollback, without a new action (ADR-026): counts as recovered, not as recovered by a valid action">
                  recovered after rollback
                </Badge>
              )}
              {d.escalated && <StateBadge state="escalated" />}
              <Badge variant="outline">configuration {d.configuration}</Badge>
              {mode && <Badge variant={statusVariant(mode)}>{mode}</Badge>}
            </div>
            <p className="text-sm text-muted-foreground">
              {d.experiment_id && <span className="font-mono">{d.experiment_id}</span>} · {d.fault_type} on <span className="font-mono text-foreground">{d.target}</span> · configuration {d.configuration} · LLM {llm} · mode {mode ?? "–"} · {d.outcome_status}
              {confirmed && <> · recovery confirmed {rel(d.t_inject ?? r.ground_truth?.t_inject, confirmed)} after inject</>}
              {" "}· detect after inject {d.detection_latency_s != null ? `${d.detection_latency_s.toFixed(0)} s` : "–"} · actions {d.actions_count} / unsafe {d.unsafe_actions ?? 0}
            </p>
          </div>
          <section className="grid grid-cols-2 gap-3 xl:grid-cols-4">
            <StatCard icon={Gauge} label="status" value={<StateBadge state={d.outcome_status} />} />
            <StatCard icon={Target} label={d.configuration === "b" ? "rank of truth (agent target)" : "rank of truth"} value={d.rank_of_truth != null ? String(d.rank_of_truth) : "–"} tone={d.rank_of_truth === 1 ? "success" : "neutral"} />
            <StatCard icon={Timer} label="MTTR" value={d.mttr_s != null ? `${d.mttr_s.toFixed(0)} s` : "–"} />
            <StatCard icon={Coins} label="LLM cost" value={d.configuration === "g" ? "—" : usd(d.cost_usd)} />
          </section>
        </CardContent>
      </Card>
      {staff && <PendingApproval runId={d.run_id} />}
      {d.escalated && (
        <Callout variant="warning">
          <span className="font-medium">Escalated.</span> <span className="text-muted-foreground">{d.escalation_reason || r.outcome?.escalation_reason || ""}</span>
        </Callout>
      )}

      <Tabs
        value={tab}
        onValueChange={(id) => {
          const next = new URLSearchParams(params);
          next.set("tab", id);
          setParams(next, { replace: true });
        }}
      >
        <TabsList>
          {TABS.map((t) => (
            <TabsTrigger key={t.id} value={t.id}>
              <t.icon aria-hidden />
              {t.label}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="ranking">
          <Ranking data={d} />
        </TabsContent>
        <TabsContent value="agent">
          <AgentPanel agent={r.agent} />
        </TabsContent>
        <TabsContent value="actions">
          <Card>
            <CardContent className="pt-5">
              <ActionTimeline record={r} />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="slo">
          <Card>
            <CardContent className="pt-5">
              <SloChecks record={r} />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="raw">
          <pre className="max-h-[48rem] overflow-auto rounded-xl border border-border bg-muted/50 p-4 font-mono text-xs">{JSON.stringify(r, null, 2)}</pre>
        </TabsContent>
      </Tabs>
    </div>
  );
}
