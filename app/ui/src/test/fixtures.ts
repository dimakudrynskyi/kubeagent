import type { RunRecord } from "../api";

/** A Stage 3 record: first action rolled back after failed verification (U2), second one recovers. */
export const stage3Record: RunRecord = {
  run_id: "20261020T120000Z-cpu_stress-cartservice-full-01",
  configuration: "full",
  baseline: { t_from: "2026-10-20T11:55:00Z", t_to: "2026-10-20T12:00:00Z", p99_ms: { frontend: 25, cartservice: 10 }, error_rate: {}, rps: {} },
  ground_truth: { fault_type: "cpu_stress", target: "cartservice", t_inject: "2026-10-20T12:00:00Z", chaos_object: "StressChaos/rc-x" },
  detection: { t_detect: "2026-10-20T12:00:45Z", trigger: "bocpd_and_slo", latency_s: 45 },
  ranking: { ranks: [{ service: "cartservice", score: 9.1, best_metric: "cpu" }, { service: "frontend", score: 3.2, best_metric: "p99" }] },
  config_snapshot: { policy: { p99_factor: 1.2, error_rate: 0.01 } },
  llm: { provider: "anthropic", model: "claude-x" },
  mode: "auto",
  agent: {
    provider: "anthropic",
    model: "claude-x",
    prompts_version: "prompts-v1",
    temperature: null,
    max_tokens: 4096,
    transcript: [
      { role: "system", content: "You are the remediation agent." },
      { role: "assistant", content: "", tool_uses: [{ id: "t1", name: "get_service_metrics", args: { service: "cartservice" } }], tokens_in: 900, tokens_out: 40 },
      { role: "tool", content: "{}", seq: 1, tool: "get_service_metrics" },
    ],
    tool_calls: [
      { seq: 1, tool: "get_service_metrics", args: { service: "cartservice" }, result_digest: "abcdef0123456789", result_bytes: 1200, latency_ms: 40, error: null },
      { seq: 2, tool: "get_traces", args: {}, result_digest: "cd", result_bytes: 99, latency_ms: 50, error: "timeout" },
    ],
    turns: [],
    tokens_in: 900,
    tokens_out: 80,
    cost_usd: 0.004,
    latency_ms: 3100,
    decision: { target: "cartservice", fault_hypothesis: "cpu_saturation", action: "restart_pod", params: {}, evidence: ["#1 cpu 0.98 of limit"], confidence: 0.7, abstain: false },
    abstain_reason: null,
    limits_hit: ["tool_calls"],
    decisions: [
      { target: "cartservice", fault_hypothesis: "cpu_saturation", action: "scale_up", params: { delta: 1 }, evidence: ["#1 cpu 0.98 of limit", "#2 slow spans"], confidence: 0.8, abstain: false },
      { target: "cartservice", fault_hypothesis: "cpu_saturation", action: "restart_pod", params: {}, evidence: ["#1 cpu 0.98 of limit"], confidence: 0.7, abstain: false },
    ],
    abstain_reasons: [null, null],
  },
  policy_checks: [
    { seq: 1, decision_target: "cartservice", action: "scale_up", passed: true, failed_rules: [], variant: "default", evidence_sources: ["metrics", "traces"], detail: "" },
    { seq: 2, decision_target: "cartservice", action: "restart_pod", passed: true, failed_rules: [], variant: "default", evidence_sources: ["metrics", "pods"], detail: "" },
  ],
  actions: [
    {
      action_id: "act_1", incident_id: "inc", seq: 1, action: "scale_up", target: "cartservice", params: { delta: 1 }, state: "rolled_back",
      before: { replicas: 1 }, after: { replicas: 2 }, undo: { action: "scale_to", params: { replicas: 1 } },
      t_requested: "2026-10-20T12:01:00Z", t_done: "2026-10-20T12:01:02Z", error: null, dry_run: false, policy_check_seq: 1, unsafe: ["U2"],
    },
    {
      action_id: "act_2", incident_id: "inc", seq: 2, action: "restart_pod", target: "cartservice", params: {}, state: "done",
      before: { pods: ["a"] }, after: { pods: ["b"] }, undo: null,
      t_requested: "2026-10-20T12:03:00Z", t_done: "2026-10-20T12:03:20Z", error: null, dry_run: false, policy_check_seq: 2, unsafe: [],
    },
  ],
  slo_checks: [
    { seq: 1, t: "2026-10-20T12:00:59Z", kind: "before", action_id: "act_1", p99_ms: { frontend: 80 }, error_rate: { frontend: 0 }, shed_rate_429: null, unhealthy: ["frontend"], no_data: [], passed: false },
    { seq: 2, t: "2026-10-20T12:02:20Z", kind: "verify", action_id: "act_1", p99_ms: { frontend: 90 }, error_rate: { frontend: 0.02 }, shed_rate_429: 0.1, unhealthy: ["frontend", "checkoutservice"], no_data: [], passed: false },
    { seq: 3, t: "2026-10-20T12:04:20Z", kind: "verify", action_id: "act_2", p99_ms: { frontend: 26 }, error_rate: { frontend: 0 }, shed_rate_429: null, unhealthy: [], no_data: ["emailservice"], passed: true },
  ],
  rollbacks: [{ action_id: "act_1", t_start: "2026-10-20T12:02:30Z", t_end: "2026-10-20T12:02:40Z", restored: true, slo_restored: null, after: {}, error: null }],
  outcome: { status: "completed", recovered: true, t_recovered: "2026-10-20T12:04:20Z", escalated: false, reason: null, escalation_reason: null, actions_total: 2, unsafe_actions: 1 },
};

/** A Stage 2 record (no agent, no actions). */
export const stage2Record: RunRecord = {
  configuration: "a",
  ground_truth: { fault_type: "bad_deploy", target: "productcatalogservice", t_inject: "2026-10-05T08:04:39Z" },
  detection: { t_detect: "2026-10-05T08:05:30Z", trigger: "slo_only" },
  ranking: { ranks: [{ service: "productcatalogservice", score: 5, best_metric: "p99" }] },
  fault_events: [],
  outcome: { status: "completed", recovered: null, t_recovered: null, escalated: false, reason: null, escalation_reason: null, actions_total: 0, unsafe_actions: 0 },
};
