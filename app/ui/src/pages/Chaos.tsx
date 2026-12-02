import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Brush, Coins, Radio, Server, Zap } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, type Configuration, errorText, type InjectRequest, type Mode } from "../api";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { Callout } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { EmptyState } from "../components/ui/empty-state";
import { Input } from "../components/ui/input";
import { FormField } from "../components/ui/label";
import { PageHeader } from "../components/ui/page-header";
import { Select } from "../components/ui/select";
import { Skeleton } from "../components/ui/skeleton";
import { toast } from "../components/ui/toast";
import { type StageEvent, useLiveEvents } from "../events";
import { navItem } from "../layouts/nav";
import { compact, hms, usd } from "../lib/format";
import { injectRules, stageLabel } from "../lib/inject";
import { statusTone, toneDot } from "../lib/statusColors";
import { cn } from "../lib/utils";

const NAV = navItem("/chaos");

/** A stage event with the time it reached this page (fallback when the event has no `t`). */
type TimedStage = StageEvent & { received: string };

const CONFIGURATIONS: Array<{ id: Configuration; label: string; note: string }> = [
  { id: "a", label: "a — localizer only", note: "BARO ranking, no agent and no action. No LLM." },
  { id: "b", label: "b — agent without localizer", note: "The LLM agent gets the service list instead of the ranking; policy P1 relaxed (no-localizer variant)." },
  { id: "v", label: "v — localizer + LLM recommendation", note: "The agent's action is recorded as a dry-run recommendation and never executed (GALA+ analogue)." },
  { id: "g", label: "g — localizer + rules", note: "Deterministic rules on the top candidate; no LLM is called." },
  { id: "full", label: "full — the method", note: "Localizer → LLM agent → policy → one typed action → SLO verification → rollback on failure." },
];
const MODES: Array<{ id: Mode; note: string }> = [
  { id: "dry-run", note: "actions are recorded with their before state but not applied" },
  { id: "human-approve", note: "each admitted decision waits for Approve / Reject on the Approvals page" },
  { id: "auto", note: "admitted actions are executed on the cluster" },
];
const FALLBACK_LLMS = ["claude-haiku", "gemini", "ollama", "claude", "fake"];

/** Flat key → value view for service responses whose shape is owned by the service (runner, brain). */
function KeyValues({ data }: { data: Record<string, unknown> | undefined }) {
  if (!data) return null;
  const entries = Object.entries(data);
  if (!entries.length) return <p className="text-xs text-muted-foreground">empty</p>;
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5 text-xs">
      {entries.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted-foreground">{k}</dt>
          <dd className="font-mono break-all">{typeof v === "number" && /usd/i.test(k) ? usd(v) : compact(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

function RecordLink({ runId }: { runId: string }) {
  const q = useQuery({ queryKey: ["incident", runId], queryFn: () => api.incident(runId), retry: false, refetchInterval: (query) => (query.state.data ? false : 10_000) });
  const imported = !!q.data || (q.error instanceof ApiError && q.error.status === 409); // 409: in several experiments
  return imported ? (
    <Button asChild size="sm" variant="outline">
      <Link to={`/incidents/${runId}?tab=actions`}>
        Open the record
        <ArrowRight aria-hidden />
      </Link>
    </Button>
  ) : (
    <span className="text-xs text-muted-foreground">The record link appears once the run is finished and imported (checked every 10 s).</span>
  );
}

function InjectForm({ onStarted }: { onStarted: (runId: string | null, response: Record<string, unknown>) => void }) {
  const [scenario, setScenario] = useState("");
  const [configuration, setConfiguration] = useState<Configuration>("full");
  const [llm, setLlm] = useState("");
  const [mode, setMode] = useState<Mode>("dry-run");
  const [confirm, setConfirm] = useState(false);
  const catalogue = useQuery({ queryKey: ["scenarios"], queryFn: api.scenarios, staleTime: 5 * 60_000, retry: false });
  const llmCfg = useQuery({ queryKey: ["configs", "llm"], queryFn: () => api.configVersions("llm") });
  const providers = llmCfg.data?.find((v) => v.is_active)?.data.providers;
  const llms = providers && typeof providers === "object" ? Object.keys(providers) : FALLBACK_LLMS;
  const byFault = new Map<string, string[]>();
  for (const sc of catalogue.data ?? []) byFault.set(sc.fault_type, [...(byFault.get(sc.fault_type) ?? []), sc.id]);
  const rules = injectRules(configuration);
  const needsLlm = rules.llm;
  const effMode: Mode = rules.modes.includes(mode) ? mode : rules.modes[0];
  const body: InjectRequest = { scenario_id: scenario.trim(), configuration, llm: needsLlm ? llm || null : null, mode: effMode };
  const valid = !!body.scenario_id && (!needsLlm || !!body.llm);
  const picked = catalogue.data?.find((sc) => sc.id === body.scenario_id);
  const m = useMutation({
    mutationFn: () => api.inject(body),
    onSuccess: (resp) => {
      setConfirm(false);
      onStarted(typeof resp.run_id === "string" ? resp.run_id : null, resp);
      toast({ title: "Fault injection started", description: typeof resp.run_id === "string" ? resp.run_id : compact(resp), variant: "success" });
    },
    onError: (e) => toast({ title: "Inject refused", description: e instanceof ApiError && e.status === 409 ? `A run is already active: ${e.detail}` : errorText(e), variant: "destructive" }),
  });
  const err = m.error ? (m.error instanceof ApiError && m.error.status === 409 ? `A run is already active: ${m.error.detail}` : errorText(m.error)) : null;
  const cfg = CONFIGURATIONS.find((c) => c.id === configuration)!;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Zap className="size-4 text-destructive" aria-hidden />
          Inject a fault
        </CardTitle>
        <CardDescription>One run at a time: baseline → inject → detect → localize → remediate → cleanup.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
          <FormField label="scenario">
            {catalogue.isError ? (
              <Input className="font-mono" placeholder="cpu_stress-cartservice" value={scenario} onChange={(e) => setScenario(e.target.value)} aria-label="scenario id" />
            ) : (
              <Select className="font-mono" value={scenario} onChange={(e) => setScenario(e.target.value)} aria-label="scenario">
                <option value="">{catalogue.isLoading ? "loading…" : "choose…"}</option>
                {[...byFault].map(([fault, ids]) => (
                  <optgroup key={fault} label={fault}>
                    {ids.map((id) => (
                      <option key={id} value={id}>
                        {id}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </Select>
            )}
            {catalogue.isError && <span className="text-xs text-warning-text">Scenario list unavailable ({errorText(catalogue.error)}); type the id.</span>}
          </FormField>
          <FormField label="configuration">
            <Select value={configuration} onChange={(e) => setConfiguration(e.target.value as Configuration)}>
              {CONFIGURATIONS.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label}
                </option>
              ))}
            </Select>
          </FormField>
          <FormField label="LLM">
            <Select value={needsLlm ? llm : ""} disabled={!needsLlm} onChange={(e) => setLlm(e.target.value)}>
              <option value="">{needsLlm ? "choose…" : "none"}</option>
              {llms.map((l) => (
                <option key={l} value={l}>
                  {l}
                </option>
              ))}
            </Select>
          </FormField>
          <FormField label="mode">
            <Select value={effMode} disabled={rules.modes.length === 1} onChange={(e) => setMode(e.target.value as Mode)}>
              {MODES.filter((x) => rules.modes.includes(x.id)).map((x) => (
                <option key={x.id} value={x.id}>
                  {x.id}
                </option>
              ))}
            </Select>
          </FormField>
        </div>
        <p className="text-xs text-muted-foreground">
          {cfg.note} Mode {effMode}: {MODES.find((x) => x.id === effMode)?.note}.{rules.note && <span className="ml-1 text-warning-text">Fixed: {rules.note}.</span>}
        </p>
        {picked && Object.keys(picked.params ?? {}).length > 0 && (
          <p className="rounded-md bg-muted px-3 py-2 font-mono text-xs text-muted-foreground">
            {picked.fault_type} on {picked.target}: {compact(picked.params)}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
          <Button variant="destructive" disabled={!valid} onClick={() => setConfirm(true)}>
            <Zap aria-hidden />
            Inject…
          </Button>
          {err && <span className="text-sm text-destructive-text">{err}</span>}
        </div>
      </CardContent>
      <ConfirmDialog open={confirm} title="Inject the fault?" confirmLabel="Inject" tone="danger" busy={m.isPending} error={err} onConfirm={() => m.mutate()} onCancel={() => setConfirm(false)}>
        <p className="text-muted-foreground">The runner measures the baseline, injects the fault into the stand and runs the incident end to end. Only one run can be active at a time.</p>
        <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5 rounded-lg border border-border bg-muted/50 p-3 font-mono text-xs">
          <dt className="text-muted-foreground">scenario</dt>
          <dd>{body.scenario_id}</dd>
          <dt className="text-muted-foreground">configuration</dt>
          <dd>{cfg.label}</dd>
          <dt className="text-muted-foreground">LLM</dt>
          <dd>{body.llm ?? "none"}</dd>
          <dt className="text-muted-foreground">mode</dt>
          <dd>{effMode}</dd>
        </dl>
        {effMode === "auto" && (configuration === "b" || configuration === "full") && <p className="text-xs font-medium text-destructive-text">Mode auto executes the agent's action on the cluster.</p>}
      </ConfirmDialog>
    </Card>
  );
}

function LiveProgress({ events, runId, onPick }: { events: TimedStage[]; runId: string | null; onPick: (id: string) => void }) {
  const runIds = [...new Set(events.map((e) => e.run_id))];
  const shown = runId ? events.filter((e) => e.run_id === runId) : events;
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Radio className="size-4 text-muted-foreground" aria-hidden />
          Live progress
        </CardTitle>
        {runIds.length > 0 && (
          <Select wrapperClassName="w-full sm:w-auto sm:min-w-72" className="h-8 font-mono text-xs" value={runId ?? ""} onChange={(e) => onPick(e.target.value)} aria-label="run">
            <option value="">all runs</option>
            {runIds.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </Select>
        )}
        {runId && (
          <div className="ml-auto">
            <RecordLink runId={runId} />
          </div>
        )}
      </CardHeader>
      <CardContent>
        {shown.length === 0 ? (
          <EmptyState compact icon={Radio} title={runId ? `Waiting for stage events of ${runId}…` : "No stage events since this page was opened."} />
        ) : (
          <ol className="relative ml-1 flex flex-col gap-2 border-l border-border pl-5 text-sm">
            {shown.map((e, i) => {
              const last = i === shown.length - 1;
              const tone = e.stage === "failed" || e.stage === "record_written" ? statusTone(e.stage) : last ? "info" : "neutral";
              return (
                <li key={i} className="relative grid grid-cols-[5rem_minmax(8rem,13rem)_4rem_1fr] items-baseline gap-3" title={e.stage}>
                  <span className={cn("absolute top-1.5 -left-[25px] size-2.5 rounded-full ring-4 ring-card", toneDot[tone], last && tone === "info" && "animate-pulse")} />
                  <span className="text-xs text-muted-foreground tabular-nums">{hms(e.t ?? e.received)}</span>
                  <span className={cn("font-medium", e.stage === "failed" && "text-destructive-text", e.stage === "record_written" && "text-success-text")}>{stageLabel(e.stage)}</span>
                  <span className="text-xs text-muted-foreground">{e.source ?? ""}</span>
                  <span className="truncate font-mono text-xs" title={compact(e.detail)}>
                    {!runId && <span className="mr-2 text-muted-foreground">{e.run_id}</span>}
                    {e.detail && typeof e.detail === "object" && Object.keys(e.detail).length === 0 ? "" : compact(e.detail)}
                  </span>
                </li>
              );
            })}
          </ol>
        )}
      </CardContent>
    </Card>
  );
}

function RunnerPanel() {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const status = useQuery({ queryKey: ["runner-status"], queryFn: api.runnerStatus, refetchInterval: 5_000, retry: false });
  const m = useMutation({
    mutationFn: api.cleanup,
    onSuccess: (resp) => {
      setConfirm(false);
      qc.invalidateQueries({ queryKey: ["runner-status"] });
      toast({ title: "Stand cleaned up", description: compact(resp), variant: "success" });
    },
    onError: (e) => toast({ title: "Cleanup refused", description: e instanceof ApiError && e.status === 409 ? `Refused while a run is active: ${e.detail}` : errorText(e), variant: "destructive" }),
  });
  const err = m.error ? (m.error instanceof ApiError && m.error.status === 409 ? `Refused while a run is active: ${m.error.detail}` : errorText(m.error)) : null;
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Server className="size-4 text-muted-foreground" aria-hidden />
          Runner
        </CardTitle>
        <Button variant="outline-destructive" size="sm" className="ml-auto" onClick={() => setConfirm(true)}>
          <Brush aria-hidden />
          Cleanup…
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {status.isLoading ? <Skeleton className="h-16 w-full" /> : status.isError ? <Callout variant="destructive">{errorText(status.error)}</Callout> : <KeyValues data={status.data} />}
        {m.data && (
          <p className="text-xs text-success-text">
            cleanup: <span className="font-mono">{compact(m.data)}</span>
          </p>
        )}
      </CardContent>
      <ConfirmDialog open={confirm} title="Clean up the stand?" confirmLabel="Cleanup" tone="danger" busy={m.isPending} error={err} onConfirm={() => m.mutate()} onCancel={() => setConfirm(false)}>
        <p className="text-muted-foreground">The runner undoes the active faults it has on record (Chaos Mesh objects and deployment env patches). Use it after an aborted run; a finished run cleans up by itself.</p>
      </ConfirmDialog>
    </Card>
  );
}

function BudgetPanel() {
  const budget = useQuery({ queryKey: ["budget"], queryFn: api.budget, refetchInterval: 30_000, retry: false });
  const llmCfg = useQuery({ queryKey: ["configs", "llm"], queryFn: () => api.configVersions("llm") });
  const caps = llmCfg.data?.find((v) => v.is_active)?.data.caps as { incident_usd?: number; daily_usd?: number; total_usd?: number | null } | undefined;
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Coins className="size-4 text-muted-foreground" aria-hidden />
          LLM budget
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {caps && (
          <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            caps (active LLM config): <Badge variant="secondary">{usd(caps.incident_usd)} per incident</Badge> <Badge variant="secondary">{usd(caps.daily_usd)} per day</Badge>{caps.total_usd != null && <> <Badge variant="secondary">{usd(caps.total_usd)} in total</Badge></>}
          </p>
        )}
        {budget.isLoading ? <Skeleton className="h-10 w-full" /> : budget.isError ? <Callout variant="destructive">{errorText(budget.error)}</Callout> : <KeyValues data={budget.data} />}
      </CardContent>
    </Card>
  );
}

export function ChaosPage() {
  const [events, setEvents] = useState<TimedStage[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [started, setStarted] = useState<Record<string, unknown> | null>(null);
  const qc = useQueryClient();
  useLiveEvents((e) => {
    if (e.kind !== "incident.stage") return;
    setEvents((prev) => [...prev, { ...e, received: new Date().toISOString() }].slice(-300));
    // The record is imported before `record_written` is published: fetch it now (the 10 s poll is the fallback).
    if (e.stage === "record_written") qc.invalidateQueries({ queryKey: ["incident", e.run_id] });
  });
  return (
    <div className="flex flex-col gap-5">
      <PageHeader icon={NAV.icon} title="Chaos" description={NAV.description} />
      <InjectForm
        onStarted={(id, resp) => {
          setRunId(id);
          setStarted(resp);
        }}
      />
      {started && (
        <Callout variant="success">
          <span className="text-xs">
            runner accepted: <span className="font-mono">{compact(started)}</span>
          </span>
        </Callout>
      )}
      <LiveProgress events={events} runId={runId} onPick={(id) => setRunId(id || null)} />
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <RunnerPanel />
        <BudgetPanel />
      </div>
    </div>
  );
}
