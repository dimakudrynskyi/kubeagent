/** Typed client of the control-plane API (session auth, CSRF cookie). */

export type Incident = {
  run_id: string;
  experiment_id: string;
  configuration: string;
  seq: number;
  scenario_id: string;
  fault_type: string;
  target: string;
  llm: string;
  mode?: string;
  t_created: string;
  t_inject: string | null;
  t_detect: string | null;
  trigger: string;
  detection_latency_s: number | null;
  rank_of_truth: number | null;
  top3: string[];
  outcome_status: string;
  recovered: boolean | null;
  t_recovered?: string | null;
  t_confirmed?: string | null;
  mttr_s?: number | null;
  escalated: boolean;
  escalation_reason?: string;
  actions_count: number;
  /** integer counts of rcagent_core remediation_counts_for (0 in rows imported before they existed) */
  executed_live?: number;
  unsafe_actions?: number;
  collateral_actions?: number;
  rollbacks?: number;
  rollbacks_ok?: number;
  /** ADR-026: recovery confirmed after an undo, without a new action */
  recovered_after_rollback?: boolean;
  cost_usd?: number | null;
  tokens_in?: number | null;
  tokens_out?: number | null;
};

// ---- run record (rcagent_core.schemas.IncidentRecord); Stage 3 fields are optional/empty in Stage 2 records

export type ActionName = "restart_pod" | "rollback_deployment" | "scale_up" | "traffic_limit";
export type ActionState = "requested" | "before_recorded" | "executing" | "done" | "failed" | "rolled_back" | "refused";

export type ActionParams = { delta?: number | null; rps?: number | null; to_revision?: number | null };

export type Decision = {
  target: string;
  fault_hypothesis: string;
  action: ActionName | null;
  params: ActionParams;
  evidence: string[];
  confidence: number;
  abstain: boolean;
};

export type ToolCall = {
  seq: number;
  tool: string;
  args: Record<string, unknown>;
  result_digest: string;
  result_bytes: number;
  latency_ms: number;
  error: string | null;
};

export type LLMTurn = { seq: number; role: string; content_ref: string; tokens_in: number; tokens_out: number; latency_ms: number };

export type TranscriptEntry = {
  role: string;
  content?: string;
  tool_uses?: Array<{ id: string; name: string; args: Record<string, unknown> }>;
  tool_use_id?: string | null;
  is_error?: boolean;
  round?: number;
  seq?: number | null;
  tool?: string;
  tokens_in?: number;
  tokens_out?: number;
  latency_ms?: number;
  stop_reason?: string;
  cost_usd?: number;
  forced?: boolean;
  discarded?: boolean;
  failed?: boolean;
  error?: string | null;
  [key: string]: unknown;
};

export type AgentTrace = {
  provider: string;
  model: string;
  prompts_version: string;
  temperature: number | null;
  max_tokens: number;
  transcript: TranscriptEntry[];
  tool_calls: ToolCall[];
  turns: LLMTurn[];
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  latency_ms: number;
  decision: Decision | null;
  abstain_reason: string | null;
  limits_hit: string[];
  decisions?: Decision[];
  abstain_reasons?: Array<string | null>;
};

export type PolicyCheck = {
  seq: number;
  decision_target: string;
  action: ActionName | null;
  passed: boolean;
  failed_rules: string[];
  variant: string;
  evidence_sources: string[];
  detail: string;
};

export type ActionRecord = {
  action_id: string;
  incident_id: string;
  seq: number;
  action: ActionName;
  target: string;
  params: Record<string, unknown>;
  state: ActionState;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  undo: Record<string, unknown> | null;
  t_requested: string;
  t_before_recorded?: string | null;
  t_done: string | null;
  error: string | null;
  dry_run: boolean;
  policy_check_seq: number | null;
  unsafe: string[];
};

export type SloCheck = {
  seq: number;
  t: string;
  kind: "before" | "verify";
  action_id: string | null;
  p99_ms: Record<string, number>;
  error_rate: Record<string, number>;
  shed_rate_429: number | null;
  unhealthy: string[];
  no_data: string[];
  /** calls per service in the SLO rate window (ADR-027); absent/empty in older records */
  calls?: Record<string, number>;
  /** services with too few calls to be judged (ADR-027); never unhealthy, never collateral */
  insufficient_data?: string[];
  passed: boolean;
  /** verify checks: part of the series the verdict was judged on (ADR-025); absent in older records = true */
  series?: boolean;
};

export type RollbackRecord = {
  action_id: string;
  t_start: string;
  t_end: string | null;
  restored: boolean;
  slo_restored: boolean | null;
  after: Record<string, unknown>;
  error: string | null;
};

export type Outcome = {
  status: string;
  recovered: boolean | null;
  t_recovered: string | null;
  /** last check of the successful verification series (ADR-025); absent in older records */
  t_confirmed?: string | null;
  escalated: boolean;
  reason: string | null;
  escalation_reason: string | null;
  actions_total: number;
  unsafe_actions: number;
  /** ADR-026: confirmed by a series measured after a rollback, WITHOUT a new action */
  recovered_after_rollback?: boolean;
};

export type RunRecord = {
  run_id?: string;
  configuration?: string;
  scenario?: { id: string; fault_type: string; target: string; params?: Record<string, unknown> };
  baseline?: { t_from: string; t_to: string; p99_ms: Record<string, number>; error_rate: Record<string, number>; rps: Record<string, number>; p99_statistic?: string } | null;
  ground_truth?: { fault_type: string; target: string; t_inject: string; chaos_object?: string | null; deployment_revision_before?: number | null } | null;
  detection?: { t_detect: string; trigger: string; t_change_estimate?: string | null; latency_s?: number | null; bocpd_index?: number | null } | null;
  ranking?: { ranks: Array<{ service: string; score: number; best_metric: string | null }>; window_from?: string; window_to?: string } | null;
  config_snapshot?: Record<string, any>;
  llm?: { provider: string; model: string } | null;
  mode?: string | null;
  agent?: AgentTrace | null;
  policy_checks?: PolicyCheck[];
  actions?: ActionRecord[];
  slo_checks?: SloCheck[];
  rollbacks?: RollbackRecord[];
  outcome?: Outcome;
  /** stand restore after the run: actions the remediation left applied and the cleanup undid (never in `rollbacks`) */
  cleanup?: { undone_actions?: Array<{ action_id: string; action?: string; target?: string; restored?: boolean; error?: string | null }> } | null;
  [key: string]: unknown;
};

export type IncidentDetail = Incident & { record: RunRecord };

export type Page<T> = { count: number; next: string | null; previous: string | null; results: T[] };

export type ServiceRow = {
  service: string;
  traced: boolean;
  cpu_ratio: number;
  mem_bytes: number;
  p50_ms: number;
  /** SLO series (detector rate window); null = no samples. */
  p99_ms: number | null;
  /** p90 of the SLO p99 series over the last 30 min; null = no reference. */
  p99_ref_ms: number | null;
  /** Error ratio (0..1); null = no traffic. */
  error_rate: number | null;
  /** Calls in the SLO rate window. */
  calls?: number | null;
  /** Too few calls to judge (ADR-027). */
  insufficient_data?: boolean;
  /** Unhealthy by the loop's SLO checker (policy.yaml). */
  degraded: boolean;
};

export type Overview = {
  t: string;
  source?: "live" | "fixture";
  nodes: Array<Record<string, string | boolean>>;
  frontend?: { p99_ms: number; error_rate: number; rps: number };
  services?: ServiceRow[];
  graph: { nodes: string[]; edges: Array<{ parent: string; child: string; calls: number }>; error?: string };
  error?: string;
};

/** CPU in millicores, memory in bytes. */
export type Res = { cpu_m: number; mem_b: number };
export type ClusterNode = {
  name: string;
  role: string;
  ready: boolean;
  kubelet: string;
  conditions: Record<string, string>;
  capacity: Res | null;
  allocatable: Res | null;
  usage: Res | null;
};
export type ContainerState = {
  name: string;
  state: "running" | "waiting" | "terminated";
  reason: string | null;
  last_termination: { reason: string | null; exit_code: number | null; t: string | null } | null;
};
export type ClusterPod = {
  namespace: string;
  name: string;
  owner: { kind: string; name: string } | null;
  node: string | null;
  /** Pending | Running | Failed | Succeeded | Unknown */
  phase: string;
  ready: string;
  restarts: number;
  age_s: number | null;
  requests: Res | null;
  limits: Res | null;
  usage: Res | null;
  containers: ContainerState[];
};
export type ClusterWorkload = {
  namespace: string;
  name: string;
  kind: "Deployment";
  desired: number;
  ready: number;
  available: number;
  updated: number;
  image: string;
  revision: string;
  conditions: Array<{ type: string; status: string; reason: string | null }>;
  age_s: number | null;
};
export type ClusterEvent = {
  t: string;
  type: "Normal" | "Warning";
  reason: string;
  kind: string;
  name: string;
  /** Empty (or absent) for cluster-scoped objects such as nodes. */
  namespace: string;
  message: string;
  count: number;
};
export type ChaosObject = {
  kind: string;
  name: string;
  namespace: string;
  target: string;
  phase: "Pending" | "Running" | "Finished";
  started: string | null;
  duration: string | null;
};
export type ClusterSnapshot = {
  t: string;
  source: "live" | "fixture";
  note?: string;
  namespaces: string[];
  nodes: ClusterNode[];
  pods: ClusterPod[];
  workloads: ClusterWorkload[];
  events: ClusterEvent[];
  chaos: ChaosObject[];
  metrics_status: { available: boolean; source: string; sampled_at: string | null; pods_with_usage: number; nodes_with_usage: number };
  errors: Array<{ source: string; error: string }>;
};

/** Remediation numbers of one configuration x LLM slice (integer columns of the incidents; completed runs only). */
export type RemediationRow = {
  configuration: string;
  /** "" for configurations without an LLM, incl. rule-based g */
  llm: string;
  n: number;
  scored: number;
  recovery_defined: number;
  recovered: number;
  recovered_share: number | null;
  mttr_median_s: number | null;
  executed_live: number;
  unsafe_actions: number;
  unsafe_share: number | null;
};

export type ExperimentSummary = {
  experiment_id: string;
  n: number;
  remediation?: RemediationRow[];
  metrics: {
    overall: Record<string, number | Record<string, number>>;
    by_fault_type: Record<string, Record<string, number | Record<string, number>>>;
    by_configuration: Record<string, Record<string, number | Record<string, number>>>;
  };
};

// ---- control plane (Stage 3)

export type KillSwitch = { enabled: boolean; reason: string; changed_at: string | null; changed_by: string | null; env_override: boolean };

export type ActionAudit = {
  action_id: string;
  incident_id: string;
  incident: string | null;
  /** experiment of the linked incident (a run id alone may exist in several experiments) */
  experiment_id?: string | null;
  seq: number;
  action: string;
  target: string;
  params: Record<string, unknown>;
  state: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  undo: Record<string, unknown> | null;
  dry_run: boolean;
  unsafe: string[];
  policy_check_seq: number | null;
  t_requested: string;
  t_done: string | null;
  t_updated: string;
  error: string;
  rollback: RollbackRecord | null;
  /** undone by the stand cleanup after the run: `state` is rolled_back though the run record says done */
  undone_at_cleanup?: boolean;
  source: string;
  synced_at: string;
};

/** `deciding` = claimed by one operator while the brain is being told (transient; treat as open, not decidable). */
export type ApprovalStatus = "pending" | "deciding" | "approved" | "rejected" | "expired";

export type Approval = {
  id: number;
  run_id: string;
  decision_seq: number; // decision round of the run (1-based)
  decision: Decision;
  policy_check: PolicyCheck | null;
  requested_at: string;
  expires_at: string;
  status: ApprovalStatus;
  decided_by: string;
  decided_at: string | null;
  reason: string;
};

export type Configuration = "a" | "b" | "v" | "g" | "full";
export type Mode = "auto" | "dry-run" | "human-approve";
export type Scenario = { id: string; fault_type: string; target: string; params: Record<string, unknown> };
export type InjectRequest = { scenario_id: string; configuration: Configuration; llm: string | null; mode: Mode };

export type ConfigKind = "detector" | "llm" | "policy" | "experiment";
export type ConfigVersion = {
  kind: ConfigKind;
  version: number;
  data: Record<string, unknown>;
  is_active: boolean;
  comment: string;
  created_at: string;
  created_by: string | null;
};
export type JsonSchema = Record<string, any>;

function csrfToken(): string {
  return document.cookie.split("; ").find((c) => c.startsWith("csrftoken="))?.split("=")[1] ?? "";
}

export class ApiError extends Error {
  status: number;
  body: unknown;
  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.status = status;
    this.body = body;
  }
  /** `detail` of a DRF error body, else the raw text. */
  get detail(): string {
    const b = this.body;
    if (b && typeof b === "object" && "detail" in b) return String((b as { detail: unknown }).detail);
    return this.message;
  }
}

/** Human-readable text of any request error: DRF `detail`, field errors `{field: [msg]}`, or the raw text. */
export function errorText(err: unknown): string {
  if (!(err instanceof ApiError)) return String(err);
  const b = err.body;
  if (b && typeof b === "object" && !Array.isArray(b)) {
    const obj = b as Record<string, unknown>;
    if ("detail" in obj) return String(obj.detail);
    const parts = Object.entries(obj).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join("; ") : typeof v === "string" ? v : JSON.stringify(v)}`);
    if (parts.length) return `${err.status} — ${parts.join(" · ")}`;
  }
  return `${err.status} — ${err.message.slice(0, 500)}`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    credentials: "include",
    ...init,
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken(), ...(init.headers ?? {}) },
  });
  if (!res.ok) {
    const text = await res.text();
    let body: unknown = text;
    try {
      body = JSON.parse(text);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, text, body);
  }
  return (await res.json()) as T;
}

const post = <T,>(path: string, body: unknown = {}) => request<T>(path, { method: "POST", body: JSON.stringify(body) });
const qs = (params: Record<string, string | undefined>) =>
  new URLSearchParams(Object.entries(params).filter((e): e is [string, string] => !!e[1])).toString();

/** Runner state from `/api/control/runner-status` (extra keys are passed through). */
export type RunnerStatus = { active_run: string | null; active_stage: string | null; experiment_id?: string; mode?: string; [k: string]: unknown };

/** One run on the Now page, reconstructed by the backend from `incident.stage` events (`apps/control/live.py`). */
export type LiveRun = {
  run_id: string;
  source: string;
  experiment_id: string;
  scenario_id: string;
  fault_type: string;
  target: string;
  configuration: string;
  llm: string;
  mode: string;
  stage: string;
  stages: Array<{ stage: string; t: string; detail: unknown; source: string }>;
  t_started: string;
  t_updated: string;
  /** `stale` = still active but silent for longer than the backend's STALE_AFTER (read-time only). */
  status: "active" | "done" | "failed" | "stale";
  incident: number | null;
};
/** `GET /api/control/live`. `runner`, `kill_switch`, `budget` are null for non-staff and `{error}` when the service failed. */
export type LiveState = {
  runs: LiveRun[];
  runner: RunnerStatus | { error: string } | null;
  kill_switch: KillSwitch | { error: string } | null;
  approvals_pending: number;
  chaos_active: ChaosObject[];
  chaos_error?: string;
  budget: Record<string, unknown> | { error: string } | null;
};

export const api = {
  csrf: () => request<{ csrfToken: string }>("/api/auth/csrf"),
  me: () => request<{ username: string; is_staff: boolean }>("/api/auth/me"),
  login: (username: string, password: string) => post<{ username: string }>("/api/auth/login", { username, password }),
  logout: () => post<{ ok: boolean }>("/api/auth/logout"),
  incidents: (params: Record<string, string>) => request<Page<Incident>>(`/api/incidents/?${new URLSearchParams(params).toString()}`),
  /** A run id may exist in several experiments (re-ranked copies): `experiment` disambiguates (409 otherwise). */
  incident: (runId: string, experiment?: string) =>
    request<IncidentDetail>(`/api/incidents/${encodeURIComponent(runId)}/${experiment ? `?${new URLSearchParams({ experiment })}` : ""}`),
  experiments: () => request<ExperimentSummary[]>("/api/experiments"),
  overview: () => request<Overview>("/api/cluster/overview"),
  snapshot: () => request<ClusterSnapshot>("/api/cluster/snapshot"),

  // control (staff only)
  killSwitch: () => request<KillSwitch>("/api/control/kill-switch"),
  setKillSwitch: (enabled: boolean, reason: string) => post<KillSwitch>("/api/control/kill-switch", { enabled, reason }),
  inject: (body: InjectRequest) => post<Record<string, unknown>>("/api/control/inject", body),
  scenarios: () => request<Scenario[]>("/api/control/scenarios"),
  cleanup: () => post<Record<string, unknown>>("/api/control/cleanup"),
  runnerStatus: () => request<RunnerStatus>("/api/control/runner-status"),
  budget: () => request<Record<string, unknown>>("/api/control/budget"),
  live: () => request<LiveState>("/api/control/live"),
  audit: (params: Record<string, string | undefined>) => request<Page<ActionAudit>>(`/api/control/audit?${qs(params)}`),
  approvals: (params: { status?: string; run_id?: string } = {}) => request<Approval[]>(`/api/control/approvals?${qs(params)}`),
  /** Open approvals: pending plus transient `deciding`, newest first. */
  openApprovals: async () => {
    const [pending, deciding] = await Promise.all([api.approvals({ status: "pending" }), api.approvals({ status: "deciding" })]);
    return [...pending, ...deciding].sort((a, b) => b.requested_at.localeCompare(a.requested_at));
  },
  approval: (id: number) => request<Approval>(`/api/control/approvals/${id}`),
  approve: (id: number, reason: string) => post<Approval>(`/api/control/approvals/${id}/approve`, { reason }),
  reject: (id: number, reason: string) => post<Approval>(`/api/control/approvals/${id}/reject`, { reason }),

  // versioned configs
  configVersions: (kind: ConfigKind) => request<ConfigVersion[]>(`/api/configs/${kind}`),
  saveConfig: (kind: ConfigKind, data: Record<string, unknown>, comment: string) => post<ConfigVersion>(`/api/configs/${kind}`, { data, comment }),
  activateConfig: (kind: ConfigKind, version: number) => post<ConfigVersion>(`/api/configs/${kind}/${version}/activate`),
  /** JSON schema of a kind, or null when the kind has none (404). */
  configSchema: async (kind: ConfigKind): Promise<JsonSchema | null> => {
    try {
      return await request<JsonSchema>(`/api/configs/${kind}/schema`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }
  },
  configSnapshot: () => request<Record<string, Record<string, unknown>>>("/api/configs/snapshot"),
};
