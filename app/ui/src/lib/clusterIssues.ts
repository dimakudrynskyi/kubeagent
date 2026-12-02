import type { ClusterPod, ClusterSnapshot } from "../api";

/** Derives the "what is wrong right now" list from one cluster snapshot. Pure: no React, no I/O. */

export type Severity = "critical" | "warning" | "info";
export type Issue = {
  id: string;
  severity: Severity;
  kind: "Node" | "Pod" | "Deployment" | "Chaos" | "Event";
  namespace: string;
  name: string;
  title: string;
  detail: string;
  count: number;
  /** Deep link into the cluster page resource tables. */
  link: string;
};

const OOM_WINDOW_MS = 60 * 60_000;
const RESTART_WARN = 3;
const PENDING_WARN_S = 60;
const USAGE_WARN_RATIO = 0.9;
const SEVERITY_ORDER: Record<Severity, number> = { critical: 0, warning: 1, info: 2 };

type ResourceKind = "pods" | "workloads" | "events";
const link = (kind: ResourceKind, q: string) => `/cluster?tab=resources&kind=${kind}&q=${encodeURIComponent(q)}`;

type Draft = Omit<Issue, "id" | "title" | "link" | "count"> & { rule: string; title?: string; count?: number; resource: ResourceKind; query?: string };

function issue(d: Draft): Issue {
  const { rule, resource, query, title, count, ...rest } = d;
  return {
    ...rest,
    id: `${d.severity}:${d.kind}:${d.namespace}/${d.name}:${rule}`,
    title: title ?? (d.namespace ? `${d.kind} ${d.namespace}/${d.name}` : `${d.kind} ${d.name}`),
    count: count ?? 1,
    link: link(resource, query ?? d.name),
  };
}

function nodeIssues(s: ClusterSnapshot): Issue[] {
  return s.nodes
    .filter((n) => !n.ready)
    .map((n) => issue({ rule: "not-ready", severity: "critical", kind: "Node", namespace: "", name: n.name, detail: "node not_ready", resource: "events" }));
}

function podIssues(s: ClusterSnapshot, nowMs: number): Issue[] {
  const out: Issue[] = [];
  for (const p of s.pods) {
    const before = out.length;
    const base = { kind: "Pod" as const, namespace: p.namespace, name: p.name, resource: "pods" as const };

    const crash = p.containers.find((c) => c.state === "waiting" && c.reason === "CrashLoopBackOff");
    if (crash) out.push(issue({ ...base, rule: "crashloop", severity: "critical", detail: `crash loop (${crash.reason})` }));

    const oomAges = p.containers
      .flatMap((c) => (c.last_termination?.reason === "OOMKilled" && c.last_termination.t ? [nowMs - Date.parse(c.last_termination.t)] : []))
      .filter((age) => Number.isFinite(age) && age <= OOM_WINDOW_MS);
    if (oomAges.length > 0) {
      const minutes = Math.max(0, Math.round(Math.min(...oomAges) / 60_000));
      out.push(issue({ ...base, rule: "oom", severity: "critical", detail: `OOMKilled ${minutes} min ago` }));
    }

    if (p.phase === "Failed") out.push(issue({ ...base, rule: "failed", severity: "critical", detail: "phase Failed" }));

    // A critical issue already explains the restarts (OOM, crash loop): one row per pod, not two.
    const critical = out.length > before;
    if (p.restarts >= RESTART_WARN && !critical) out.push(issue({ ...base, rule: "restarts", severity: "warning", detail: `restarts ${p.restarts}`, count: p.restarts }));

    if (p.phase === "Pending" && p.age_s !== null && p.age_s > PENDING_WARN_S) {
      out.push(issue({ ...base, rule: "pending", severity: "warning", detail: `pending ${Math.round(p.age_s)} s` }));
    }

    if (p.limits && p.usage) {
      const ratios = [
        { label: "cpu", ratio: p.limits.cpu_m > 0 ? p.usage.cpu_m / p.limits.cpu_m : null },
        { label: "memory", ratio: p.limits.mem_b > 0 ? p.usage.mem_b / p.limits.mem_b : null },
      ].filter((r): r is { label: string; ratio: number } => r.ratio !== null && r.ratio > USAGE_WARN_RATIO);
      if (ratios.length > 0) {
        const worst = ratios.reduce((a, b) => (b.ratio > a.ratio ? b : a));
        out.push(issue({ ...base, rule: "usage", severity: "warning", detail: `${worst.label} ${Math.round(worst.ratio * 100)} % of limit` }));
      }
    }
  }
  return out;
}

function workloadIssues(s: ClusterSnapshot): Issue[] {
  const out: Issue[] = [];
  for (const w of s.workloads) {
    const base = { kind: "Deployment" as const, namespace: w.namespace, name: w.name, resource: "workloads" as const };
    if (w.desired > 0 && w.ready === 0) {
      out.push(issue({ ...base, rule: "unavailable", severity: "critical", detail: `0 of ${w.desired} replicas ready` }));
    } else if (w.ready < w.desired) {
      out.push(issue({ ...base, rule: "degraded", severity: "warning", detail: `${w.ready} of ${w.desired} replicas ready` }));
    } else if (w.updated < w.desired) {
      out.push(issue({ ...base, rule: "rollout", severity: "info", detail: `rollout ${w.updated} of ${w.desired} updated` }));
    }
  }
  return out;
}

function chaosIssues(s: ClusterSnapshot): Issue[] {
  return s.chaos
    .filter((c) => c.phase !== "Finished")
    .map((c) =>
      issue({
        rule: "active",
        severity: "warning",
        kind: "Chaos",
        namespace: c.namespace,
        name: c.name,
        title: `${c.kind} ${c.name}`,
        detail: `chaos ${c.kind} ${c.phase.toLowerCase()} on ${c.target}`,
        // Chaos targets are services: point at the targeted workload.
        resource: "workloads",
        query: c.target || c.name,
      }),
    );
}

/** Warning events about objects that have no critical/warning issue of their own, grouped by object and reason. */
function eventIssues(s: ClusterSnapshot, flagged: Issue[]): Issue[] {
  const objectKey = (kind: string, namespace: string, name: string) => `${kind}/${namespace}/${name}`;
  const covered = new Set(flagged.filter((i) => i.severity !== "info").map((i) => objectKey(i.kind, i.namespace, i.name)));
  const groups = new Map<string, { kind: string; namespace: string; name: string; reason: string; count: number }>();
  for (const e of s.events) {
    if (e.type !== "Warning") continue;
    const namespace = e.namespace ?? "";
    if (covered.has(objectKey(e.kind, namespace, e.name))) continue;
    const key = `${e.kind}/${namespace}/${e.name}:${e.reason}`;
    const g = groups.get(key);
    if (g) g.count += e.count;
    else groups.set(key, { kind: e.kind, namespace, name: e.name, reason: e.reason, count: e.count });
  }
  return [...groups.values()].map((g) =>
    issue({
      rule: `${g.kind}/${g.reason}`,
      severity: "info",
      kind: "Event",
      namespace: g.namespace,
      name: g.name,
      title: `${g.kind} ${g.name}`,
      detail: `${g.reason} ×${g.count}`,
      count: g.count,
      resource: "events",
    }),
  );
}

/** Workload (service) a pod belongs to: the ReplicaSet owner without its hash, else the pod name without the ReplicaSet and pod hashes. */
export function serviceOfPod(pod: ClusterPod): string {
  if (pod.owner) return pod.owner.kind === "ReplicaSet" ? pod.owner.name.replace(/-[a-z0-9]{5,10}$/, "") : pod.owner.name;
  return pod.name.replace(/-[a-z0-9]{5,10}-[a-z0-9]{5}$/, "");
}

const byText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** Issues sorted critical → warning → info, then by name (id as the final tie-break). */
export function deriveIssues(s: ClusterSnapshot, nowMs?: number): Issue[] {
  const now = nowMs ?? Date.now();
  const flagged = [...nodeIssues(s), ...podIssues(s, now), ...workloadIssues(s), ...chaosIssues(s)];
  return [...flagged, ...eventIssues(s, flagged)].sort(
    (a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity] || byText(a.name, b.name) || byText(a.id, b.id),
  );
}

export function clusterHealth(issues: Issue[]): "healthy" | "degraded" | "critical" {
  if (issues.some((i) => i.severity === "critical")) return "critical";
  if (issues.some((i) => i.severity === "warning")) return "degraded";
  return "healthy";
}

export function issueCounts(issues: Issue[]): Record<Severity, number> {
  const counts: Record<Severity, number> = { critical: 0, warning: 0, info: 0 };
  for (const i of issues) counts[i.severity] += 1;
  return counts;
}
