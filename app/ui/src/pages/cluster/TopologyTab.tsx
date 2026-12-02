import { useId } from "react";
import { Network } from "lucide-react";
import type { ClusterSnapshot, Overview } from "../../api";
import { DependencyGraph } from "../../components/DependencyGraph";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../components/ui/card";
import { EmptyState } from "../../components/ui/empty-state";
import { SeverityPill } from "../../components/ui/severity-pill";
import { Skeleton } from "../../components/ui/skeleton";
import { type Issue, serviceOfPod, type Severity } from "../../lib/clusterIssues";

const ORDER: Record<Severity, number> = { critical: 0, warning: 1, info: 2 };

/** Worst severity per service (workload name): pod issues map through the pod's owner, chaos issues to their target. */
function serviceSeverities(s: ClusterSnapshot, issues: Issue[]): Array<{ service: string; severity: Severity }> {
  const worst = new Map<string, Severity>();
  const note = (service: string | undefined, severity: Severity) => {
    if (!service) return;
    const prev = worst.get(service);
    if (!prev || ORDER[severity] < ORDER[prev]) worst.set(service, severity);
  };
  for (const i of issues) {
    if (i.kind === "Deployment") note(i.name, i.severity);
    else if (i.kind === "Pod") {
      const pod = s.pods.find((p) => p.namespace === i.namespace && p.name === i.name);
      note(pod && serviceOfPod(pod), i.severity);
    } else if (i.kind === "Chaos") note(s.chaos.find((c) => c.namespace === i.namespace && c.name === i.name)?.target, i.severity);
  }
  return [...worst].map(([service, severity]) => ({ service, severity })).sort((a, b) => ORDER[a.severity] - ORDER[b.severity] || (a.service < b.service ? -1 : 1));
}

/** Jaeger dependency graph with the services that have a critical or warning issue outlined; every service with an issue (info too) in a text list. */
export function TopologyTab({ s, graph, loading, error, issues }: { s: ClusterSnapshot; graph?: Overview["graph"]; loading: boolean; error: string | null; issues: Issue[] }) {
  const listId = useId();
  const services = serviceSeverities(s, issues);
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-4">
      <Card className="lg:col-span-3">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Network className="size-4 text-muted-foreground" aria-hidden />
            Dependency graph
          </CardTitle>
          <CardDescription>Jaeger, last 10 min; edge labels are call counts; services with a critical or warning issue are outlined.</CardDescription>
        </CardHeader>
        <CardContent>
          {loading ? (
            <Skeleton className="h-96 w-full" />
          ) : error || !graph ? (
            <EmptyState compact icon={Network} title="Topology unavailable" description={error ?? "The overview endpoint returned no graph."} />
          ) : graph.nodes.length === 0 ? (
            <EmptyState compact icon={Network} title="No traces" description={graph.error ?? "Jaeger returned no spans for the last 10 minutes."} />
          ) : (
            <DependencyGraph nodes={graph.nodes} edges={graph.edges} degraded={new Set(services.filter((x) => x.severity !== "info").map((x) => x.service))} />
          )}
        </CardContent>
      </Card>
      <Card role="region" aria-labelledby={listId}>
        <CardHeader>
          <CardTitle id={listId}>Services with issues</CardTitle>
        </CardHeader>
        <CardContent>
          {services.length === 0 ? (
            <p className="text-sm text-muted-foreground">No service has an issue</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {services.map((x) => (
                <li key={x.service} className="flex items-center gap-2">
                  <SeverityPill severity={x.severity} />
                  <span className="truncate font-mono text-sm">{x.service}</span>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
