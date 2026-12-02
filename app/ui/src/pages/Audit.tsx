import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, ScrollText, Search } from "lucide-react";
import { Fragment, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorText } from "../api";
import { BeforeAfter } from "../components/ActionTimeline";
import { StateBadge, UnsafeBadges, YesNo } from "../components/StatusBadge";
import { Callout } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { FilterBar } from "../components/ui/filter-bar";
import { Input } from "../components/ui/input";
import { PageHeader } from "../components/ui/page-header";
import { Pagination } from "../components/ui/pagination";
import { Select } from "../components/ui/select";
import { DataTableSkeleton } from "../components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { useLiveEvents } from "../events";
import { navItem } from "../layouts/nav";
import { compact, dateTime, incidentPath } from "../lib/format";
import { statusVariant } from "../lib/statusColors";
import { cn, linkClass } from "../lib/utils";

const NAV = navItem("/audit");

const ACTIONS = ["restart_pod", "rollback_deployment", "scale_up", "traffic_limit"];
const STATES = ["requested", "before_recorded", "executing", "done", "failed", "rolled_back", "refused"];
const ORDERINGS = [
  { id: "-t_requested", label: "newest requested" },
  { id: "t_requested", label: "oldest requested" },
  { id: "-t_updated", label: "latest updated" },
];
const PAGE_SIZE = 50; // REST_FRAMEWORK PAGE_SIZE (web/control/settings.py)

/** `datetime-local` value (local time) → ISO string for the `since` filter. */
function toIso(local: string): string | undefined {
  const t = local ? new Date(local) : null;
  return t && !Number.isNaN(t.getTime()) ? t.toISOString() : undefined;
}

export function AuditPage() {
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<string | null>(null);
  const qc = useQueryClient();
  useLiveEvents((e) => {
    if (e.kind === "action.updated") qc.invalidateQueries({ queryKey: ["audit"] });
  });
  const get = (k: string) => params.get(k) ?? "";
  const page = Number(get("page") || "1");
  const filters = {
    incident: get("incident") || undefined,
    action: get("action") || undefined,
    state: get("state") || undefined,
    since: toIso(get("since")),
    ordering: get("ordering") || "-t_requested",
    page: String(page),
  };
  const q = useQuery({ queryKey: ["audit", filters], queryFn: () => api.audit(filters), placeholderData: keepPreviousData, refetchInterval: 30_000 });
  const set = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v);
    else next.delete(k);
    if (k !== "page") next.delete("page");
    setParams(next);
  };
  const pages = q.data ? Math.max(1, Math.ceil(q.data.count / PAGE_SIZE)) : 1;

  const filtered = ["incident", "action", "state", "since", "ordering"].some((k) => params.get(k));
  const reset = () => setParams(new URLSearchParams());

  return (
    <div className="flex flex-col gap-5">
      <PageHeader icon={NAV.icon} title="Audit" description={NAV.description} />
      <FilterBar onReset={reset} canReset={filtered} onRefresh={() => q.refetch()} refreshing={q.isFetching}>
        <div className="relative w-full sm:w-80">
          <Search aria-hidden className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input className="pl-9" placeholder="incident (run id)" aria-label="incident" value={get("incident")} onChange={(e) => set("incident", e.target.value.trim())} />
        </div>
        <Select wrapperClassName="w-full sm:w-44" value={get("action")} onChange={(e) => set("action", e.target.value)} aria-label="action">
          <option value="">any action</option>
          {ACTIONS.map((a) => (
            <option key={a}>{a}</option>
          ))}
        </Select>
        <Select wrapperClassName="w-full sm:w-40" value={get("state")} onChange={(e) => set("state", e.target.value)} aria-label="state">
          <option value="">any state</option>
          {STATES.map((s) => (
            <option key={s}>{s}</option>
          ))}
        </Select>
        <label className="flex w-full flex-col gap-1 sm:w-auto">
          <span className="text-xs font-medium text-muted-foreground">updated since</span>
          <Input type="datetime-local" value={get("since")} onChange={(e) => set("since", e.target.value)} />
        </label>
        <Select wrapperClassName="w-full sm:w-44" value={filters.ordering} onChange={(e) => set("ordering", e.target.value)} aria-label="ordering">
          {ORDERINGS.map((o) => (
            <option key={o.id} value={o.id}>
              {o.label}
            </option>
          ))}
        </Select>
      </FilterBar>
      {q.isError && <Callout variant="destructive">{errorText(q.error)}</Callout>}
      <Card>
        <CardContent className="pt-4">
          {q.isLoading ? (
            <DataTableSkeleton columns={11} />
          ) : q.data && q.data.results.length === 0 ? (
            <EmptyState
              icon={ScrollText}
              title={filtered ? "No actions match these filters" : "No actions recorded yet"}
              description="The actuator audit mirror lists every action requested by the agent or the rules."
              action={
                filtered && (
                  <Button variant="outline" size="sm" onClick={reset}>
                    Reset filters
                  </Button>
                )
              }
            />
          ) : (
            q.data && (
              <div className="flex flex-col gap-3">
                <p className="text-xs text-muted-foreground">Actuator audit mirror (record = imported run record, actuator = live sync) · click a row for before/after</p>
                <Table className={cn(q.isPlaceholderData && "opacity-60")}>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>requested (UTC)</TableHead>
                      <TableHead>incident</TableHead>
                      <TableHead>#</TableHead>
                      <TableHead>action</TableHead>
                      <TableHead>target</TableHead>
                      <TableHead>params</TableHead>
                      <TableHead>state</TableHead>
                      <TableHead>flags</TableHead>
                      <TableHead>done (UTC)</TableHead>
                      <TableHead>rollback</TableHead>
                      <TableHead>source</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {q.data.results.map((a) => (
                      <Fragment key={a.action_id}>
                        <TableRow className={cn("cursor-pointer", open === a.action_id && "bg-muted/50")} onClick={() => setOpen(open === a.action_id ? null : a.action_id)} aria-expanded={open === a.action_id}>
                          <TableCell className="whitespace-nowrap">
                            <span className="inline-flex items-center gap-1">
                              <ChevronRight aria-hidden className={cn("size-3.5 text-muted-foreground transition-transform", open === a.action_id && "rotate-90")} />
                              {dateTime(a.t_requested)}
                            </span>
                          </TableCell>
                          <TableCell className="font-mono text-xs">
                            {a.incident ? (
                              <Link className={linkClass} to={incidentPath({ run_id: a.incident, experiment_id: a.experiment_id }, "actions")} onClick={(e) => e.stopPropagation()}>
                                {a.incident}
                              </Link>
                            ) : (
                              <span title="record not imported yet" className="text-muted-foreground">
                                {a.incident_id}
                              </span>
                            )}
                          </TableCell>
                          <TableCell>{a.seq}</TableCell>
                          <TableCell className="font-mono">{a.action}</TableCell>
                          <TableCell className="font-mono">{a.target}</TableCell>
                          <TableCell className="font-mono text-xs text-muted-foreground">{Object.keys(a.params ?? {}).length ? compact(a.params) : "–"}</TableCell>
                          <TableCell>
                            <StateBadge state={a.state} />
                          </TableCell>
                          <TableCell>
                            <div className="flex flex-wrap gap-1">
                              {a.dry_run && <Badge variant={statusVariant("dry-run")}>dry-run</Badge>}
                              {a.undone_at_cleanup && (
                                <Badge variant="outline" title="Undone by the stand cleanup after the run; the run record itself still says done">
                                  undone at cleanup
                                </Badge>
                              )}
                              <UnsafeBadges unsafe={a.unsafe ?? []} />
                            </div>
                          </TableCell>
                          <TableCell className="whitespace-nowrap">{dateTime(a.t_done)}</TableCell>
                          <TableCell className="text-xs whitespace-nowrap">
                            {a.rollback ? (
                              <>
                                restored <YesNo value={a.rollback.slo_restored ?? a.rollback.restored} />
                              </>
                            ) : (
                              "–"
                            )}
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">{a.source}</TableCell>
                        </TableRow>
                        {open === a.action_id && (
                          <tr className="border-b border-border">
                            <td colSpan={11} className="bg-muted/40 px-4 py-3">
                              <div className="flex animate-accordion-down flex-col gap-2">
                                <p className="font-mono text-xs text-muted-foreground">
                                  {a.action_id}
                                  {a.policy_check_seq != null && ` · policy check #${a.policy_check_seq}`} · updated {dateTime(a.t_updated)}
                                </p>
                                {a.error && <p className="font-mono text-xs text-destructive-text">{a.error}</p>}
                                <BeforeAfter before={a.before} after={a.after} />
                                {a.undo && <p className="font-mono text-xs text-muted-foreground">undo: {compact(a.undo)}</p>}
                                {a.rollback && <p className="font-mono text-xs text-muted-foreground">rollback: {compact(a.rollback)}</p>}
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    ))}
                  </TableBody>
                </Table>
                <Pagination page={page} pages={pages} count={q.data.count} noun="actions" hasPrev={!!q.data.previous} hasNext={!!q.data.next} onPage={(p) => set("page", String(p))} />
              </div>
            )
          )}
        </CardContent>
      </Card>
    </div>
  );
}
