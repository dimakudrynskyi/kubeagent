import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";
import { ServerCrash } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { api, errorText } from "../api";
import { Badge } from "../components/ui/badge";
import { Card, CardContent } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { Freshness } from "../components/ui/freshness";
import { PageHeader } from "../components/ui/page-header";
import { SectionTabs } from "../components/ui/section-tabs";
import { SeverityPill } from "../components/ui/severity-pill";
import { DataTableSkeleton, StatCardsSkeleton } from "../components/ui/skeleton";
import { navItem } from "../layouts/nav";
import { clusterHealth, deriveIssues } from "../lib/clusterIssues";
import { hms } from "../lib/format";
import { markFixture, markFresh } from "../lib/freshness";
import { IssuesTab } from "./cluster/IssuesTab";
import { OverviewTab } from "./cluster/OverviewTab";
import { ResourcesTab } from "./cluster/ResourcesTab";
import { TopologyTab } from "./cluster/TopologyTab";

const NAV = navItem("/cluster");

/** Read-only view of the k3s stand: health, capacity, issues, topology and resource tables (`?tab=`). */
export function ClusterPage() {
  const [params] = useSearchParams();
  const q = useQuery({ queryKey: ["cluster-snapshot"], queryFn: api.snapshot, refetchInterval: 5000 });
  // The dependency graph (Prometheus + Jaeger) is only needed on the Topology tab.
  const g = useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 15000, enabled: params.get("tab") === "topology" });
  useEffect(() => {
    if (q.dataUpdatedAt) {
      markFresh("/cluster", q.dataUpdatedAt);
      markFixture(q.data?.source === "fixture");
    }
  }, [q.dataUpdatedAt, q.data?.source]);
  const d = q.data;
  // Rules such as "OOMKilled within the last hour" are judged at the snapshot's own time (fixture timelines are rebased to it).
  const issues = useMemo(() => {
    if (!d) return [];
    const at = Date.parse(d.t);
    return deriveIssues(d, Number.isFinite(at) ? at : undefined);
  }, [d]);

  const header = (
    <PageHeader
      icon={NAV.icon}
      title="Cluster"
      description={NAV.description}
      actions={
        d && (
          <>
            <SeverityPill severity={clusterHealth(issues)} />
            <Freshness t={d.t} />
            {q.isError && <Badge variant="error">refresh failed: {errorText(q.error)}</Badge>}
            <span className="text-xs text-muted-foreground tabular-nums">updated {hms(d.t)} UTC · every 5 s</span>
          </>
        )
      }
    />
  );

  if (q.isLoading)
    return (
      <div className="flex flex-col gap-6">
        {header}
        <p className="sr-only">Reading the cluster…</p>
        <StatCardsSkeleton />
        <Card>
          <CardContent className="pt-5">
            <DataTableSkeleton columns={6} rows={6} />
          </CardContent>
        </Card>
      </div>
    );
  // A failed background refetch keeps the last snapshot on screen (with the badge above); only a first-load failure blanks the page.
  if (!d)
    return (
      <div className="flex flex-col gap-6">
        {header}
        <EmptyState icon={ServerCrash} title="Cluster unavailable" description={q.error ? errorText(q.error) : "The snapshot endpoint returned no data."} />
      </div>
    );

  return (
    <div className="flex flex-col gap-6">
      {header}
      <SectionTabs
        tabs={[
          { id: "overview", label: "Overview" },
          { id: "issues", label: "Issues", count: issues.length },
          { id: "topology", label: "Topology" },
          { id: "resources", label: "Resources" },
        ]}
        defaultTab="overview"
      >
        {(tab) =>
          tab === "overview" ? (
            <OverviewTab s={d} issues={issues} />
          ) : tab === "issues" ? (
            <IssuesTab s={d} issues={issues} />
          ) : tab === "topology" ? (
            <TopologyTab s={d} graph={g.data?.graph} loading={g.isLoading} error={g.isError ? errorText(g.error) : null} issues={issues} />
          ) : (
            <ResourcesTab s={d} />
          )
        }
      </SectionTabs>
    </div>
  );
}
