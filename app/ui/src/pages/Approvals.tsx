import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, CheckCheck, History, Timer, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, type Approval, errorText } from "../api";
import { DecisionCard, PolicyCheckView } from "../components/Decision";
import { StateBadge } from "../components/StatusBadge";
import { Callout } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { Input } from "../components/ui/input";
import { PageHeader, SectionTitle } from "../components/ui/page-header";
import { DataTableSkeleton, Skeleton } from "../components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { toast } from "../components/ui/toast";
import { useLiveEvents } from "../events";
import { navItem } from "../layouts/nav";
import { compact, countdown, dateTime } from "../lib/format";
import { statusVariant } from "../lib/statusColors";
import { useNow } from "../lib/useNow";
import { cn, linkClass } from "../lib/utils";

const NAV = navItem("/approvals");

const paramsText = (p: Record<string, unknown> | undefined) => {
  const set = Object.fromEntries(Object.entries(p ?? {}).filter(([, v]) => v != null));
  return Object.keys(set).length ? compact(set) : "";
};

/** Approvals stay fresh through `approval.requested` / `approval.decided` events plus a slow refetch. */
export function useApprovalsLive() {
  const qc = useQueryClient();
  useLiveEvents((e) => {
    if (e.kind === "approval.requested" || e.kind === "approval.decided") qc.invalidateQueries({ queryKey: ["approvals"] });
  });
}

function PendingCard({ approval, now }: { approval: Approval; now: number }) {
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const left = countdown(approval.expires_at, now);
  const expired = left === "expired";
  const deciding = approval.status === "deciding";
  const m = useMutation({
    mutationFn: (verdict: "approve" | "reject") => (verdict === "approve" ? api.approve(approval.id, reason.trim()) : api.reject(approval.id, reason.trim())),
    onSettled: () => qc.invalidateQueries({ queryKey: ["approvals"] }),
    onSuccess: (a, verdict) =>
      toast({ title: `Approval #${approval.id} ${verdict === "approve" ? "approved" : "rejected"}`, description: `${a.decision.action ?? "decision"} on ${a.decision.target ?? "–"} · the brain is told.`, variant: verdict === "approve" ? "success" : "default" }),
    onError: (e, verdict) => toast({ title: `${verdict === "approve" ? "Approve" : "Reject"} failed for #${approval.id}`, description: e instanceof ApiError ? e.detail : errorText(e), variant: "destructive" }),
  });
  const err = m.error
    ? m.error instanceof ApiError && m.error.status === 409
      ? `Not pending any more (decided by another operator, expired, or already decided): ${m.error.detail}`
      : m.error instanceof ApiError && m.error.status === 502
        ? `The brain did not accept the decision (approval stays pending, retry or let it expire): ${m.error.detail}`
        : errorText(m.error)
    : null;

  return (
    <article className={cn("flex flex-col gap-4 rounded-xl border bg-card p-5 shadow-sm", expired ? "border-border opacity-80" : "border-primary/30")} aria-label={`approval ${approval.id}`}>
      <header className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-sm">
        <span className="text-md font-semibold">#{approval.id}</span>
        <span className="text-xs text-muted-foreground">decision round {approval.decision_seq}</span>
        {deciding && <StateBadge state="deciding" />}
        <Link to={`/incidents/${approval.run_id}`} className={cn(linkClass, "font-mono text-xs break-all")}>
          {approval.run_id}
        </Link>
        <span className="text-xs text-muted-foreground">requested {dateTime(approval.requested_at)} UTC</span>
        <span
          className={cn(
            "ml-auto inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-sm font-medium tabular-nums",
            expired ? "border-destructive/30 bg-destructive-bg text-destructive-text" : "border-border text-foreground",
          )}
          title={`expires ${dateTime(approval.expires_at)} UTC`}
        >
          <Timer aria-hidden className="size-3.5" />
          {expired ? "expired" : `expires in ${left}`}
        </span>
      </header>
      <DecisionCard decision={approval.decision} />
      {approval.policy_check ? <PolicyCheckView check={approval.policy_check} /> : <p className="text-xs text-muted-foreground">No policy check attached.</p>}
      <div className="flex flex-wrap items-end gap-2 border-t border-border pt-4">
        <label className="flex min-w-64 flex-1 flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">Reason (optional)</span>
          <Input value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
        </label>
        <Button disabled={expired || deciding || m.isPending} onClick={() => m.mutate("approve")}>
          <Check aria-hidden />
          Approve
        </Button>
        <Button variant="destructive" disabled={expired || deciding || m.isPending} onClick={() => m.mutate("reject")}>
          <X aria-hidden />
          Reject
        </Button>
      </div>
      {deciding && <p className="text-xs text-warning-text">Being decided by an operator; the brain is being told.</p>}
      {err && <p className="text-sm text-destructive-text">{err}</p>}
    </article>
  );
}

export function ApprovalsPage() {
  useApprovalsLive();
  const now = useNow();
  const pending = useQuery({ queryKey: ["approvals", { open: true }], queryFn: api.openApprovals, refetchInterval: 15_000 });
  const all = useQuery({ queryKey: ["approvals", {}], queryFn: () => api.approvals(), refetchInterval: 60_000 });
  const history = (all.data ?? []).filter((a) => a.status !== "pending" && a.status !== "deciding");

  return (
    <div className="flex flex-col gap-6">
      <PageHeader icon={NAV.icon} title="Approvals" description={NAV.description} />
      <section className="flex flex-col gap-3">
        <SectionTitle actions={pending.data && pending.data.length > 0 && <Badge variant="info">{pending.data.length} open</Badge>}>Pending (mode human-approve)</SectionTitle>
        {pending.isLoading && <Skeleton className="h-56 w-full rounded-xl" />}
        {pending.isError && <Callout variant="destructive">{errorText(pending.error)}</Callout>}
        {pending.data?.length === 0 && <EmptyState compact icon={CheckCheck} title="Nothing is waiting for approval." description="Decisions of runs in mode human-approve appear here with a countdown." />}
        {pending.data?.map((a) => (
          <PendingCard key={a.id} approval={a} now={now} />
        ))}
      </section>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <History className="size-4 text-muted-foreground" aria-hidden />
            History
          </CardTitle>
          <CardDescription>Latest 200 decided approvals.</CardDescription>
        </CardHeader>
        <CardContent>
          {all.isLoading ? (
            <DataTableSkeleton columns={9} rows={4} />
          ) : history.length === 0 ? (
            <EmptyState compact icon={History} title="No decided approvals." />
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>#</TableHead>
                  <TableHead>run</TableHead>
                  <TableHead>round</TableHead>
                  <TableHead>decision</TableHead>
                  <TableHead>policy</TableHead>
                  <TableHead>status</TableHead>
                  <TableHead>by</TableHead>
                  <TableHead>decided (UTC)</TableHead>
                  <TableHead>reason</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {history.map((a) => (
                  <TableRow key={a.id}>
                    <TableCell>{a.id}</TableCell>
                    <TableCell className="font-mono text-xs">
                      <Link className={linkClass} to={`/incidents/${a.run_id}`}>
                        {a.run_id}
                      </Link>
                    </TableCell>
                    <TableCell>{a.decision_seq}</TableCell>
                    <TableCell className="font-mono text-xs">
                      {a.decision.abstain ? "abstain" : `${a.decision.action} ${a.decision.target} ${paramsText(a.decision.params)}`}
                    </TableCell>
                    <TableCell className="text-xs">
                      {a.policy_check ? (
                        <Badge variant={statusVariant(a.policy_check.passed ? "admitted" : "refused")}>{a.policy_check.passed ? "admitted" : `refused ${a.policy_check.failed_rules.join(",")}`}</Badge>
                      ) : (
                        "–"
                      )}
                    </TableCell>
                    <TableCell>
                      <StateBadge state={a.status} />
                    </TableCell>
                    <TableCell>{a.decided_by || "–"}</TableCell>
                    <TableCell className="whitespace-nowrap">{dateTime(a.decided_at)}</TableCell>
                    <TableCell className="text-xs">{a.reason || "–"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
