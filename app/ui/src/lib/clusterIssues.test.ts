import { describe, expect, it } from "vitest";
import { healthySnapshot as H, withPod, withWorkload } from "../test/clusterFixture";
import { clusterHealth, deriveIssues, issueCounts, serviceOfPod } from "./clusterIssues";

const sev = (s: Parameters<typeof deriveIssues>[0], now?: number) => deriveIssues(s, now).map((i) => `${i.severity}:${i.kind}:${i.name}`);

describe("deriveIssues", () => {
  it("healthy snapshot has no issues", () => {
    expect(deriveIssues(H)).toEqual([]);
    expect(clusterHealth([])).toBe("healthy");
  });
  it("node not ready is critical", () => {
    const s = { ...H, nodes: [{ ...H.nodes[0], ready: false }, H.nodes[1]] };
    expect(sev(s)).toContain(`critical:Node:${H.nodes[0].name}`);
    expect(deriveIssues(s)[0]).toMatchObject({ title: `Node ${H.nodes[0].name}`, detail: "node not_ready", namespace: "" });
  });
  it("CrashLoopBackOff is critical", () => {
    const s = withPod(H, { name: "checkoutservice-a", containers: [{ name: "server", state: "waiting", reason: "CrashLoopBackOff", last_termination: null }] });
    expect(sev(s)).toContain("critical:Pod:checkoutservice-a");
    expect(deriveIssues(s)[0]).toMatchObject({ title: "Pod boutique/checkoutservice-a", detail: "crash loop (CrashLoopBackOff)" });
  });
  it("OOMKilled within an hour is critical, older is not", () => {
    const now = Date.parse("2026-10-12T12:00:00Z");
    const lt = (min: number) => ({ reason: "OOMKilled", exit_code: 137, t: new Date(now - min * 60_000).toISOString() });
    const recent = withPod(H, { name: "checkoutservice-a", containers: [{ name: "server", state: "running", reason: null, last_termination: lt(9) }] });
    expect(sev(recent, now)).toContain("critical:Pod:checkoutservice-a");
    expect(deriveIssues(recent, now)[0].detail).toBe("OOMKilled 9 min ago");
    expect(deriveIssues(withPod(H, { name: "checkoutservice-a", containers: [{ name: "server", state: "running", reason: null, last_termination: lt(90) }] }), now)).toEqual([]);
  });
  it("a non-OOM or timestamp-less termination is silent", () => {
    const now = Date.parse("2026-10-12T12:00:00Z");
    const c = (last_termination: { reason: string | null; exit_code: number | null; t: string | null }) =>
      withPod(H, { name: "frontend-a", containers: [{ name: "server", state: "running", reason: null, last_termination }] });
    expect(deriveIssues(c({ reason: "Completed", exit_code: 0, t: new Date(now - 60_000).toISOString() }), now)).toEqual([]);
    expect(deriveIssues(c({ reason: "OOMKilled", exit_code: 137, t: null }), now)).toEqual([]);
  });
  it("pod phase Failed is critical", () => {
    expect(sev(withPod(H, { name: "frontend-a", phase: "Failed" }))).toContain("critical:Pod:frontend-a");
  });
  it("workload with zero ready of desired>0 is critical; desired 0 is healthy", () => {
    expect(sev(withWorkload(H, { name: "frontend", ready: 0, available: 0 }))).toContain("critical:Deployment:frontend");
    expect(deriveIssues(withWorkload(H, { name: "frontend", desired: 0, ready: 0, available: 0, updated: 0 }))).toEqual([]);
  });
  it("ready < desired is warning", () => {
    expect(sev(withWorkload(H, { name: "frontend", desired: 2 }))).toContain("warning:Deployment:frontend");
    expect(deriveIssues(withWorkload(H, { name: "frontend", desired: 2 }))[0].detail).toBe("1 of 2 replicas ready");
  });
  it("a pod with a critical issue does not also get the restarts warning", () => {
    const s = withPod(H, { name: "checkoutservice-a", restarts: 5, containers: [{ name: "server", state: "waiting", reason: "CrashLoopBackOff", last_termination: null }] });
    const forPod = deriveIssues(s).filter((i) => i.name === "checkoutservice-a");
    expect(forPod).toHaveLength(1);
    expect(forPod[0].severity).toBe("critical");
  });
  it("restarts >= 3 is warning, 2 is not", () => {
    expect(sev(withPod(H, { name: "cartservice-a", restarts: 3 }))).toContain("warning:Pod:cartservice-a");
    expect(deriveIssues(withPod(H, { name: "cartservice-a", restarts: 2 }))).toEqual([]);
  });
  it("Pending longer than 60 s is warning, shorter is not", () => {
    expect(sev(withPod(H, { name: "cartservice-a", phase: "Pending", age_s: 61 }))).toContain("warning:Pod:cartservice-a");
    expect(deriveIssues(withPod(H, { name: "cartservice-a", phase: "Pending", age_s: 20 }))).toEqual([]);
    expect(deriveIssues(withPod(H, { name: "cartservice-a", phase: "Pending", age_s: null }))).toEqual([]);
  });
  it("usage above 90 % of limit is warning; missing limit or usage is silent", () => {
    expect(sev(withPod(H, { name: "cartservice-a", limits: { cpu_m: 300, mem_b: 1 }, usage: { cpu_m: 285, mem_b: 0 } }))).toContain("warning:Pod:cartservice-a");
    expect(deriveIssues(withPod(H, { name: "cartservice-a", limits: { cpu_m: 300, mem_b: 1 }, usage: { cpu_m: 285, mem_b: 0 } }))[0].detail).toBe("cpu 95 % of limit");
    expect(deriveIssues(withPod(H, { name: "cartservice-a", limits: null, usage: { cpu_m: 999, mem_b: 999 } }))).toEqual([]);
    expect(deriveIssues(withPod(H, { name: "cartservice-a", limits: { cpu_m: 0, mem_b: 0 }, usage: null }))).toEqual([]);
    expect(deriveIssues(withPod(H, { name: "cartservice-a", limits: { cpu_m: 0, mem_b: 0 }, usage: { cpu_m: 999, mem_b: 999 } }))).toEqual([]);
  });
  it("memory above 90 % of limit is warning", () => {
    const s = withPod(H, { name: "cartservice-a", limits: { cpu_m: 500, mem_b: 1000 }, usage: { cpu_m: 10, mem_b: 950 } });
    expect(deriveIssues(s)[0]).toMatchObject({ severity: "warning", detail: "memory 95 % of limit" });
  });
  it("active chaos is warning, finished is not", () => {
    const c = { kind: "StressChaos", name: "rc-1", namespace: "boutique", target: "cartservice", phase: "Running" as const, started: null, duration: null };
    expect(sev({ ...H, chaos: [c] })).toContain("warning:Chaos:rc-1");
    expect(deriveIssues({ ...H, chaos: [c] })[0].detail).toBe("chaos StressChaos running on cartservice");
    expect(deriveIssues({ ...H, chaos: [{ ...c, phase: "Finished" }] })).toEqual([]);
  });
  it("rollout in progress is info; uncovered Warning events are info grouped by object and reason", () => {
    expect(sev(withWorkload(H, { name: "frontend", desired: 2, ready: 2, updated: 1 }))).toContain("info:Deployment:frontend");
    const e = { t: H.t, type: "Warning" as const, reason: "FailedScheduling", kind: "Pod", name: "x", namespace: "boutique", message: "m", count: 2 };
    const issues = deriveIssues({ ...H, events: [e, { ...e, count: 3 }] });
    expect(issues).toHaveLength(1);
    expect(issues[0]).toMatchObject({ severity: "info", kind: "Event", count: 5, detail: "FailedScheduling ×5" });
  });
  it("Normal events are ignored; events on an already flagged object are skipped; node events have an empty namespace", () => {
    const e = { t: H.t, type: "Warning" as const, reason: "BackOff", kind: "Pod", name: "checkoutservice-a", namespace: "boutique", message: "m", count: 1 };
    const crashing = withPod(H, { name: "checkoutservice-a", phase: "Failed" });
    expect(deriveIssues({ ...crashing, events: [e] })).toHaveLength(1);
    expect(deriveIssues({ ...H, events: [{ ...e, type: "Normal" }] })).toEqual([]);
    const nodeEvent = { ...e, kind: "Node", name: "node-2", reason: "NodeNotReady", namespace: "" };
    expect(deriveIssues({ ...H, events: [nodeEvent] })[0]).toMatchObject({ kind: "Event", namespace: "" });
    const notReady = { ...H, nodes: [H.nodes[0], { ...H.nodes[1], ready: false }], events: [nodeEvent] };
    expect(deriveIssues(notReady)).toHaveLength(1);
  });
  it("sorts critical first and computes health", () => {
    const s = withWorkload(withPod(H, { name: "cartservice-a", restarts: 5 }), { name: "frontend", ready: 0, available: 0 });
    const issues = deriveIssues(s);
    expect(issues[0].severity).toBe("critical");
    expect(clusterHealth(issues)).toBe("critical");
    expect(clusterHealth(deriveIssues(withPod(H, { name: "cartservice-a", restarts: 5 })))).toBe("degraded");
  });
  it("info only keeps the cluster healthy", () => {
    expect(clusterHealth(deriveIssues(withWorkload(H, { name: "frontend", desired: 2, ready: 2, updated: 1 })))).toBe("healthy");
  });
  it("orders by severity then name, deterministically", () => {
    let s = withPod(H, { name: "frontend-a", restarts: 4 });
    s = withPod(s, { name: "cartservice-a", restarts: 4 });
    s = withWorkload(s, { name: "checkoutservice", desired: 2, ready: 2, updated: 1 });
    s = withWorkload(s, { name: "frontend", ready: 0, available: 0 });
    expect(sev(s)).toEqual(["critical:Deployment:frontend", "warning:Pod:cartservice-a", "warning:Pod:frontend-a", "info:Deployment:checkoutservice"]);
    expect(deriveIssues({ ...s, pods: [...s.pods].reverse(), workloads: [...s.workloads].reverse() })).toEqual(deriveIssues(s));
  });
  it("builds ids and cluster links per kind", () => {
    const s = withWorkload(withPod(H, { name: "cartservice-a", restarts: 3 }), { name: "frontend", ready: 0, available: 0 });
    const byName = Object.fromEntries(deriveIssues(s).map((i) => [i.name, i]));
    expect(byName["cartservice-a"]).toMatchObject({ id: "warning:Pod:boutique/cartservice-a:restarts", link: "/cluster?tab=resources&kind=pods&q=cartservice-a", count: 3 });
    expect(byName.frontend).toMatchObject({ id: "critical:Deployment:boutique/frontend:unavailable", link: "/cluster?tab=resources&kind=workloads&q=frontend" });
    const e = { t: H.t, type: "Warning" as const, reason: "FailedScheduling", kind: "Pod", name: "x y", namespace: "boutique", message: "m", count: 1 };
    expect(deriveIssues({ ...H, events: [e] })[0].link).toBe("/cluster?tab=resources&kind=events&q=x%20y");
  });
});

describe("issueCounts", () => {
  it("counts issues per severity", () => {
    const s = withWorkload(withPod(H, { name: "cartservice-a", restarts: 5 }), { name: "frontend", ready: 0, available: 0 });
    expect(issueCounts(deriveIssues(s))).toEqual({ critical: 1, warning: 1, info: 0 });
    expect(issueCounts([])).toEqual({ critical: 0, warning: 0, info: 0 });
  });
});

describe("serviceOfPod", () => {
  const p = H.pods[0];
  it("strips the ReplicaSet hash from the owner name", () => {
    expect(serviceOfPod({ ...p, name: "redis-cart-b94874frho-cn9j2", owner: { kind: "ReplicaSet", name: "redis-cart-b94874frho" } })).toBe("redis-cart");
    expect(serviceOfPod({ ...p, name: "cartservice-7d4f9c8b5d-x2x9z", owner: { kind: "ReplicaSet", name: "cartservice-7d4f9c8b5d" } })).toBe("cartservice");
  });
  it("keeps the owner name of a non-ReplicaSet owner", () => {
    expect(serviceOfPod({ ...p, name: "redis-cart-0", owner: { kind: "StatefulSet", name: "redis-cart" } })).toBe("redis-cart");
  });
  it("falls back to the pod name without the ReplicaSet and pod hashes", () => {
    expect(serviceOfPod({ ...p, name: "recommendationservice-a753lc58dr-c11er", owner: null })).toBe("recommendationservice");
    expect(serviceOfPod({ ...p, name: "standalone", owner: null })).toBe("standalone");
  });
});
