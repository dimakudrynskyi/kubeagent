# Stage 2 — Fault Injection, Detector and Localizer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Inject the four fault types with automatic ground truth, detect the incident from live metrics, rank root-cause candidates with BARO, persist a complete run record, and measure AC@1 / AC@3 / MRR — configuration (а) end to end. Plus the UI skeleton that reads those records.

**Architecture:** One uv workspace under `app/`. `libs/rcagent_core` holds everything reusable (schemas, telemetry clients, feature matrix, detector, localizer, metrics, run store). `services/runner` is a Typer CLI that drives a scenario: baseline → inject → detect → localize → record → cleanup. The detector/localizer live in the library so Stage 3's `brain` service wraps them without rewriting. Run records are JSON files in `results/raw/` (raw truth, never overwritten); Django imports them. Decisions agreed with Dmytro on 04.10.2026: BOCPD + SLO confirmation as the trigger; targets `productcatalogservice`, `cartservice`, `checkoutservice`; brain as library now; UI skeleton after the core; demo = fault → detection → ranking (agent action if Stage 3 is ahead).

**Tech Stack:** Python 3.12, uv workspace, pydantic v2 + pydantic-settings, `fse-baro==0.2.2`, pandas/numpy, `kubernetes` client, `requests`, Typer, structlog; ruff + mypy + pytest (unit with recorded fixtures; `live` marker for the real cluster). UI: Django 5 + DRF + Channels, PostgreSQL 16, Redis, React 18 + Vite + TypeScript, docker compose.

**Verified facts used below (03–04.10.2026):**
- spanmetrics in Prometheus: `traces_span_metrics_calls_total`, `traces_span_metrics_duration_milliseconds_{bucket,count,sum}`; labels `service_name`, `span_kind` (`SPAN_KIND_SERVER|CLIENT`), `span_name`, `status_code` (`STATUS_CODE_UNSET|OK|ERROR`), `rpc_method` (`hipstershop.CartService/GetCart`), `rpc_service` (set by Python/Node/C# SDKs, absent on Go client spans).
- cAdvisor: `container_cpu_usage_seconds_total{namespace="boutique",container="server",pod=...}`, `container_memory_working_set_bytes`; limits `kube_pod_container_resource_limits{resource="cpu"|"memory"}`.
- BARO API: `bocpd(df)` picks columns containing `latency` or `_error`, drops constants, min-max scales, runs multivariate BOCPD (hazard 50) and returns **row indices** of change points; `robust_scorer(df, anomalies=[idx])` splits normal=`head(idx)`, anomalous=rest, drops `time`, RobustScaler z-score max per column → ranked **column** names. Service rank = first occurrence of the service prefix. Column naming must follow RCAEval: `{service}_{metric}` with metrics `cpu`, `mem`, `latency-50`, `latency-90`, `error` (we add `latency-99`).
- Online Boutique v0.10.7 traces 7/12 services; the untraced ones get latency/error from callers' client spans (callee = `rpc_service` or `rpc_method` prefix, mapped `hipstershop.CartService → cartservice`); `redis-cart` only from cAdvisor.

---

## File map

| Path | Responsibility |
|---|---|
| `app/pyproject.toml` | uv workspace root: members `libs/*`, `services/*`; shared dev deps (pytest, ruff, mypy, types-*); ruff/mypy/pytest config |
| `app/libs/rcagent_core/pyproject.toml` | package `rcagent_core` |
| `app/libs/rcagent_core/src/rcagent_core/schemas.py` | Pydantic models: `FaultType`, `Configuration`, `Scenario`, `GroundTruth`, `Baseline`, `Detection`, `Ranking`, `RankedService`, `IncidentRecord` (schema_version 1), `Versions`, `Load` |
| `.../settings.py` | `Settings` (pydantic-settings, env prefix none): `PROMETHEUS_URL`, `JAEGER_URL`, `INGRESS_USER`, `INGRESS_PASSWORD`, `KUBECONFIG_RUNNER`, `KUBECONFIG_BRAIN`, `BOUTIQUE_NAMESPACE=boutique`, `RESULTS_DIR` |
| `.../catalog.py` | the 12 services: name, traced flag, grpc service name, deployment name, container name; `callee_to_service()` |
| `.../telemetry/prometheus.py` | `PrometheusClient` (basic auth, retries, timeouts): `query`, `query_range`; returns typed series |
| `.../telemetry/jaeger.py` | `JaegerClient`: `services()`, `dependencies(end, lookback)` → `DependencyGraph`, `traces(service, limit, error_only)` |
| `.../telemetry/k8s.py` | `K8sReader` (read-only): pods of a service, deployment revision/image/env, restarts & last termination reason, logs tail |
| `.../features.py` | PromQL builders for each feature; `FeatureMatrixBuilder.build(start, end, step) -> pandas.DataFrame` in RCAEval layout (`time` + `{service}_{metric}`); SLO series (`frontend` p99, 5xx rate) |
| `.../detector.py` | `ChangePointDetector` (BOCPD over sliding window) + `SloGate` (p99 > 1.2·base or err ≥ 1 % in 2 consecutive samples) + `Trigger` policy (`bocpd_and_slo` default, `bocpd_only`, `slo_only` fallback after 180 s) |
| `.../localizer.py` | `BaroLocalizer.rank(matrix, anomaly_index) -> Ranking` (column ranks → service ranks with scores) |
| `.../metrics.py` | `ac_at_k(records, k)`, `mrr(records)`, `summarize(records) -> dict` |
| `.../store.py` | `RunStore(results_dir)`: `new_run_id()`, `write(record)` (atomic, refuses to overwrite), `iter(experiment_id)` |
| `.../logging.py` | structlog JSON config |
| `app/services/runner/pyproject.toml` | package `rcagent_runner`, depends on `rcagent_core`, `typer` |
| `app/services/runner/src/rcagent_runner/faults/base.py` | `Fault` protocol: `inject() -> GroundTruth`, `is_active()`, `cleanup()`, `describe()` |
| `.../faults/stress.py` | `CpuStressFault`, `MemStressFault` → Chaos Mesh `StressChaos` bodies |
| `.../faults/network.py` | `NetDelayFault` → `NetworkChaos` body |
| `.../faults/deploy.py` | `BadDeployFault`: patch env on a Deployment, record previous revision, cleanup = restore env (rollback) |
| `.../chaos.py` | `ChaosClient` (CustomObjectsApi with runner-rw kubeconfig): create/get/delete/wait-injected |
| `.../k8s_rw.py` | `K8sWriter` for deploy faults (patch deployment env; wait rollout) |
| `.../baseline.py` | `measure_baseline(prom, minutes=5) -> Baseline` per service p99/err |
| `.../health.py` | `wait_healthy(prom, baseline, checks=3, interval=20, timeout=300)` |
| `.../scenarios.py` | load `configs/scenarios.yaml` → `list[Scenario]`; matrix expansion + seeded shuffle |
| `.../incident.py` | `run_incident(scenario, configuration=A) -> IncidentRecord` state machine |
| `.../cli.py` | Typer: `inject`, `cleanup`, `baseline`, `run`, `matrix`, `export`, `check-adr007`, `check-adr011`, `calibrate-detector` |
| `app/configs/scenarios.yaml` | 12 scenarios with parameters |
| `app/configs/detector.yaml` | window, step, hazard, SLO thresholds, trigger mode, timeouts |
| `app/configs/experiment.yaml` | `USERS`, `RATE`, baseline minutes, observe seconds, T_max |
| `app/tests/` (per package `tests/`) | unit tests + `fixtures/prometheus/*.json` recorded responses; `live` marker |
| `app/web/` | Django project `control` + apps `accounts`, `cluster`, `incidents`, `settings_app` (named `configs` in code), Channels ASGI |
| `app/ui/` | React + Vite + TS: Overview, Incidents list/detail |
| `app/compose.yaml` | postgres, redis, web, ui (runner/brain/actuator join in Stage 3) |

---

### Task 1: uv workspace, quality tooling, core package skeleton

**Files:** modify `app/pyproject.toml`; create `app/libs/rcagent_core/pyproject.toml`, `src/rcagent_core/__init__.py`, `logging.py`, `settings.py`, `tests/test_settings.py`; `app/Makefile` targets `lint`, `typecheck`, `test`, `test-live`.

- [ ] Root `pyproject.toml`: `[tool.uv.workspace] members = ["libs/*", "services/*"]`; `[tool.uv] dev-dependencies = ["pytest>=8", "pytest-cov", "ruff>=0.6", "mypy>=1.11", "types-PyYAML", "types-requests", "responses>=0.25"]`; ruff `line-length = 110`, `select = ["E","F","I","B","UP","N","S","PL"]` with `S101` ignored in tests; mypy `strict = true`, `ignore_missing_imports` for `baro`, `kubernetes`; pytest `markers = ["live: needs the real cluster"]`, `addopts = "-m 'not live'"`.
- [ ] `settings.py`: `class Settings(BaseSettings)` with fields above, `model_config = SettingsConfigDict(env_file="../.env", extra="ignore")`; property `prometheus_auth -> tuple[str,str] | None`.
- [ ] Test: `Settings(PROMETHEUS_URL="http://x", INGRESS_USER="u", INGRESS_PASSWORD="p").prometheus_auth == ("u","p")`.
- [ ] `uv sync`, `make lint typecheck test` green. Commit `chore: uv workspace with rcagent_core skeleton and quality tooling`.

### Task 2: Schemas and run store

**Files:** `schemas.py`, `store.py`, tests.

- [ ] `schemas.py` (all `BaseModel`, `frozen=False`, timestamps `datetime` UTC):
  - `FaultType = Literal["cpu_stress","mem_stress","net_delay","bad_deploy"]`; `Configuration = Literal["a","b","v","g","full"]`.
  - `Scenario(id, fault_type, target, params: dict)`; `GroundTruth(fault_type, target, t_inject, params, chaos_object: str|None, deployment_revision_before: int|None)`.
  - `Baseline(t_from, t_to, p99_ms: dict[str,float], error_rate: dict[str,float], rps: dict[str,float])`.
  - `Detection(t_detect, trigger: Literal["bocpd_and_slo","bocpd_only","slo_only","timeout"], bocpd_index: int|None, slo_breach_samples: int, latency_s: float)` where `latency_s = t_detect - t_inject`.
  - `RankedService(service, score, best_metric)`; `Ranking(method="baro", version, window_from, window_to, anomaly_index, ranks: list[RankedService], column_ranks: list[tuple[str,float]])`.
  - `IncidentRecord(schema_version=1, run_id, experiment_id, scenario, configuration, seed, versions: Versions, load: Load, baseline, ground_truth, detection, ranking, outcome: dict, cleanup: dict, notes: list[str])` — agent/actions/slo_checks/rollbacks fields present as `None`/empty lists already (Stage 3 fills them) so the schema does not change later.
  - `metrics_for(record) -> dict` : `rank_of_truth`, `ac1`, `ac3`, `rr`.
- [ ] `store.py`: `RunStore.write(record)` → `results/raw/<experiment_id>/<run_id>.json` via temp file + `os.replace`; raises `FileExistsError` if present; `run_id = f"{ts:%Y%m%dT%H%M%SZ}-{scenario.id}-{configuration}-{seq:02d}"`.
- [ ] Tests: round-trip JSON; overwrite refused; `metrics_for` on a hand-built record (truth at rank 2 → ac1 0, ac3 1, rr 0.5).
- [ ] Commit `feat(core): incident record schema and append-only run store`.

### Task 3: Prometheus client and feature matrix

**Files:** `telemetry/prometheus.py`, `catalog.py`, `features.py`, tests with fixtures.

- [ ] `catalog.py`: `SERVICES` tuple of `ServiceInfo(name, traced, grpc_service, container)`; `callee_to_service("hipstershop.CartService") == "cartservice"`; unknown → `None`.
- [ ] `PrometheusClient(base_url, auth, timeout=20, retries=3)`: `query_range(expr, start, end, step) -> list[Series]` (`Series(labels: dict, values: list[tuple[float,float]])`); `query(expr, t)`; maps HTTP/`status != success` to `PrometheusError`.
- [ ] `features.py` PromQL (window `[1m]`, step 15 s):
  - cpu: `sum by (pod)(rate(container_cpu_usage_seconds_total{namespace="boutique",container!="",container!="POD"}[1m])) / on(pod) group_left() sum by (pod)(kube_pod_container_resource_limits{namespace="boutique",resource="cpu"})` → pod→service by regex `^(.+)-[a-z0-9]+-[a-z0-9]+$`; several pods → mean.
  - mem: same with `container_memory_working_set_bytes` (bytes, as RCAEval).
  - server-side latency-50/90/99: `histogram_quantile(q, sum by (le, service_name)(rate(traces_span_metrics_duration_milliseconds_bucket{span_kind="SPAN_KIND_SERVER"}[1m])))`.
  - client-side (untraced callees): `histogram_quantile(q, sum by (le, rpc_service, rpc_method)(rate(...{span_kind="SPAN_KIND_CLIENT"}[1m])))` → callee via `rpc_service` or `rpc_method` prefix; used only for services without server-side series.
  - error: `sum by (service_name)(rate(calls_total{span_kind="SPAN_KIND_SERVER",status_code="STATUS_CODE_ERROR"}[1m])) / sum by (service_name)(rate(calls_total{span_kind="SPAN_KIND_SERVER"}[1m]))`, client-side analogue for untraced.
  - SLO series: frontend `latency-99` and error rate (same expressions, service `frontend`).
- [ ] `FeatureMatrixBuilder(prom).build(start, end, step=15) -> DataFrame`: columns `time` (epoch s, int) + `{service}_{metric}`; aligned to the step grid; NaN → ffill → 0; column order deterministic; `build_slo(start, end)`.
- [ ] Fixtures: `tests/fixtures/prometheus/` recorded once from the live cluster with `python -m rcagent_core.tools.record_fixtures` (documented); unit tests assert shape `(rows, 1 + 12*6)`, naming, pod→service mapping, callee mapping.
- [ ] Commit `feat(core): prometheus client and RCAEval-layout feature matrix`.

### Task 4: Jaeger and Kubernetes read clients

**Files:** `telemetry/jaeger.py`, `telemetry/k8s.py`, tests.

- [ ] `JaegerClient`: `services()` via `/api/v3/services`; `dependencies(end: datetime, lookback_s)` → `DependencyGraph(nodes, edges: list[Edge(parent, child, call_count)])`, `neighbors(service, hops=1)`; `traces(service, limit, error_only, lookback_s)` via `/api/v3/traces?query.service_name=...` (fallback `/api/traces` if 404) — returns compact `TraceSummary(trace_id, duration_ms, spans: [(service, operation, duration_ms, error)])`.
- [ ] `K8sReader(kubeconfig)`: `pods(service)` → phase, ready, restarts, last termination reason, image, node, start time; `deployment(service)` → replicas, ready, revision (annotation `deployment.kubernetes.io/revision`), image, env; `logs(service, tail=200)`.
- [ ] Tests with `responses` for Jaeger; k8s with a fake `CoreV1Api`/`AppsV1Api` stub.
- [ ] Commit `feat(core): jaeger and kubernetes read-only clients`.

### Task 5: Detector and localizer

**Files:** `detector.py`, `localizer.py`, `configs/detector.yaml`, tests.

- [ ] `configs/detector.yaml`: `window_minutes: 10`, `step_seconds: 15`, `poll_seconds: 15`, `trigger: bocpd_and_slo`, `slo: {p99_factor: 1.2, error_rate: 0.01, consecutive: 2}`, `recent_cp_seconds: 60`, `slo_only_after_seconds: 180`, `t_max_detect_seconds: 300`.
- [ ] `detector.py`:
  - `run_bocpd(matrix) -> list[int]` thin wrapper over `baro.anomaly_detection.bocpd` (strips `time`).
  - `SloGate.evaluate(slo_df, baseline) -> SloState(breached: bool, consecutive: int)`.
  - `Trigger.decide(now, cps, slo_state, elapsed) -> Detection | None` per `trigger` mode and `slo_only_after_seconds` fallback; returns `trigger` label and `bocpd_index` of the last change point.
  - `Detector.wait_for_incident(builder, baseline, t_start, deadline) -> Detection | None`: polls every `poll_seconds`, rebuilds the sliding matrix, applies the trigger.
- [ ] `localizer.py`: `BaroLocalizer.rank(matrix, anomaly_index) -> Ranking`: calls `robust_scorer(matrix, anomalies=[anomaly_index])`; recomputes per-column scores (robust_scorer returns names only) with the same RobustScaler logic to report `score`; service ranks = first occurrence of `col.rsplit("_",1)[0]`; services absent from columns appended with score 0.
- [ ] Tests: synthetic matrix (12 services × 6 metrics, 44 rows) with a step injected into `cartservice_latency-90` and `cartservice_cpu` at row 30 → `run_bocpd` finds a cp within ±2 rows; `rank(...).ranks[0].service == "cartservice"`; SLO gate on synthetic breach; trigger fallback after 180 s.
- [ ] Commit `feat(core): BOCPD+SLO detector and BARO localizer`.

### Task 6: Runner — faults, chaos client, baseline, health

**Files:** `services/runner/...` as in the file map; `configs/scenarios.yaml`, `configs/experiment.yaml`.

- [ ] `configs/scenarios.yaml`:
  ```yaml
  targets: [productcatalogservice, cartservice, checkoutservice]
  faults:
    cpu_stress:  {kind: StressChaos, stressors: {cpu: {workers: 1, load: 100}}, mode: one}
    mem_stress:  {kind: StressChaos, stressors: {memory: {workers: 1, size: "80%"}}, mode: one}
    net_delay:   {kind: NetworkChaos, action: delay, delay: {latency: "500ms", jitter: "100ms", correlation: "25"}, direction: to, mode: one}
    bad_deploy:
      productcatalogservice: {env: {EXTRA_LATENCY: "800ms"}}
      frontend:              {env: {PRODUCT_CATALOG_SERVICE_ADDR: "productcatalogservice-broken:3550"}}
      checkoutservice:       {env: {CART_SERVICE_ADDR: "cartservice-broken:7070"}}
  ```
  `bad_deploy` targets are its own three (frontend replaces cartservice as a target for this type).
- [ ] `faults/*.py`: pure builders `build_body(scenario) -> dict` (unit-tested against expected CR dicts) + `Fault` classes using `ChaosClient` / `K8sWriter`. `StressChaos` memory `size` as percentage is computed from the container limit read via `K8sReader` (Chaos Mesh wants absolute, e.g. `102MB`). Names `rc-<scenario>-<run_id>`, labels `rcagent/run_id`.
- [ ] `ChaosClient.wait_injected(name, timeout=60)` polls `status.conditions` for `AllInjected=True`; `cleanup()` deletes and waits for absence; `list_active()` for preflight.
- [ ] `BadDeployFault.inject()`: read deployment revision/env; patch env; wait rollout (new pods Ready) → `GroundTruth(deployment_revision_before=N)`; `cleanup()` restores the original env value (or removes the added key) and waits rollout.
- [ ] `baseline.py`: `measure_baseline(builder, minutes=5)` from the SLO/feature series: per-service median p99 and mean error rate; `health.py`: `wait_healthy(...)` = 3 consecutive 20 s checks with `frontend` p99 ≤ 1.2·base and err < 1 %.
- [ ] CLI: `runner inject <scenario_id>`, `runner cleanup [--all]`, `runner baseline`, `runner status`.
- [ ] Live test (manual, documented): inject each of the 4 types on `productcatalogservice`, observe Grafana, cleanup. Commit `feat(runner): fault injection with ground truth, baseline and health checks`.

### Task 7: ADR-007 and ADR-011 checks

**Files:** `cli.py` subcommands `check-adr007`, `check-adr011`; results `results/raw/stand/adr007-<ts>.json`, `adr011-<ts>.json`.

- [ ] `check-adr007`: baseline cpu of `cartservice`; inject `cpu_stress`; wait `AllInjected`; sample cpu 60 s; delete the target pod (admin kubeconfig, this is an experiment tool, not the actuator); wait new pod Ready; sample cpu 60 s; read `status.experiment.containerRecords` of the CR; cleanup. Record: `persisted_after_restart: bool`, cpu before/during/after. Decide ADR-007 with Dmytro from the result.
- [ ] `check-adr011`: for each of the 3 `bad_deploy` targets: inject, sample frontend p99 and 5xx for 120 s, check pods Ready, cleanup, verify recovery. Record whether SLO breached (the fault is usable) and whether readiness stayed true.
- [ ] Write findings into `docs/DECISIONS.md` (ADR-007 status, ADR-011 confirmation) and `docs/STATUS.md`. Commit `feat(runner): ADR-007/011 verification commands and results`.

### Task 8: Incident loop (configuration а) and matrix

**Files:** `incident.py`, `cli.py` (`run`, `matrix`, `export`), `metrics.py`, `analysis` export.

- [ ] `run_incident(scenario, configuration="a", experiment_id, seed, seq)`:
  1. preflight (`list_active()` empty, all `boutique` pods Ready, else abort with reason);
  2. `baseline` (reuse if measured < 15 min ago and healthy);
  3. `fault.inject()` → `GroundTruth`, `t_inject`;
  4. `Detector.wait_for_incident(...)` until `t_inject + t_max_detect` → `Detection | None`;
  5. if detected: build matrix `[t_detect − window; t_detect + 1 min]` (sleep until `t_detect + 60 s`), `BaroLocalizer.rank(...)`;
  6. configuration a: no action; hold `observe_seconds` (60) ;
  7. `fault.cleanup()`; `wait_healthy()`;
  8. assemble `IncidentRecord` (versions from `catalog`/`pyproject`, load from `configs/experiment.yaml`), `RunStore.write`.
  Every step logs structured events; any exception still writes a record with `outcome.status = "error"` and performs cleanup.
- [ ] `runner matrix --experiment prelim-localizer --configuration a --runs 3 --seed 42` → expands scenarios × runs, shuffles, runs sequentially, resumable (skips `run_id`s already on disk).
- [ ] `runner export --experiment prelim-localizer` → `results/aggregated/<experiment>.csv` (one row per run) + `<experiment>.md` (AC@1, AC@3, MRR overall and per fault type, detection latency median/IQR, n).
- [ ] Unit tests: `run_incident` with fake fault/detector/localizer objects (dependency injection) → record written, cleanup called on exception; `metrics.summarize` on 6 synthetic records.
- [ ] Live: `runner run cpu_stress-cartservice --configuration a` once; then `matrix --runs 3` (12 scenarios × 3 = 36 incidents, ≈ 3 h with the 10-minute window) → `results/aggregated/prelim-localizer.md`. Commit `feat(runner): configuration (a) incident loop, matrix and export` + `results: preliminary localizer metrics`.

### Task 9: Detector calibration

- [ ] `runner calibrate-detector --minutes 30`: run the detector against the healthy stand; count false triggers per mode; record `results/raw/stand/detector-calibration-<ts>.json`. If false positives > 0 in 30 min, raise `recent_cp_seconds`/`consecutive` in `configs/detector.yaml` and document in `EXPERIMENT_PROTOCOL.md`.

### Task 10: UI skeleton (control plane v0)

**Files:** `app/compose.yaml`, `app/web/**`, `app/ui/**`, `.env.example` additions (`POSTGRES_*`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`).

- [ ] `compose.yaml`: `postgres:16`, `redis:7`, `web` (Django, `uvicorn control.asgi:application`, mounts `../results` read-only, `../.env`), `ui` (Vite dev server in dev; static build later). Healthchecks; named volumes.
- [ ] Django project `control`: settings from env; apps:
  - `accounts`: single admin via `createsuperuser`; session auth for the SPA (`/api/auth/login`, `/api/auth/me`); service tokens (DRF `TokenAuthentication`) for runner/brain/actuator in Stage 3.
  - `incidents`: models `Incident` (mirrors `IncidentRecord` header fields + JSONField `record`), `Ranking` rows for querying; management command `import_runs --dir ../results/raw` (idempotent by `run_id`); DRF `GET /api/incidents?experiment=&fault_type=&configuration=`, `GET /api/incidents/<run_id>`; `GET /api/experiments` with aggregated metrics via `rcagent_core.metrics`.
  - `cluster`: `GET /api/cluster/overview` → nodes (viewer kubeconfig), per-service SLO (p99, err, rps now vs baseline) from Prometheus, dependency graph from Jaeger; cached 5 s.
  - `configs`: models `DetectionConfig`, `PolicyConfig`, `LLMConfig` with `version`, `is_active`, `created_at`; seeded from `app/configs/*.yaml` by `manage.py seed_configs`; `GET/POST /api/configs/<kind>`; snapshot helper `active_snapshot()` used by the runner in Stage 3.
  - Channels: ASGI app + `incidents` consumer broadcasting `incident.created` on import (polling fallback in UI).
- [ ] React: Vite + TS + Tailwind + shadcn/ui + TanStack Query + React Router; pages `Overview` (SLO table, node cards, dependency graph with React Flow), `Incidents` (table with filters), `IncidentDetail` (timeline: inject → detect → ranking; ranking bar chart; raw JSON viewer), `Login`.
- [ ] Tests: Django API tests (import + list + detail), Vitest for the ranking component.
- [ ] `docker compose up` locally; import the 36 runs; screenshots for the demo. Commit `feat(web,ui): control plane skeleton with incident import and cluster overview`.

### Task 11: Documentation and demo

- [ ] `docs/ARCHITECTURE.md`: §6 formats updated from `schemas.py`; §10 exact PromQL; new §14 "Детектор і локалізатор: параметри"; fix the diagram label (SG is open, not allowlist).
- [ ] `docs/EXPERIMENT_PROTOCOL.md`: §2 final fault parameters and ADR-011 results; §5 detection latency definition; §6 schema version 1 field list.
- [ ] `docs/STATUS.md`; `docs/DECISIONS.md` ADR-007 resolution, ADR-012 "detector trigger = BOCPD + SLO".
- [ ] Demo video script (`docs/demo/stage2-script.md`): terminal split: `runner run cpu_stress-cartservice`, Grafana panel, Jaeger dependency graph, ranking output, UI incident detail.

---

## Self-review

- Spec coverage: PLAN.md Stage 2 items 1–5 → Tasks 3–8, 11; UI (ADR-009) → Task 10; ADR-007/011 → Task 7; detector trigger decision → Task 5 + ADR-012; no-rework constraint → library-first design (Task 1–5) and schema with Stage-3 fields (Task 2).
- Placeholders: none; fixture recording tool is part of Task 3.
- Name consistency: `FeatureMatrixBuilder`, `Detector`, `BaroLocalizer`, `RunStore`, `IncidentRecord`, `ChaosClient`, `K8sReader`, `K8sWriter`, `run_incident` used identically across tasks.
