import { useId } from "react";
import { Boxes, FolderTree, Gauge, Layers, type LucideIcon, Server, ShieldAlert, ShieldCheck, TriangleAlert } from "lucide-react";
import { Link } from "react-router-dom";
import type { ClusterPod, ClusterSnapshot, Res } from "../../api";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { CapacityBar } from "../../components/ui/capacity-bar";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../components/ui/card";
import { EmptyState } from "../../components/ui/empty-state";
import { Freshness } from "../../components/ui/freshness";
import { IssueList } from "../../components/ui/issue-list";
import { RingStat } from "../../components/ui/ring-stat";
import { Tooltip } from "../../components/ui/tooltip";
import { clusterHealth, type Issue, issueCounts } from "../../lib/clusterIssues";
import { hms } from "../../lib/format";
import { cores, gib, pctOf } from "../../lib/units";
import { cn } from "../../lib/utils";

const TOP_PODS = 8;
const HEALTH: Record<ReturnType<typeof clusterHealth>, { word: string; icon: LucideIcon; text: string }> = {
  critical: { word: "Critical", icon: ShieldAlert, text: "text-destructive-text" },
  degraded: { word: "Degraded", icon: TriangleAlert, text: "text-warning-text" },
  healthy: { word: "Healthy", icon: ShieldCheck, text: "text-success-text" },
};

/** Sum of one resource over `items`; null when any item does not know it (a partial sum would under-report). */
function sumAll<T>(items: T[], pick: (x: T) => Res | null, key: keyof Res): number | null {
  let total = 0;
  for (const x of items) {
    const r = pick(x);
    if (!r) return null;
    total += r[key];
  }
  return items.length ? total : null;
}

/** Sum over the pods that declare the resource (pods without requests/limits reserve nothing). */
const sumKnown = (pods: ClusterPod[], pick: (p: ClusterPod) => Res | null, key: keyof Res): number => pods.reduce((acc, p) => acc + (pick(p)?.[key] ?? 0), 0);

function Region({ title, description, actions, className, children }: { title: string; description?: string; actions?: React.ReactNode; className?: string; children: React.ReactNode }) {
  const id = useId();
  return (
    <Card role="region" aria-labelledby={id} className={className}>
      <CardHeader>
        <CardTitle id={id}>{title}</CardTitle>
        {actions && <div className="ml-auto">{actions}</div>}
        {description && <CardDescription>{description}</CardDescription>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

function HealthCard({ s, issues }: { s: ClusterSnapshot; issues: Issue[] }) {
  const h = HEALTH[clusterHealth(issues)];
  const counts = issueCounts(issues);
  return (
    <Region title="Cluster health">
      <div className="flex flex-col gap-3">
        <div className={cn("flex items-center gap-2 text-2xl font-semibold", h.text)}>
          <h.icon className="size-6 shrink-0" aria-hidden />
          <span>{h.word}</span>
        </div>
        <p className="text-sm tabular-nums text-muted-foreground">
          {counts.critical} critical · {counts.warning} warning · {counts.info} info
        </p>
        {s.errors.length > 0 && (
          <Tooltip content={`Failed sources: ${s.errors.map((e) => `${e.source} (${e.error})`).join("; ")}`}>
            <Badge variant="warning" tabIndex={0} className="w-fit cursor-help focus-visible:ring-[3px] focus-visible:ring-ring/30 focus-visible:outline-none">
              Partial visibility
            </Badge>
          </Tooltip>
        )}
        <p className="text-xs tabular-nums text-muted-foreground">Snapshot {hms(s.t)} UTC</p>
        <Button asChild variant="outline" size="sm" className="w-fit">
          <Link to="/cluster?tab=issues">Review issues</Link>
        </Button>
      </div>
    </Region>
  );
}

/** Stat tile for a count whose collector failed: "—" instead of a 0 that would read as measured. */
function UnknownStat({ label, icon: Icon }: { label: string; icon: LucideIcon }) {
  return (
    <div role="img" aria-label={`${label} unknown — collector failed`} className="flex min-w-0 items-center gap-3 rounded-xl border border-border bg-card p-4">
      <div className="flex min-w-0 flex-col gap-0.5">
        <div className="flex items-center gap-1.5 text-xs font-medium tracking-wide text-muted-foreground uppercase">
          <Icon className="size-3.5 shrink-0" aria-hidden />
          <span className="truncate">{label}</span>
        </div>
        <span className="text-[28px] leading-8 font-semibold text-muted-foreground tabular-nums">—</span>
        <div className="truncate text-xs text-warning-text">collector failed</div>
      </div>
    </div>
  );
}

function Rings({ s, failed }: { s: ClusterSnapshot; failed: Set<string> }) {
  const nodesReady = s.nodes.filter((n) => n.ready).length;
  const podsRunning = s.pods.filter((p) => p.phase === "Running").length;
  // A Deployment scaled to 0 is healthy (ready 0 of desired 0), so it counts as ready here too.
  const workloadsReady = s.workloads.filter((w) => w.ready >= w.desired).length;
  const scaledToZero = s.workloads.filter((w) => w.desired === 0).length;
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      {failed.has("nodes") ? <UnknownStat label="Nodes ready" icon={Server} /> : <RingStat label="Nodes ready" icon={Server} value={nodesReady} total={s.nodes.length} />}
      {failed.has("pods") ? <UnknownStat label="Pods running" icon={Boxes} /> : <RingStat label="Pods running" icon={Boxes} value={podsRunning} total={s.pods.length} />}
      {failed.has("workloads") ? (
        <UnknownStat label="Workloads ready" icon={Layers} />
      ) : (
        <RingStat label="Workloads ready" icon={Layers} value={workloadsReady} total={s.workloads.length} hint={scaledToZero ? `${scaledToZero} scaled to 0` : undefined} />
      )}
      {failed.has("namespaces") ? <UnknownStat label="Namespaces" icon={FolderTree} /> : <RingStat label="Namespaces" icon={FolderTree} value={s.namespaces.length} />}
    </div>
  );
}

function Capacity({ s, failed }: { s: ClusterSnapshot; failed: Set<string> }) {
  // Requests and limits only reserve capacity while the pod is not finished.
  const live = s.pods.filter((p) => p.phase !== "Succeeded" && p.phase !== "Failed");
  const metrics = s.metrics_status.available;
  const bar = (key: keyof Res) => ({
    used: metrics ? sumAll(s.nodes, (n) => n.usage, key) : null,
    // Without the pods collector the reservations are unknown, not zero.
    requested: failed.has("pods") ? null : sumKnown(live, (p) => p.requests, key),
    limited: failed.has("pods") ? null : sumKnown(live, (p) => p.limits, key),
    allocatable: sumAll(s.nodes, (n) => n.allocatable, key),
  });
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
      <CapacityBar title="CPU" format={cores} {...bar("cpu_m")} />
      <CapacityBar title="Memory" format={gib} {...bar("mem_b")} />
    </div>
  );
}

function MetricsStrip({ s }: { s: ClusterSnapshot }) {
  const m = s.metrics_status;
  const id = useId();
  return (
    <section aria-labelledby={id} className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-xl border border-border bg-card px-4 py-2.5 text-xs text-muted-foreground">
      <span id={id} className="inline-flex items-center gap-1.5 font-medium text-foreground">
        <Gauge className="size-3.5" aria-hidden />
        Metrics
      </span>
      <Freshness t={m.sampled_at} staleAfterS={90} unavailable={!m.available} />
      <span>source {m.source}</span>
      <span className="tabular-nums">sampled {m.sampled_at ? `${hms(m.sampled_at)} UTC` : "—"}</span>
      <span className="tabular-nums">
        {m.pods_with_usage} pod metrics; {m.nodes_with_usage} node metrics
      </span>
    </section>
  );
}

function TopPods({ s, failed }: { s: ClusterSnapshot; failed: Set<string> }) {
  const top = s.pods
    .filter((p): p is ClusterPod & { usage: Res } => p.usage !== null)
    .sort((a, b) => b.usage.cpu_m - a.usage.cpu_m || (a.name < b.name ? -1 : 1))
    .slice(0, TOP_PODS);
  return (
    <Region title="Top pod usage" description="By CPU; bar is the share of the CPU limit (of the request when there is no limit).">
      {top.length === 0 ? (
        <EmptyState compact icon={Gauge} title="No usage metrics" description={failed.has("pods") ? "The pods collector failed." : s.metrics_status.available ? "metrics.k8s.io returned no pod usage." : "metrics.k8s.io is unavailable."} />
      ) : (
        <ul className="flex flex-col gap-2.5">
          {top.map((p) => {
            const byLimit = p.limits?.cpu_m ? "limit" : p.requests?.cpu_m ? "request" : null;
            const raw = pctOf(p.usage.cpu_m, p.limits?.cpu_m || p.requests?.cpu_m);
            const pct = raw === null ? null : Math.round(raw);
            return (
              <li key={`${p.namespace}/${p.name}`} className="flex flex-col gap-1">
                <div className="flex items-baseline justify-between gap-2 text-xs">
                  <span className="min-w-0 truncate font-mono text-foreground" title={`${p.namespace}/${p.name}`}>
                    {p.name}
                  </span>
                  <span className="shrink-0 tabular-nums text-muted-foreground">
                    {cores(p.usage.cpu_m)} · {gib(p.usage.mem_b)}
                    {pct !== null && ` · ${pct} % of ${byLimit}`}
                  </span>
                </div>
                {pct !== null && (
                  <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
                    <div className={cn("h-full rounded-full", pct >= 90 ? "bg-warning" : "bg-primary")} style={{ width: `${Math.min(100, pct)}%` }} />
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Region>
  );
}

/** Cluster at a glance: health, rings, capacity, metrics availability, top issues and the busiest pods. */
export function OverviewTab({ s, issues }: { s: ClusterSnapshot; issues: Issue[] }) {
  // A failed collector leaves its list empty: those numbers are unknown, not zero.
  const failed = new Set(s.errors.map((e) => e.source));
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <HealthCard s={s} issues={issues} />
        <div className="lg:col-span-2">
          <Rings s={s} failed={failed} />
        </div>
      </div>
      <Capacity s={s} failed={failed} />
      <MetricsStrip s={s} />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Region title="Grouped issues" description="Critical first; each row opens the object in Resources." className="lg:col-span-2">
          <IssueList issues={issues} limit={6} showBar />
        </Region>
        <TopPods s={s} failed={failed} />
      </div>
    </div>
  );
}
