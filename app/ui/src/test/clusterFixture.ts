import type { ClusterPod, ClusterSnapshot, ClusterWorkload } from "../api";

const GIB = 1024 ** 3;

function pod(name: string): ClusterPod {
  return {
    namespace: "boutique",
    name,
    owner: { kind: "ReplicaSet", name: name.replace(/-a$/, "-rs") },
    node: "node-2",
    phase: "Running",
    ready: "1/1",
    restarts: 0,
    age_s: 3600,
    requests: { cpu_m: 100, mem_b: GIB / 8 },
    limits: { cpu_m: 500, mem_b: GIB / 2 },
    // 20 % of the limits
    usage: { cpu_m: 100, mem_b: Math.round(GIB / 10) },
    containers: [{ name: "server", state: "running", reason: null, last_termination: null }],
  };
}

function workload(name: string): ClusterWorkload {
  return {
    namespace: "boutique",
    name,
    kind: "Deployment",
    desired: 1,
    ready: 1,
    available: 1,
    updated: 1,
    image: `registry.example/${name}:v1`,
    revision: "1",
    conditions: [{ type: "Available", status: "True", reason: "MinimumReplicasAvailable" }],
    age_s: 3600,
  };
}

/** A hand-written healthy cluster: no issue rule fires on it. */
export const healthySnapshot: ClusterSnapshot = {
  t: "2026-10-12T12:00:00Z",
  source: "fixture",
  namespaces: ["boutique"],
  nodes: [
    {
      name: "node-1",
      role: "control",
      ready: true,
      kubelet: "v1.37.1",
      conditions: { Ready: "True", MemoryPressure: "False", DiskPressure: "False", PIDPressure: "False" },
      capacity: { cpu_m: 2000, mem_b: 8 * GIB },
      allocatable: { cpu_m: 1900, mem_b: 7.5 * GIB },
      usage: { cpu_m: 400, mem_b: 2 * GIB },
    },
    {
      name: "node-2",
      role: "worker",
      ready: true,
      kubelet: "v1.37.1",
      conditions: { Ready: "True", MemoryPressure: "False", DiskPressure: "False", PIDPressure: "False" },
      capacity: { cpu_m: 2000, mem_b: 8 * GIB },
      allocatable: { cpu_m: 1900, mem_b: 7.5 * GIB },
      usage: { cpu_m: 300, mem_b: 3 * GIB },
    },
  ],
  pods: [pod("frontend-a"), pod("cartservice-a"), pod("checkoutservice-a")],
  workloads: [workload("frontend"), workload("cartservice"), workload("checkoutservice")],
  events: [],
  chaos: [],
  metrics_status: { available: true, source: "metrics.k8s.io", sampled_at: "2026-10-12T12:00:00Z", pods_with_usage: 3, nodes_with_usage: 2 },
  errors: [],
};

/** Deep clone of `s` with the pod named `patch.name` merged with `patch`. */
export function withPod(s: ClusterSnapshot, patch: Partial<ClusterPod> & { name: string }): ClusterSnapshot {
  const next = structuredClone(s);
  const i = next.pods.findIndex((p) => p.name === patch.name);
  if (i < 0) throw new Error(`fixture has no pod ${patch.name}`);
  next.pods[i] = { ...next.pods[i], ...structuredClone(patch) };
  return next;
}

/** Deep clone of `s` with the workload named `patch.name` merged with `patch`. */
export function withWorkload(s: ClusterSnapshot, patch: Partial<ClusterWorkload> & { name: string }): ClusterSnapshot {
  const next = structuredClone(s);
  const i = next.workloads.findIndex((w) => w.name === patch.name);
  if (i < 0) throw new Error(`fixture has no workload ${patch.name}`);
  next.workloads[i] = { ...next.workloads[i], ...structuredClone(patch) };
  return next;
}
