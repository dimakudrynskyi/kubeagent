import { SearchX } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import type { ClusterEvent, ClusterPod, ClusterSnapshot, ClusterWorkload } from "../../api";
import { Badge, type BadgeVariant } from "../../components/ui/badge";
import { Card, CardContent } from "../../components/ui/card";
import { EmptyState } from "../../components/ui/empty-state";
import { FilterBar } from "../../components/ui/filter-bar";
import { Input } from "../../components/ui/input";
import { SectionTabs } from "../../components/ui/section-tabs";
import { Select } from "../../components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { age, cores, gib } from "../../lib/units";
import { cn, linkClass } from "../../lib/utils";

type Kind = "workloads" | "pods" | "events";
const RESTART_WARN = 3;
const PHASE: Record<string, BadgeVariant> = { Running: "success", Pending: "info", Succeeded: "secondary", Failed: "destructive", Unknown: "warning" };

/** Same deep-link shape as the issue links of `lib/clusterIssues`. */
const resourceLink = (kind: Kind, q: string) => `/cluster?tab=resources&kind=${kind}&q=${encodeURIComponent(q)}`;

/** "usage / limit"; "—" when neither is known. */
function usageOfLimit(usage: number | null | undefined, limit: number | null | undefined, fmt: (n?: number | null) => string): string {
  return usage == null && limit == null ? "—" : `${fmt(usage)} / ${fmt(limit)}`;
}

function Empty({ what, filtered, failed }: { what: string; filtered: boolean; failed?: string }) {
  return (
    <EmptyState
      compact
      icon={SearchX}
      title={filtered ? `No ${what} match these filters` : `No ${what}`}
      description={failed ? `The ${what} collector failed: ${failed}` : filtered ? "Change or reset the filters." : undefined}
    />
  );
}

function WorkloadsTable({ rows }: { rows: ClusterWorkload[] }) {
  return (
    <Table aria-label="Workloads">
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          <TableHead>name</TableHead>
          <TableHead>namespace</TableHead>
          <TableHead className="text-right">ready / desired</TableHead>
          <TableHead className="text-right">updated</TableHead>
          <TableHead>image</TableHead>
          <TableHead className="text-right">revision</TableHead>
          <TableHead className="text-right">age</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((w) => (
          <TableRow key={`${w.namespace}/${w.name}`}>
            <TableCell className="font-mono">
              <Link to={resourceLink("pods", w.name)} className={linkClass}>
                {w.name}
              </Link>
            </TableCell>
            <TableCell className="text-muted-foreground">{w.namespace}</TableCell>
            <TableCell className={cn("text-right", w.ready < w.desired && "font-semibold text-warning-text")}>
              {w.ready} / {w.desired}
            </TableCell>
            <TableCell className={cn("text-right", w.updated < w.desired && "text-info-text")}>{w.updated}</TableCell>
            <TableCell className="max-w-72 truncate font-mono text-xs text-muted-foreground" title={w.image}>
              {w.image}
            </TableCell>
            <TableCell className="text-right">{w.revision}</TableCell>
            <TableCell className="text-right text-muted-foreground">{age(w.age_s)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function PodsTable({ rows }: { rows: ClusterPod[] }) {
  return (
    <Table aria-label="Pods">
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          <TableHead>name</TableHead>
          <TableHead>namespace</TableHead>
          <TableHead>phase</TableHead>
          <TableHead className="text-right">ready</TableHead>
          <TableHead className="text-right">restarts</TableHead>
          <TableHead>node</TableHead>
          <TableHead className="text-right">cpu usage / limit</TableHead>
          <TableHead className="text-right">mem usage / limit</TableHead>
          <TableHead className="text-right">age</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((p) => (
          <TableRow key={`${p.namespace}/${p.name}`}>
            <TableCell className="font-mono">
              <Link to={resourceLink("events", p.name)} className={linkClass} aria-label={`${p.name} events`}>
                {p.name}
              </Link>
            </TableCell>
            <TableCell className="text-muted-foreground">{p.namespace}</TableCell>
            <TableCell>
              <Badge variant={PHASE[p.phase] ?? "secondary"}>{p.phase}</Badge>
            </TableCell>
            <TableCell className="text-right">{p.ready}</TableCell>
            <TableCell className={cn("text-right", p.restarts >= RESTART_WARN && "font-semibold text-warning-text")}>{p.restarts}</TableCell>
            <TableCell className="font-mono text-xs text-muted-foreground">{p.node ?? "—"}</TableCell>
            <TableCell className="text-right whitespace-nowrap">{usageOfLimit(p.usage?.cpu_m, p.limits?.cpu_m, cores)}</TableCell>
            <TableCell className="text-right whitespace-nowrap">{usageOfLimit(p.usage?.mem_b, p.limits?.mem_b, gib)}</TableCell>
            <TableCell className="text-right text-muted-foreground">{age(p.age_s)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

const OBJECT_LINK: Record<string, Kind> = { Pod: "pods", Deployment: "workloads" };

/** Event ages are relative to the snapshot time (`nowMs`), so a cached or fixture snapshot reads consistently. */
function EventsTable({ rows, nowMs }: { rows: ClusterEvent[]; nowMs: number }) {
  return (
    <Table aria-label="Events">
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          <TableHead className="text-right">age</TableHead>
          <TableHead>type</TableHead>
          <TableHead>reason</TableHead>
          <TableHead>object</TableHead>
          <TableHead>message</TableHead>
          <TableHead className="text-right">count</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((e, i) => {
          const target = OBJECT_LINK[e.kind];
          const object = `${e.kind} ${e.namespace ? `${e.namespace}/` : ""}${e.name}`;
          const t = Date.parse(e.t);
          return (
            <TableRow key={`${e.t}/${e.kind}/${e.name}/${e.reason}/${i}`}>
              <TableCell className="text-right whitespace-nowrap text-muted-foreground">{Number.isFinite(t) && Number.isFinite(nowMs) ? age(Math.max(0, (nowMs - t) / 1000)) : "—"}</TableCell>
              <TableCell>
                <Badge variant={e.type === "Warning" ? "warning" : "secondary"}>{e.type}</Badge>
              </TableCell>
              <TableCell className="whitespace-nowrap">{e.reason}</TableCell>
              <TableCell className="font-mono text-xs">
                {target ? (
                  <Link to={resourceLink(target, e.name)} className={linkClass}>
                    {object}
                  </Link>
                ) : (
                  object
                )}
              </TableCell>
              <TableCell className="max-w-96 text-muted-foreground">{e.message}</TableCell>
              <TableCell className="text-right">{e.count}</TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

/** Workloads / Pods / Events tables of the snapshot; kind, namespace and name search live in the URL (`?kind=&ns=&q=`). */
export function ResourcesTab({ s }: { s: ClusterSnapshot }) {
  const [params, setParams] = useSearchParams();
  // `ns` is shared with the Issues tab; an unknown namespace means "all".
  const ns = s.namespaces.find((v) => v === params.get("ns")) ?? "";
  const q = params.get("q") ?? "";
  const needle = q.trim().toLowerCase();
  const match = (x: { namespace: string; name: string }) => (!ns || x.namespace === ns) && (!needle || x.name.toLowerCase().includes(needle));
  const filtered = Boolean(ns || needle);
  const workloads = s.workloads.filter(match);
  const pods = s.pods.filter(match);
  const events = s.events.filter((e) => match({ namespace: e.namespace ?? "", name: e.name }));
  const failed = (source: string) => s.errors.find((e) => e.source === source)?.error;
  const snapshotMs = Date.parse(s.t);

  const set = (key: "ns" | "q", value: string) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );
  const reset = () =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("ns");
        next.delete("q");
        return next;
      },
      { replace: true },
    );

  return (
    <div className="flex flex-col gap-4">
      <FilterBar onReset={reset} canReset={filtered}>
        <Select aria-label="namespace" wrapperClassName="w-full sm:w-44" value={ns} onChange={(e) => set("ns", e.target.value)}>
          <option value="">All namespaces</option>
          {s.namespaces.map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </Select>
        <Input aria-label="Search by name" placeholder="Search by name" className="w-full sm:w-64" value={q} onChange={(e) => set("q", e.target.value)} />
      </FilterBar>
      <SectionTabs
        param="kind"
        defaultTab="workloads"
        tabs={[
          { id: "workloads", label: "Workloads", count: workloads.length },
          { id: "pods", label: "Pods", count: pods.length },
          { id: "events", label: "Events", count: events.length },
        ]}
      >
        {(kind) => (
          <Card>
            <CardContent className="pt-4">
              {kind === "workloads" ? (
                workloads.length ? <WorkloadsTable rows={workloads} /> : <Empty what="workloads" filtered={filtered} failed={failed("workloads")} />
              ) : kind === "pods" ? (
                pods.length ? <PodsTable rows={pods} /> : <Empty what="pods" filtered={filtered} failed={failed("pods")} />
              ) : events.length ? (
                <EventsTable rows={events} nowMs={snapshotMs} />
              ) : (
                <Empty what="events" filtered={filtered} failed={failed("events")} />
              )}
            </CardContent>
          </Card>
        )}
      </SectionTabs>
    </div>
  );
}
