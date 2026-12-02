import { Bot, ChevronDown, Coins, Cpu, Timer, Wrench } from "lucide-react";
import { useState } from "react";
import type { AgentTrace, Decision, TranscriptEntry } from "../api";
import { compact, ms, num, usd } from "../lib/format";
import { cn } from "../lib/utils";
import { DecisionCard } from "./Decision";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "./ui/card";
import { EmptyState } from "./ui/empty-state";
import { StatCard } from "./ui/stat-card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "./ui/table";

const LONG = 600;

/** The decisions of every round: `decisions` (Stage 3), else the single `decision`. */
export function decisionsOf(agent: AgentTrace): Array<{ decision: Decision; reason: string | null }> {
  const list = agent.decisions?.length ? agent.decisions : agent.decision ? [agent.decision] : [];
  return list.map((decision, i) => ({
    decision,
    reason: agent.decisions?.length ? (agent.abstain_reasons?.[i] ?? null) : agent.abstain_reason,
  }));
}

function Collapsible({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  if (text.length <= LONG) return <pre className="font-mono text-xs break-words whitespace-pre-wrap">{text}</pre>;
  return (
    <div>
      <pre className="font-mono text-xs break-words whitespace-pre-wrap">{open ? text : `${text.slice(0, LONG)}…`}</pre>
      <Button variant="link" size="xs" className="mt-1" onClick={() => setOpen(!open)}>
        {open ? "show less" : `show all (${num(text.length)} chars)`}
      </Button>
    </div>
  );
}

function TranscriptItem({ entry, index }: { entry: TranscriptEntry; index: number }) {
  const flags = [
    entry.forced && "forced",
    entry.discarded && "discarded",
    entry.failed && "failed",
    entry.is_error && "error",
  ].filter(Boolean) as string[];
  return (
    <li className={cn("rounded-lg border border-border bg-card p-3", entry.role === "assistant" && "border-l-2 border-l-info", (entry.discarded || entry.failed) && "opacity-60")}>
      <div className="mb-1.5 flex flex-wrap items-center gap-2 text-xs">
        <span className="text-muted-foreground tabular-nums">[{index}]</span>
        <Badge variant={entry.role === "assistant" ? "info" : entry.role === "tool" ? "secondary" : "warning"}>{entry.role}</Badge>
        {entry.round != null && <span className="text-muted-foreground">round {entry.round}</span>}
        {entry.role === "tool" && (
          <span className="font-mono">
            #{entry.seq ?? "–"} {entry.tool}
          </span>
        )}
        {flags.map((f) => (
          <Badge key={f} variant="error">
            {f}
          </Badge>
        ))}
        {(entry.tokens_in || entry.tokens_out) ? (
          <span className="text-muted-foreground tabular-nums">
            {num(entry.tokens_in)} in / {num(entry.tokens_out)} out
          </span>
        ) : null}
        {entry.latency_ms ? <span className="text-muted-foreground tabular-nums">{ms(entry.latency_ms)}</span> : null}
        {entry.cost_usd ? <span className="text-muted-foreground tabular-nums">{usd(entry.cost_usd)}</span> : null}
        {entry.stop_reason && <span className="text-muted-foreground">stop: {entry.stop_reason}</span>}
      </div>
      {entry.content ? <Collapsible text={entry.content} /> : null}
      {entry.error && <p className="text-xs text-destructive-text">{entry.error}</p>}
      {(entry.tool_uses ?? []).length > 0 && (
        <ul className="mt-1 text-xs">
          {entry.tool_uses!.map((t) => (
            <li key={t.id} className="font-mono">
              → {t.name}({compact(t.args)})
            </li>
          ))}
        </ul>
      )}
      {entry.structured != null && (
        <div className="mt-1 text-xs">
          <span className="text-muted-foreground">structured:</span> <Collapsible text={JSON.stringify(entry.structured, null, 1)} />
        </div>
      )}
    </li>
  );
}

export function AgentPanel({ agent }: { agent: AgentTrace | null | undefined }) {
  const [highlight, setHighlight] = useState<number | null>(null);
  const [showTranscript, setShowTranscript] = useState(false);
  if (!agent) return <EmptyState icon={Bot} title="No agent data" description="Stage 2 record or configuration a: no LLM agent ran in this incident." />;

  const cite = (seq: number) => {
    setHighlight(seq);
    const el = document.getElementById(`tool-call-${seq}`);
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ behavior: "smooth", block: "center" });
  };
  const rounds = decisionsOf(agent);

  return (
    <div className="flex flex-col gap-5">
      <section className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <StatCard icon={Bot} label="model" value={`${agent.provider}/${agent.model}`} className="col-span-2 md:col-span-1" />
        <StatCard icon={Cpu} label="tokens in / out" value={`${num(agent.tokens_in)} / ${num(agent.tokens_out)}`} />
        <StatCard icon={Coins} label="cost" value={usd(agent.cost_usd)} />
        <StatCard icon={Timer} label="agent time" value={ms(agent.latency_ms)} />
        <StatCard icon={Wrench} label="tool calls" value={String(agent.tool_calls.length)} />
      </section>
      <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-muted-foreground">
        prompts {agent.prompts_version} · temperature {agent.temperature ?? "provider default"} · max_tokens {agent.max_tokens}
        {agent.limits_hit.length > 0 && (
          <>
            {" · limits hit "}
            {agent.limits_hit.map((l) => (
              <Badge key={l} variant="warning">
                {l}
              </Badge>
            ))}
          </>
        )}
      </p>

      <section className="flex flex-col gap-2">
        <h3 className="text-sm font-semibold">Decisions</h3>
        {rounds.length === 0 && <p className="text-sm text-muted-foreground">No decision. {agent.abstain_reason ? `Abstain reason: ${agent.abstain_reason}` : ""}</p>}
        {rounds.map((r, i) => (
          <DecisionCard key={i} decision={r.decision} abstainReason={r.reason} round={rounds.length > 1 ? i + 1 : undefined} onCite={cite} />
        ))}
      </section>

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Tool calls (read-only)</CardTitle>
        </CardHeader>
        <CardContent>
          {agent.tool_calls.length === 0 ? (
            <EmptyState compact icon={Wrench} title="No tool calls" />
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>#</TableHead>
                  <TableHead>tool</TableHead>
                  <TableHead>args</TableHead>
                  <TableHead>digest</TableHead>
                  <TableHead className="text-right">bytes</TableHead>
                  <TableHead className="text-right">latency</TableHead>
                  <TableHead>error</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {agent.tool_calls.map((c) => (
                  <TableRow
                    key={c.seq}
                    id={`tool-call-${c.seq}`}
                    data-highlighted={highlight === c.seq || undefined}
                    className={cn("scroll-mt-24", highlight === c.seq && "bg-warning-bg hover:bg-warning-bg")}
                  >
                    <TableCell className="font-mono">{c.seq}</TableCell>
                    <TableCell className="font-mono">{c.tool}</TableCell>
                    <TableCell className="max-w-xs truncate font-mono text-xs" title={compact(c.args)}>
                      {compact(c.args)}
                    </TableCell>
                    <TableCell className="font-mono text-xs" title={c.result_digest}>
                      {c.result_digest.slice(0, 12)}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{num(c.result_bytes)}</TableCell>
                    <TableCell className="text-right tabular-nums">{ms(c.latency_ms)}</TableCell>
                    <TableCell className="text-xs text-destructive-text">{c.error ?? ""}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <section>
        <Button variant="outline" size="sm" onClick={() => setShowTranscript(!showTranscript)} aria-expanded={showTranscript}>
          <ChevronDown aria-hidden className={cn("transition-transform", showTranscript && "rotate-180")} />
          {showTranscript ? "Hide" : "Show"} transcript ({agent.transcript.length} messages)
        </Button>
        {showTranscript && (
          <ol className="mt-3 flex animate-accordion-down flex-col gap-2">
            {agent.transcript.map((e, i) => (
              <TranscriptItem key={i} entry={e} index={i} />
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}
