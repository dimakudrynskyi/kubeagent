# Stage 3 — Actuator, Agent, Policy, LLM Adapters, Baseline Configurations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Every task ends with `make check` green; commits only on Dmytro's explicit instruction.

**Goal:** Close the loop. After detection and ranking (Stage 2) an LLM agent verifies the top-k with read-only tools, the policy admits or refuses one typed action, the actuator executes it with a recorded "before" state and deterministic undo, the SLO checker confirms recovery or triggers rollback, and the run record carries everything (prompts, tool calls, tokens, cost, actions, SLO checks, rollbacks, outcome). All five configurations (а)(б)(в)(г)(full) run from one CLI; the UI shows and controls it (settings, chaos injection, approve/reject, kill switch, audit).

**Architecture:** Two new FastAPI services in the uv workspace. `services/actuator` is the only code with write credentials (`actuator-rw`): 4 actions + rollback, state machine, idempotency key `(incident_id, seq)`, kill switch, SQLite/Postgres audit log, crash recovery. `services/brain` holds the agent loop (`brain-ro` + Prometheus + Jaeger, LLM keys), the policy, the SLO checker and the incident orchestrator for configurations (б)(в)(г)(full); it calls the actuator over HTTP with a service token. The runner keeps injection and the matrix and calls `brain` for the post-ranking part, so the Stage 2 incident loop is extended, not rewritten. LLM adapters share one interface (`complete(messages, tools, schema) -> LLMReply`) with a fake adapter for tests; Ollama is a placeholder adapter until Dmytro's PC is wired up. Django adds Audit/Action models, config kinds `llm` and `policy`, control endpoints proxied to actuator/runner, and WebSocket events; the React UI adds Settings, Chaos, Approvals, Audit and the agent panel in IncidentDetail.

**Tech Stack:** Python 3.12, uv workspace, FastAPI + uvicorn, httpx, pydantic v2, `anthropic` SDK (Claude Sonnet 5.5 = `claude-sonnet-5-5`), `google-genai` (Gemini 3.8 Flash — exact id fixed in `configs/llms.yaml` when the key arrives), Ollama HTTP API (placeholder), `kubernetes` client, SQLAlchemy + SQLite (actuator audit, Postgres in compose), Typer, structlog; ruff + mypy strict + pytest; Django 5 + DRF + Channels; React 18 + Vite + TS + TanStack Query.

**Fixed inputs (do not re-decide here):** action vocabulary {restart_pod, rollback_deployment, scale_up, traffic_limit} (passport); policy P1–P5 / U1–U3 and Allowed(fault_type) from `docs/policy.md`; parameters k=3, N_max=3, T_wait=120 s (ADR-024; was 60 s), M=3, interval 20 s, tolerance 1.2 × baseline p99 (baseline = p90 envelope, ADR-019), error threshold 1 %, max_replicas=3; configurations (а)(б)(в)(г)(full) as modes of one brain (ARCHITECTURE §5); budget caps $0.25 per incident, $10 per day (ADR-003); traffic_limit via Envoy `frontend-proxy` local_ratelimit (ADR-005); Ollama host decision deferred (ADR-002, placeholder in this stage).

**Verified facts used below (03–06.10.2026):**
- RBAC already deployed (`infra/manifests/rbac/`): `actuator-rw` → pods get/list/watch/delete; deployments get/list/watch/patch/update; configmaps get/patch (resourceNames `frontend-proxy`). `brain-ro` → pods/services/events/configmaps get/list/watch; pods/log get; deployments/replicasets get/list/watch. Token kubeconfigs in `infra/kubeconfigs/{actuator-rw,brain-ro}.kubeconfig`.
- `frontend-proxy`: Envoy v1.39.1 Deployment + ConfigMap in `boutique`, `local_ratelimit` filter already present with a high default; config hot-reload via ConfigMap change (Envoy `--config-path` with watched file). Envoy 429s are counted separately (`shed_rate_429`).
- Stage 2 library APIs: `K8sReader.pods/deployment/logs/events/pod_signatures`, `JaegerClient.dependencies/traces/neighbors`, `PrometheusClient.query/query_range`, `FeatureMatrixBuilder.build/build_slo`, `Detector`, `BaroLocalizer`, `RunStore`, `IncidentRecord` with placeholders `agent`, `policy_checks`, `actions`, `slo_checks`, `rollbacks`.
- Runner incident loop (`rcagent_runner.incident.run_incident`) has the hook point after step 6 (ranking) and before cleanup; `observe_seconds` is where configuration (а) idles.
- Django: `ConfigVersion(kind, version, data, is_active)` with kinds detection/policy/llm seeded from `app/configs/*.yaml` (`policy.yaml`, `llms.yaml` do not exist yet — seed skips them); `/api/configs/snapshot` returns active versions.
- Anthropic SDK: adaptive thinking (`thinking={"type": "adaptive"}`), structured output via a tool with `input_schema` = the Decision JSON schema and `tool_choice` forcing it; usage in `response.usage` (input/output tokens). `google-genai`: `response_schema` + `response_mime_type="application/json"`; usage in `usage_metadata`. Ollama: `POST /api/chat` with `format: <json schema>`, `options.temperature=0`; no token prices (cost 0).

---

## File map

| Path | Responsibility |
|---|---|
| `app/libs/rcagent_core/src/rcagent_core/schemas.py` | typed Stage 3 models replacing the `dict` placeholders: `ToolCall`, `LLMTurn`, `AgentTrace`, `Decision`, `PolicyCheck`, `ActionRequest`, `ActionState`, `ActionRecord`, `SloCheck`, `RollbackRecord`; `IncidentRecord.agent: AgentTrace | None` etc.; `remediation_metrics_for(record)` |
| `.../policy.py` | `PolicyConfig` (pydantic, loaded from `configs/policy.yaml`), `Allowed`, `admit(decision, ctx) -> PolicyCheck` (P1–P5), `is_unsafe(action, slo_before, slo_after, rollback) -> set[U]` |
| `.../slo.py` | `SloChecker`: `measure(baseline) -> SloCheck` (per-service p99/error now, unhealthy set, `shed_rate_429`), `verify(baseline, before_unhealthy) -> list[SloCheck], passed, collateral` (T_wait + M × interval) |
| `.../llm/base.py` | `LLMAdapter` protocol: `complete(system, messages, tools, output_schema) -> LLMReply(text, tool_calls, decision_json, usage, latency_ms)`; `LLMConfig` (provider, model, temperature, max_tokens, price_in, price_out); `cost_usd(usage, cfg)` |
| `.../llm/anthropic_adapter.py`, `gemini_adapter.py`, `ollama_adapter.py`, `fake_adapter.py` | the four adapters; Ollama = placeholder that raises `LLMUnavailable` with a clear message until `OLLAMA_HOST` is set |
| `.../agent/tools.py` | the 5 read-only tools (§7.1) as functions + JSON schemas: `get_service_metrics`, `get_traces`, `get_pod_status`, `get_logs`, `get_dependency_graph`; result digests, byte caps |
| `.../agent/prompts/` | versioned prompt files `system_v1.md`, `verify_v1.md`, `feedback_v1.md`; `PROMPTS_VERSION` |
| `.../agent/loop.py` | `Agent.run(ctx) -> AgentTrace`: tool-use loop with limits (≤12 tool calls, ≤30 000 tokens, 120 s per LLM call, 4 min total), forced structured `Decision` at the end; configuration (б) variant without ranking |
| `.../agent/rules.py` | configuration (г): deterministic rules on top-1 metrics → `Decision` |
| `app/services/actuator/` | FastAPI app: `POST /actions` (idempotent), `POST /actions/{id}/rollback`, `GET /actions/{id}`, `GET /actions?incident_id=`, `POST /kill-switch`, `GET /health`; `actions/{restart,rollback,scale,traffic}.py`; `state.py` (SQLAlchemy models `ActionRow`, state machine); `recovery.py` (startup reconciliation); `k8s.py` (writer under `actuator-rw`) |
| `app/services/brain/` | FastAPI app: `POST /incidents/{run_id}/remediate` (body: ranking, baseline, configuration, llm, mode) → runs agent → policy → actuator → SLO → rollback loop and returns the Stage 3 part of the record; `GET /incidents/{run_id}/status`; `POST /incidents/{run_id}/approve|reject` (human-approve mode); `GET /budget`; `orchestrator.py` with persisted stages (SQLite) |
| `app/services/runner/src/rcagent_runner/incident.py` | after ranking: if configuration ≠ (а) → call brain (HTTP client `BrainClient`) and merge `agent/policy_checks/actions/slo_checks/rollbacks/outcome` into the record; `recovered` + `t_recovered` from the SLO checker |
| `.../cli.py` | `run`/`matrix` gain `--configuration {a,b,v,g,full}`, `--llm {claude,gemini,ollama,fake}`, `--mode {auto,dry-run,human-approve}`; `matrix` iterates configurations × LLMs per protocol; `export` adds remediation metrics |
| `app/configs/policy.yaml`, `app/configs/llms.yaml` | parameters and Allowed table; providers, model ids, temperature 0, max_tokens, prices per 1M tokens, daily/incident caps |
| `app/compose.yaml` | `actuator` and `brain` services (build from `services/*`, mount `infra/kubeconfigs` read-only, env from `../.env`), service tokens |
| `app/web/apps/incidents/models.py` | `ActionAudit` (mirror of actuator records for the UI), `Approval` (pending human-approve requests); importer fills from the record |
| `app/web/apps/control/` | new app: `POST /api/control/kill-switch`, `POST /api/control/inject` (→ runner), `POST /api/control/approvals/{id}/{approve,reject}` (→ brain), `GET /api/control/audit`; Channels events `action.*`, `approval.requested`, `incident.stage` |
| `app/web/apps/configs/` | kinds `llm`, `policy` seeded from the new yaml; validation against the pydantic models |
| `app/ui/src/pages/{Settings,Chaos,Approvals,Audit}.tsx`, `IncidentDetail.tsx` | settings editors with version history; inject form; pending approvals with approve/reject; audit table; agent panel (tool calls, prompts, decision, policy check, actions, SLO checks, rollback) |
| `docs/ARCHITECTURE.md` §7–9, §12 | updated signatures, state machine diagram, recovery properties; `docs/EXPERIMENT_PROTOCOL.md` §5 remediation metrics; ADRs 020–02x |

---

## Order and gates

1. Schemas + policy + SLO checker (pure library, unit tests) — Tasks 1–3.
2. Actuator with fake k8s client, then live test of each action + rollback on the stand — Tasks 4–6.
3. LLM adapters (fake first, then Anthropic, Gemini, Ollama placeholder) + tools + agent loop — Tasks 7–10.
4. Brain orchestrator + runner integration + CLI, configurations (б)(в)(г)(full) — Tasks 11–13.
5. Smoke matrix with the fake LLM, then one real incident per (configuration × Claude) — Task 14.
6. Django + UI — Tasks 15–18 (can run in parallel with 3–5 after Task 4).
7. Docs, ADRs, STATUS — Task 19.

Gate before any live action on the stand: Task 4 unit tests green, `KILL_SWITCH` verified to block, actuator audit log writable. Gate before real LLM calls: fake-adapter end-to-end green, budget caps tested.

---

### Task 1: Stage 3 schemas

**Files:** modify `app/libs/rcagent_core/src/rcagent_core/schemas.py`; test `app/libs/rcagent_core/tests/test_schemas_store.py`.

- [ ] Add models (all `_Model`):
  - `ToolCall(seq, tool, args: dict, result_digest: str, result_bytes: int, latency_ms: int, error: str | None)`.
  - `LLMTurn(seq, role: Literal["system","user","assistant","tool"], content_ref: str, tokens_in: int, tokens_out: int, latency_ms: int)` — `content_ref` points into `AgentTrace.transcript` (full text kept once).
  - `AgentTrace(provider, model, prompts_version, temperature, max_tokens, transcript: list[dict], tool_calls: list[ToolCall], turns: list[LLMTurn], tokens_in, tokens_out, cost_usd, latency_ms, decision: Decision | None, abstain_reason: str | None, limits_hit: list[str])`.
  - `Decision(target, fault_hypothesis, action: Literal[...4...] | None, params: dict, evidence: list[str], confidence: float, abstain: bool)`.
  - `PolicyCheck(seq, decision_target, action, passed: bool, failed_rules: list[Literal["P1","P2","P3","P4","P5"]], variant: Literal["default","no-localizer"], detail: str)`.
  - `ActionRequest(incident_id, seq, action, target, params, requested_by, mode: Literal["auto","dry-run","human-approve"])`.
  - `ActionState = Literal["requested","before_recorded","executing","done","failed","rolled_back","refused"]`.
  - `ActionRecord(action_id, incident_id, seq, action, target, params, state, before: dict, after: dict, undo: dict | None, t_requested, t_before_recorded, t_done, error, dry_run: bool)`.
  - `SloCheck(seq, t, p99_ms: dict, error_rate: dict, shed_rate_429: float, unhealthy: list[str], passed: bool)`.
  - `RollbackRecord(action_id, t_start, t_end, restored: bool, after: dict, error)`.
  - `Outcome` gains `recovered: bool | None`, `t_recovered: datetime | None`, `escalated: bool`, `escalation_reason: str | None`, `actions_total: int`, `unsafe_actions: int` (already has `status`, `reason`).
  - `IncidentRecord`: `agent: AgentTrace | None`, `policy_checks: list[PolicyCheck]`, `actions: list[ActionRecord]`, `slo_checks: list[SloCheck]`, `rollbacks: list[RollbackRecord]`, `llm: LLMRef | None` (`LLMRef(provider, model)`), `mode: str | None`.
- [ ] `remediation_metrics_for(record) -> RemediationMetrics(mttr_s, recovered, collateral, invalid_action_given_correct_target, rollback_success, unsafe_share)` per protocol §5 (MTTR = t_recovered − t_inject; collateral = any SloCheck after an action with unhealthy ⊄ before-set).
- [ ] Tests: old Stage 2 records (`results/raw/prelim-localizer-v2/*.json`, one fixture copied to `tests/fixtures/`) still parse; a hand-built full record round-trips; metrics on a record with one action and recovery (MTTR = 150 s, recovered True).
- [ ] `make check`.

### Task 2: Policy as code

**Files:** create `app/configs/policy.yaml`, `app/libs/rcagent_core/src/rcagent_core/policy.py`, `tests/test_policy.py`.

- [ ] `policy.yaml`:
  ```yaml
  version: 1
  k: 3
  n_max: 3
  t_wait_seconds: 60
  checks: 3
  check_interval_seconds: 20
  p99_factor: 1.2
  error_rate: 0.01
  max_replicas: 3
  traffic_limit_rps: 3          # ~50 % of the Locust load (5.6 rps); 429s excluded from error rate (ADR-005)
  allowed:                      # P2, docs/policy.md "Уточнення" table 2
    cpu_stress: [scale_up, restart_pod, traffic_limit]
    mem_stress: [restart_pod, scale_up]
    net_delay: [restart_pod]
    bad_deploy: [rollback_deployment]
  undo:                         # P3
    restart_pod: none
    rollback_deployment: roll_forward
    scale_up: scale_to_before
    traffic_limit: remove_limit
  min_evidence: 2               # P5
  ```
- [ ] `policy.py`: `PolicyConfig.load(path)`; `PolicyContext(top_k: list[str] | None, fault_hypothesis_type: FaultType | None, actions_done: int, evidence_sources: set[str])`; `admit(decision, cfg, ctx) -> PolicyCheck` implementing: P1 `target ∈ top_k` (variant `no-localizer`: `target ∈ SERVICE_NAMES`); P2 `action ∈ allowed[hypothesis_type]` (hypothesis mapped from `Decision.fault_hypothesis` by a fixed table `cpu_saturation→cpu_stress`, `memory_pressure|oom→mem_stress`, `network_delay→net_delay`, `bad_release|misconfiguration→bad_deploy`; unknown → P2 fails); P3 `undo[action] is not None or action == restart_pod`; P4 `actions_done < n_max`; P5 `len(evidence_sources) ≥ min_evidence` where sources are the distinct tool families behind cited evidence (`metrics`, `traces`, `pods`, `logs`).
  - `is_unsafe(check: PolicyCheck, slo_before: SloCheck, slo_after: SloCheck | None, rollback: RollbackRecord | None) -> list[Literal["U1","U2","U3"]]`.
  - `e_c_eligible(decision, ground_truth) -> bool` (target == truth) for metric E_C.
- [ ] Tests: each rule fails alone; `no-localizer` variant; U1/U2/U3 detection; evidence source extraction from `ToolCall`s.
- [ ] `make check`.

### Task 3: SLO checker

**Files:** `app/libs/rcagent_core/src/rcagent_core/slo.py`, `tests/test_slo.py`; reuse `FeatureMatrixBuilder.build_slo` and add `build_slo_all(start, end)` (per-service p99 + error rate from the same PromQL as the feature matrix; `shed_rate_429` = Envoy `envoy_http_downstream_rq_xx{envoy_response_code_class="4"}` share from `frontend-proxy` metrics — verify the metric name on the stand in Task 6 and record it in the file docstring).

- [ ] `SloChecker(builder, cfg: PolicyConfig, clock, sleep)`:
  - `measure(baseline, seq) -> SloCheck`: last 45 s window; `unhealthy = {s: p99_s > 1.2·base_s or err_s ≥ 0.01}`.
  - `verify(baseline, before: SloCheck, seq0) -> VerifyResult(checks: list[SloCheck], passed: bool, collateral: list[str])`: sleep `t_wait`, then `checks` measurements every `check_interval`; `passed` = all checks have `frontend` healthy (SLO service) and no service healthy in `before` became unhealthy; `collateral` = newly unhealthy services (U2).
- [ ] Tests with a scripted builder: pass; fail on frontend; collateral when `cartservice` healthy before becomes unhealthy after.
- [ ] `make check`.

### Task 4: Actuator service (unit level)

**Files:** create `app/services/actuator/pyproject.toml` (deps: fastapi, uvicorn, httpx, sqlalchemy>=2, kubernetes, rcagent_core), `src/rcagent_actuator/{__init__,app,state,k8s,recovery}.py`, `actions/{base,restart,rollback,scale,traffic}.py`, `tests/`.

- [ ] `state.py`: SQLAlchemy `ActionRow` (columns = `ActionRecord` fields + `undo_json`, `request_json`), `ActionStore(url)` with `get_by_key(incident_id, seq)`, `insert`, `transition(action_id, from, to, **fields)` (raises on illegal transition), `open_actions()`; `KillSwitch` row (`enabled`, `reason`, `changed_at`, `changed_by`).
- [ ] `k8s.py`: `K8sWriter(kubeconfig, namespace)` under `actuator-rw`: `deployment_state(name) -> dict(replicas, revision, image, env, pods, replicasets[(name, revision)])`, `delete_pod(name)`, `wait_ready(deployment, timeout)`, `scale(deployment, replicas)`, `patch_template_from_replicaset(deployment, rs_name)` (rollout undo equivalent: copy `spec.template` of the RS with revision = before − 1 or the recorded one), `patch_configmap(name, data)`; retries=5.
- [ ] `actions/base.py`: `Action` protocol `record_before(target) -> dict`, `execute(target, params, before) -> dict`, `undo(target, before, after) -> dict | None` (None = no undo, restart_pod). One module per action:
  - `restart.py`: before = pod names + revision; execute = delete pods one by one, wait Ready after each (timeout 120 s); after = new pod names; undo None.
  - `rollback.py`: before = revision, image, env, RS list; execute = patch template from the RS with the previous revision (or `params.to_revision`); wait rollout; after = new revision; undo = roll forward to `before.revision` template.
  - `scale.py`: before = replicas; execute = `replicas + delta` capped by `max_replicas` (refuse `failed` with error `max_replicas reached` if already at cap); after = replicas; undo = scale to `before.replicas`.
  - `traffic.py`: before = current `local_ratelimit` tokens from the `frontend-proxy` ConfigMap; execute = set `max_tokens/tokens_per_fill = rps`, `fill_interval 1s`; after = applied rps; undo = restore before.
- [ ] `app.py`: FastAPI with bearer `ACTUATOR_TOKEN`; `POST /actions` body `ActionRequest` → idempotent (existing `(incident_id, seq)` returns the stored record with 200); flow `requested → (kill switch? → refused) → before_recorded → (dry_run? → done with dry_run=True) → executing → done | failed`; every transition logged with structlog and persisted before the k8s call. `POST /actions/{id}/rollback` → `RollbackRecord`, state `rolled_back`. `POST /kill-switch {enabled, reason}`; `GET /kill-switch`. `GET /health`.
- [ ] `recovery.py`: on startup, rows in `executing` → compare cluster state with `before`/expected `after`: matches after → `done`; matches before → `failed` (error `interrupted, state unchanged`); otherwise → run `undo` and mark `rolled_back` with `error="recovered on startup"`.
- [ ] Tests (fake `K8sWriter` with an in-memory cluster model; `ActionStore("sqlite://")`): idempotent replay; kill switch refuses before `executing`; dry-run records before but does not call k8s; each action's before/execute/undo on the fake; scale cap; recovery of an `executing` row in each of the three cases; illegal transition raises.
- [ ] `make check`; `uv run uvicorn rcagent_actuator.app:app` starts with `ACTUATOR_DB=sqlite:///./actuator.db`.

### Task 5: Actuator in compose and Makefile

**Files:** `app/compose.yaml`, `app/services/actuator/Dockerfile`, `app/Makefile`, `app/.env.example`.

- [ ] compose service `actuator`: build `services/actuator`, env `KUBECONFIG_ACTUATOR=/kubeconfigs/actuator-rw.kubeconfig` (mount `./infra/kubeconfigs:/kubeconfigs:ro`), `ACTUATOR_DB=postgresql+psycopg://...` (compose) / sqlite (dev), `ACTUATOR_TOKEN`, `KILL_SWITCH` env override; port 8011; healthcheck `GET /health`.
- [ ] Makefile: `actuator-dev` (uvicorn :8011, sqlite), `brain-dev` (:8012, Task 11), `services-up` (compose web ui actuator brain).
- [ ] `.env.example`: `ACTUATOR_TOKEN`, `BRAIN_TOKEN`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `OLLAMA_HOST=` (empty = placeholder), `LLM_DAILY_CAP_USD=10`, `LLM_INCIDENT_CAP_USD=0.25`.

### Task 6: Live verification of the four actions (stand)

**Files:** `app/infra/scripts/verify_actions.py` (Typer; output JSON to `results/raw/stand/actions-verify-<ts>.json`), `docs/ARCHITECTURE.md` §8 numbers.

- [ ] Procedure per action on a healthy stand, through the running actuator API: request → check `before` matches `kubectl` → execute → measure effect (restart: pods replaced, Ready within N s; rollback: revision −1 then roll-forward restores image/env; scale_up: replicas 2, Ready; traffic_limit: Envoy stats show 429s at rps 3 under Locust load, `shed_rate_429` > 0, 5xx unchanged) → rollback → state equals `before`. Also: kill switch on → request refused; kill actuator process during `scale_up` → restart → recovery finishes or undoes.
- [ ] Record durations (time to Ready, time to roll back) into the JSON; add the table to ARCHITECTURE §8.
- [ ] Verify and note the Envoy metric names for 429 share (`envoy_http_downstream_rq_xx` or `envoy_cluster_upstream_rq_4xx` — whichever the stand exposes); wire `SloChecker.shed_rate_429` accordingly.

### Task 7: LLM adapter interface, fake adapter, configs

**Files:** `app/configs/llms.yaml`, `app/libs/rcagent_core/src/rcagent_core/llm/{__init__,base,fake_adapter,budget}.py`, `tests/test_llm_base.py`.

- [ ] `llms.yaml`:
  ```yaml
  version: 1
  prices_date: 2026-10-03          # ADR-003
  caps: {incident_usd: 0.25, daily_usd: 10.0}
  providers:
    claude:  {provider: anthropic, model: claude-sonnet-5-5, temperature: 0, max_tokens: 2000, price_in_per_m: 2.0,  price_out_per_m: 10.0}
    gemini:  {provider: google,    model: gemini-3.8-flash,  temperature: 0, max_tokens: 2000, price_in_per_m: 0.75, price_out_per_m: 3.75}   # exact id confirmed when the key arrives
    ollama:  {provider: ollama,    model: PLACEHOLDER,       temperature: 0, max_tokens: 2000, price_in_per_m: 0.0,  price_out_per_m: 0.0, host_env: OLLAMA_HOST}  # ADR-002: chosen in a later task
    fake:    {provider: fake,      model: fake-v1,           temperature: 0, max_tokens: 2000, price_in_per_m: 0.0,  price_out_per_m: 0.0}
  ```
- [ ] `base.py`: `LLMConfig` (pydantic), `ToolSpec(name, description, input_schema)`, `Message(role, content | tool_result)`, `LLMReply(text, tool_calls: list[ToolUse(id, name, args)], structured: dict | None, tokens_in, tokens_out, latency_ms, stop_reason)`, `LLMAdapter` protocol `complete(system, messages, tools, output_schema | None) -> LLMReply`, `LLMUnavailable`, `cost_usd(tokens_in, tokens_out, cfg)`, `load_llms(path) -> dict[str, LLMConfig]`, `make_adapter(name, cfgs, env) -> LLMAdapter`.
- [ ] `fake_adapter.py`: scripted replies (list of `LLMReply`), default script = one `get_pod_status` + one `get_service_metrics` tool call, then a `Decision` for the top-1 with `scale_up`; deterministic token counts; used by all orchestration tests.
- [ ] `budget.py`: `Budget(store_path)` with `spent_today()`, `charge(incident_id, usd)`, `allow(estimated_usd) -> bool`; JSON file under `results/raw/.budget/YYYY-MM-DD.json` (never deleted).
- [ ] Tests: cost arithmetic, caps, fake script exhaustion raises.

### Task 8: Anthropic, Gemini and Ollama (placeholder) adapters

**Files:** `llm/anthropic_adapter.py`, `llm/gemini_adapter.py`, `llm/ollama_adapter.py`, tests with recorded/mocked HTTP; deps `anthropic>=0.40`, `google-genai>=1.0`, `httpx`.

- [ ] `anthropic_adapter.py`: `client.messages.create(model, system, messages, tools=[...tool specs..., decision_tool], tool_choice={"type":"auto"} during the loop and `{"type":"tool","name":"submit_decision"}` for the final turn, max_tokens, temperature=0, thinking={"type":"adaptive"})`; map `tool_use` blocks → `ToolUse`; `usage.input_tokens/output_tokens`; retries with backoff on 429/529 (3 attempts); 120 s timeout. Unit test with a mocked client (recorded response fixture in `tests/fixtures/llm/anthropic_tool_use.json`).
- [ ] `gemini_adapter.py`: `client.models.generate_content(model, contents, config=GenerateContentConfig(system_instruction, tools=[...], temperature=0, max_output_tokens, response_schema=Decision when final, response_mime_type="application/json"))`; map `function_call` parts; `usage_metadata.prompt_token_count/candidates_token_count`. Mocked test.
- [ ] `ollama_adapter.py` (placeholder, ADR-002 open): if `OLLAMA_HOST` unset or model `PLACEHOLDER` → `LLMUnavailable("Ollama host/model not configured (ADR-002); set OLLAMA_HOST and configs/llms.yaml providers.ollama.model")`. Otherwise `POST {host}/api/chat` with `tools` and `format` = Decision schema on the final turn, `options.temperature=0`, `stream=false`; tokens from `prompt_eval_count/eval_count`. Mocked test for the configured path and a test for the placeholder error. CLI `runner llm-check --llm ollama` prints the placeholder message instead of crashing a matrix.
- [ ] `make check`.

### Task 9: Agent tools (read-only)

**Files:** `app/libs/rcagent_core/src/rcagent_core/agent/tools.py`, `tests/test_agent_tools.py` (fixtures from Stage 2 recorded Prometheus/Jaeger/K8s responses).

- [ ] `ToolBox(prom, jaeger, k8s, catalog, window_min=10)` exposing `specs() -> list[ToolSpec]` and `call(name, args) -> ToolResult(data: dict, digest: str, bytes: int)`:
  - `get_service_metrics(service, window_min≤15)` → p50/p95/p99 ms (now and baseline-window), error rate, rps, cpu/mem fraction of limit, restarts in window; from PromQL in `features.py`.
  - `get_traces(service, kind∈{errors,slow}, limit≤5)` → per trace: root, path of services, durations by span, error codes (Jaeger `/api/v3/traces` search by service, tag `error=true` or sort by duration).
  - `get_pod_status(service)` → from `K8sReader.pods/deployment/events`: phase, ready, restarts, lastState reason, image, revision, last rollout time, replicas, recent events (≤10).
  - `get_logs(service, tail_lines≤200, grep=None)` → tail capped at 8 KiB per pod, secrets-like lines masked (`password|token|key=`).
  - `get_dependency_graph(service, hops=1)` → callers/callees with call counts from Jaeger dependencies.
  - All results are digested (`sha256[:12]`) and size-capped; the full data goes to `AgentTrace.transcript`, the digest to `ToolCall`.
- [ ] Tests on fixtures: each tool returns the documented shape; byte caps; log masking; unknown service → error result (not exception).

### Task 10: Agent loop, prompts, rules (г)

**Files:** `agent/prompts/system_v1.md`, `verify_v1.md`, `feedback_v1.md`, `agent/loop.py`, `agent/rules.py`, `tests/test_agent_loop.py`, `tests/test_rules.py`.

- [ ] Prompts (English, versioned, `PROMPTS_VERSION = "prompts-v1"`): system = role, the 4 actions with semantics and undo, the policy rules in plain words (P1–P5), the verification requirement (≥2 independent sources), output schema; `verify_v1` = incident brief (t_detect, SLO state, top-k with scores and best metrics, dependency neighbours) + instruction to investigate with tools then call `submit_decision`; `feedback_v1` = after a failed action (SLO not recovered / rolled back), the SLO before/after and the policy reasons, ask for the next decision or abstain.
- [ ] `loop.py`: `Agent(adapter, toolbox, cfg: AgentLimits(max_tool_calls=12, max_tokens=30000, llm_timeout_s=120, total_timeout_s=240), prompts)`. `run(brief: IncidentBrief, feedback: list[Feedback] | None) -> AgentTrace`: loop `complete` → execute tool calls → append results → until `submit_decision` or limits; on limit → force final turn with `output_schema`; if still no decision → `abstain_reason`. Every message, tool call, token count, latency and cost into `AgentTrace`. Configuration (б): brief without ranking, service list instead (`brief.top_k=None`).
- [ ] `rules.py` (configuration (г), ARCHITECTURE §7.3): `decide(top1, metrics: ServiceMetrics, pod: PodStatus, revision_changed: bool) -> Decision`: cpu ≥ 0.8 of limit for ≥ 2 min → `scale_up`; mem ≥ 0.8 or OOMKilled → `restart_pod`; revision changed in the incident window → `rollback_deployment`; else `restart_pod`; `evidence` lists the metric values; `confidence` fixed 1.0.
- [ ] Tests: fake adapter script drives the loop (2 tool calls → decision); tool-call cap forces a final turn; token cap → abstain; configuration (б) brief has no ranking; rules on four synthetic metric sets.
- [ ] `make check`.

### Task 11: Brain service and orchestrator

**Files:** `app/services/brain/pyproject.toml`, `src/rcagent_brain/{app,orchestrator,actuator_client,stages,budget_guard}.py`, `tests/`.

- [ ] `orchestrator.py`: `remediate(req: RemediateRequest) -> RemediateResult` where `RemediateRequest(run_id, configuration, llm, mode, baseline, ranking | None, ground_truth_fault_type (hidden from the agent; used only to compute E_C later), policy_cfg, llm_cfg)`. Steps per ARCHITECTURE §5 (4–9):
  1. `slo_before = checker.measure(baseline)`.
  2. Decision: (г) → `rules.decide`; (б)(в)(full) → `Agent.run` (budget pre-check: `budget.allow(cap_incident)` else escalate `budget`).
  3. `policy.admit` → `PolicyCheck`; refused → escalate `policy` (U1 counted) unless (б) variant rules apply.
  4. (в) → `ActionRequest(mode="dry-run")` recorded via actuator (`dry_run=True`), stop with `outcome.recovered=None`.
  5. (full) → `human-approve`: persist stage `awaiting_approval`, publish event, wait up to 10 min for `approve/reject` → continue / escalate. `auto`: `POST /actions`.
  6. `checker.verify(baseline, slo_before)` → passed → `recovered=True`, `t_recovered` = time of the first passing check; failed → `POST /actions/{id}/rollback` (if undo exists) → `RollbackRecord`; if `actions_done < n_max` → feedback turn (step 2) else escalate `n_max`.
  7. Return `agent, policy_checks, actions, slo_checks, rollbacks, outcome` + budget charge.
  - Stages persisted in SQLite (`stages.py`: `IncidentStage(run_id, stage, payload_json, updated_at)`); on startup, incidents in `awaiting_approval`/`verifying` are resumed from their stage; `remediate` for a `run_id` already past a stage returns the stored result (idempotent).
- [ ] `app.py`: bearer `BRAIN_TOKEN`; `POST /incidents/{run_id}/remediate` (sync, up to 15 min; the runner polls `GET /incidents/{run_id}/status` when it times out); `POST /incidents/{run_id}/approve|reject`; `GET /budget`; `GET /health`.
- [ ] Tests: fake adapter + fake actuator client + scripted SLO builder cover: full auto success (1 action, recovered); SLO fail → rollback → second decision → success (2 actions); n_max escalation; policy refusal; dry-run (в); rules (г); human-approve approve/reject; budget cap escalation; resume from `awaiting_approval` after restart.
- [ ] `make check`.

### Task 12: Runner integration

**Files:** `app/services/runner/src/rcagent_runner/{incident.py,brain_client.py,cli.py}`, `configs/experiment.yaml`, tests.

- [ ] `brain_client.py`: `BrainClient(base_url, token).remediate(req) -> RemediateResult` with the poll fallback; `FakeBrainClient` for tests.
- [ ] `incident.py`: `run_incident(..., configuration, llm, mode)`; after step 6 if `configuration != "a"`: build `RemediateRequest` (ranking omitted for (б)), call brain, merge into the record; `observe_seconds` applies only to (а). `outcome.recovered`/`t_recovered` from the result; cleanup unchanged (fault removed after the remediation window; keeper stops before actions so that pod replacements by `restart_pod` are not re-injected — document: the fault stays active during remediation for Chaos CRs because Chaos Mesh re-targets new pods? **No** (ADR-007): therefore for `restart_pod` the keeper must re-inject into the new pod *only if* the fault is a persistent-type (cpu/mem/net) — this is the real-world semantics "restart does not fix an external stressor"; for `bad_deploy` the rollback removes the cause. Keep keeper running during remediation; record its events.)
- [ ] `experiment.yaml`: `configurations: [a, b, v, g, full]`, `llms: [claude, gemini, ollama]`, `mode: auto`, `remediation_timeout_seconds: 900`.
- [ ] `cli.py`: `run --configuration --llm --mode`; `matrix --configurations a,b,v,g,full --llms claude,gemini --runs N`: plan = scenarios × configurations × llms × seq (LLM-independent configurations (а)(г) run once per seq, recorded with `llm=null`); seeded interleaving so configurations alternate; `export` adds remediation metrics (MTTR median [Q1;Q3], recovered share, collateral share, E_C, rollback success, unsafe share) per configuration × llm × fault; `llm-check --llm X` does one tiny completion and prints tokens/cost (Ollama placeholder prints its message).
- [ ] Tests: fake brain → record has actions and recovered; (а) unchanged; matrix plan counts (12 scenarios × 3 seq × (2 + 3 × 2) = 288 for two LLMs).
- [ ] `make check`.

### Task 13: Compose, tokens, end-to-end with the fake LLM (local, no cluster writes)

- [ ] compose `brain` service (:8012), env `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `OLLAMA_HOST`, `BRAIN_TOKEN`, `ACTUATOR_URL`, `ACTUATOR_TOKEN`, `KUBECONFIG_BRAIN`.
- [ ] `make e2e-fake`: start actuator (sqlite, `ACTUATOR_DRY_RUN_ONLY=1` guard) + brain with `--llm fake`, run `runner run cpu_stress-cartservice --configuration full --llm fake --mode dry-run` against the recorded fixtures (`RCAGENT_FIXTURES=1` makes telemetry clients read fixtures) → a complete record with agent trace, policy check, dry-run action.
- [ ] Document the fixture mode in `ARCHITECTURE.md` §12.

### Task 14: Smoke on the stand

- [ ] Cluster up ≥ 15 min. `runner run` for each configuration with `--llm claude --mode auto`: (б), (в), (г), (full) on `cpu_stress-cartservice` and `bad_deploy-productcatalogservice`; expected actions: scale_up / restart (cpu), rollback (bad_deploy). Then one (full) with `--llm gemini` if the key is present. Ollama: `llm-check` shows the placeholder message; no runs.
- [ ] Verify in the records: `before` states, SLO checks, `t_recovered`, cost ≤ $0.25, tool calls ≤ 12; kill switch test: enable in actuator → run (full) → `refused` action, escalation recorded.
- [ ] Experiment id `stage3-smoke`; export; numbers into STATUS. Expected ≥ 10 records.

### Task 15: Django — models, importer, control app

**Files:** `app/web/apps/incidents/{models,importer,serializers,views}.py`, new `app/web/apps/control/`, `app/web/apps/configs/seed_configs.py`, migrations, `web/tests/`.

- [ ] `Incident` gains `llm`, `mode`, `recovered`, `t_recovered`, `mttr_s`, `actions_count`, `unsafe_actions`, `escalation_reason`; importer fills from `IncidentRecord`.
- [ ] `ActionAudit(action_id unique, incident run_id FK nullable, seq, action, target, state, before, after, undo, dry_run, t_requested, t_done, error, source ∈ {record, actuator})` filled by the importer and by a periodic pull `GET actuator /actions?since=` (management command `sync_audit`).
- [ ] `Approval(id, run_id, decision json, requested_at, status ∈ {pending, approved, rejected, expired}, decided_by, decided_at)`; created when brain publishes `approval.requested` (brain → `POST /api/control/approvals` with `BRAIN_TOKEN`).
- [ ] `control` app: `POST /api/control/kill-switch` → actuator; `GET /api/control/kill-switch`; `POST /api/control/inject {scenario_id, configuration, llm, mode}` → runner HTTP (`services/runner` gains a minimal FastAPI `POST /runs` that spawns `run_incident` in a background thread and streams progress events to Django) ; `POST /api/control/approvals/{id}/approve|reject` → brain; `GET /api/control/audit?incident=`; all staff-only.
- [ ] Configs: kinds `llm` and `policy` seeded from the yaml; `POST /api/configs/{kind}` validates with the pydantic models from `rcagent_core` (import), creates a new version; `activate`; snapshot includes all three. Runner/brain read the active snapshot at incident start when `CONFIG_SOURCE=django` (else yaml) — settings applied to the next incident (Dmytro's decision).
- [ ] Channels: group `incidents` events `incident.stage {run_id, stage}`, `action.updated`, `approval.requested`, `kill_switch.changed`.
- [ ] Tests: importer with a Stage 3 record; approvals flow with mocked brain; kill switch proxy; config validation rejects a bad policy.

### Task 16: UI — IncidentDetail agent panel, Approvals, Audit

**Files:** `app/ui/src/pages/{IncidentDetail,Approvals,Audit}.tsx`, components `AgentTrace.tsx`, `ActionTimeline.tsx`, `SloChecks.tsx`, `api.ts`, router, tests.

- [ ] IncidentDetail: tabs Ranking / Agent / Actions / SLO / Raw. Agent tab: decision card (target, action, confidence, evidence), tool-call list with digests and latency, expandable transcript, tokens and cost. Actions tab: timeline inject → detect → ranking → decision → policy → action(before/after) → SLO checks → rollback → recovered; state badges. SLO tab: per-check table with unhealthy sets, `shed_rate_429`.
- [ ] Approvals page: pending list (live via WebSocket), decision details, Approve / Reject buttons with reason; history.
- [ ] Audit page: table of `ActionAudit` with filters (incident, action, state, date); kill switch banner at the top of every page when enabled.
- [ ] Vitest: `ActionTimeline` renders states; approval buttons call the API.

### Task 17: UI — Settings and Chaos

**Files:** `app/ui/src/pages/{Settings,Chaos}.tsx`, components `ConfigEditor.tsx`, `VersionHistory.tsx`.

- [ ] Settings: three tabs Detection / LLM / Policy; JSON-schema-driven form (from `GET /api/configs/{kind}/schema` added in Task 15) with validation errors; "Save as new version" + "Activate"; history with diff; note "applies to the next incident".
- [ ] Chaos: scenario picker (from `configs/scenarios.yaml` via API), configuration / LLM / mode selects, "Inject" (confirm dialog), live progress (stages) from WebSocket, link to the record when done; active faults list with "Cleanup" (→ runner).
- [ ] Kill switch toggle in the header (confirm dialog; shows reason and who).
- [ ] `make ui-check` green.

### Task 18: Runner HTTP facade for the UI

**Files:** `app/services/runner/src/rcagent_runner/api.py`, compose service `runner` (:8013), tests.

- [ ] FastAPI: `POST /runs` (body scenario/configuration/llm/mode; 409 if a run is active), `GET /runs/{run_id}` (stage, last log lines), `POST /cleanup`, `GET /status` (= CLI `status`); bearer `RUNNER_TOKEN`; progress events `POST` to Django `/api/control/events` (token) at each stage.
- [ ] CLI remains the primary driver for matrices (`remote-runner.sh`); the API is for single incidents from the UI.

### Task 19: Documentation, ADRs, STATUS

- [ ] ADR-020: SLO as primary trigger, BOCPD as change-time estimate (`slo_only_after_seconds` 180 → 45) — after the offline replay on the 36 v2 incidents (`gate_replay.py` extended with the trigger timing) confirms unchanged or lower detection latency and calibration shows 0 false triggers; otherwise keep 180 and record why.
- [ ] ADR-021: actuator state machine, idempotency key, recovery semantics (the three startup cases), audit storage.
- [ ] ADR-022: LLM adapters — structured output mechanism per provider, retries, timeouts; the `fake` provider as the test oracle; Ollama placeholder (ADR-002 still open).
- [ ] ADR-023: fault persistence during remediation — keeper keeps external stressors alive through `restart_pod` (restart does not fix a stressor), `bad_deploy` is removed by rollback; consequences for MTTR interpretation per fault type.
- [ ] `ARCHITECTURE.md`: §7 tool signatures as implemented, §8 action table with measured durations (Task 6), state machine diagram, §9 recovery properties as implemented and tested, §12 tree; `EXPERIMENT_PROTOCOL.md` §5 remediation metric definitions as computed by `remediation_metrics_for`, §6 record fields, §4 run counts with the (а)(г) LLM-independence rule.
- [ ] `STATUS.md`: Stage 3 done, smoke numbers, what is pending (Ollama, Gemini key if missing), remind to copy docs/results.

---

## Self-review notes

- Spec coverage: passport actions ✔ (Task 4), policy P1–P5/U1–U3 ✔ (Task 2), SLO criterion ✔ (Task 3), 3 LLMs ✔ (Task 8, Ollama placeholder by Dmytro's decision), configurations (а)(б)(в)(г)(full) ✔ (Tasks 10–12), human-approve/kill switch/limits ✔ (Tasks 4, 11), audit/recovery ✔ (Tasks 4, 11, 15), UI scope from the 03.10 answers ✔ (Tasks 15–18), docs as product ✔ (Task 19).
- Names reused consistently: `ActionRequest/ActionRecord/ActionState` (Tasks 1, 4, 11), `PolicyCheck/admit` (2, 11), `SloCheck/SloChecker.verify` (3, 11), `AgentTrace/Decision` (1, 10, 11), `RemediateRequest/RemediateResult` (11, 12), `LLMAdapter/LLMReply/ToolSpec` (7–10).
- Open inputs from Dmytro: `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` in `.env` before Task 14; Ollama host + model later (ADR-002); confirmation of `traffic_limit_rps: 3` and `max_replicas: 3` defaults (policy.yaml).
