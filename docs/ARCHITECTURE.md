# Архітектура стенда та програмної реалізації методу

Версія: 0.2 (06.10.2026). Статус: Етапи 1–2 реалізовано і виміряно; Етап 3 (actuator, brain, агент, політика, адаптери LLM, конфігурації (б), (в), (г), control plane) реалізовано в коді, дії actuator перевірено на стенді 06.10.2026; наскрізні прогони Етапу 3 на стенді ще не виконано. Розділи 5–9 описують реалізацію (рішення — ADR-020…ADR-023).
Джерело вимог: `docs/00_паспорт_дисертації.md` (ред. 4), `CLAUDE.md`. Рішення з варіантами — у `docs/DECISIONS.md`.

Документ призначений для прямого використання в розділах 2.1, 2.4, 2.6 і 3.1 дисертації: схеми, визначення, таблиці можна брати як є.

---

## 1. Призначення і межі

Програмна реалізація замкненого контуру на Kubernetes-кластері:

```
детектор аномалій → структурований локалізатор (BARO) → ранжований top-k
→ LLM-агент верифікує кандидатів за даними живого кластера
→ ОДНА типізована дія з фіксованого словника
→ SLO-перевірка → автоматичний відкат при погіршенні → звіт
```

Поза межами: власний локалізатор, інші застосунки крім Online Boutique, маршрутизація/ансамблі LLM, fine-tuning, довільні shell-команди агента.

## 2. Топологія розгортання

Дві незалежні зони, з'єднані через HTTPS:

```
┌─────────────────────────── AWS EC2 (eu-north-1), VPC, Security Group: 22/6443/80/443 відкриті, захист ключами/токенами/basic auth (ADR-010) ───────────────────────────┐
│  node-1 (m7i-flex.large, 2 vCPU / 8 GiB) — k3s server            node-2 (m7i-flex.large, 2 vCPU / 8 GiB) — k3s agent │
│  ns observability: kube-prometheus-stack (Prometheus, Grafana,    ns boutique: Online Boutique v0.10.7 (12 Deployment) │
│    node-exporter, kube-state-metrics), OpenTelemetry Collector,     + loadgenerator (Locust, USERS фіксовано)          │
│    Jaeger v2 (in-memory, ліміт спанів)                              + frontend-proxy (Envoy, local_ratelimit)          │
│  ns chaos-mesh: Chaos Mesh v2.8.4 (controller, daemon на обох)    label role=workload; taint для стрес-ізоляції        │
│  ns rcagent: RBAC — 4 ServiceAccount/Role/RoleBinding, Secret-токени; Ingress (Traefik) + basic auth                   │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
                                   ▲  HTTPS: Kubernetes API (6443), Prometheus, Jaeger, frontend — через Ingress + basic auth
                                   │
┌────────────────────── ноутбук Дмитра (або згодом ВМ поруч із кластером): docker compose ──────────────────────────────┐
│  ui (React)  ⇄  web (Django + Channels)  ⇄  postgres, redis                                                           │
│                      │ REST                                                                                           │
│        ┌─────────────┼──────────────────┐                                                                              │
│      brain         actuator           runner        (FastAPI-мікросервіси, кожен зі своїм kubeconfig)                 │
│  kubeconfig       kubeconfig          kubeconfig                                                                      │
│  brain-ro         actuator-rw         runner-rw                                                                       │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
                                                      ▲ HTTP (LAN / Tailscale)
                                        ПК Дмитра: Ollama (RTX 5060 Ti 16 GB) — локальна LLM
                                        Інтернет: Anthropic API (Claude), Google API (Gemini)
```

Розміщення вузлів: node-1 — керування і спостережуваність; node-2 — лише робоче навантаження (`nodeSelector: role=workload`). Так CPU/memory-стрес у `boutique` не впливає на Prometheus і Jaeger, а виміри SLO лишаються чесними.

Сервіси поза кластером отримують доступ через окремі kubeconfig-файли з токенами ServiceAccount (RBAC §9). Той самий `compose.yaml` без змін запускається на ВМ поруч із кластером для багатогодинних прогонів (ADR-004).

## 3. Компоненти

| Компонент | Технологія | Права в кластері | Відповідальність |
|---|---|---|---|
| `ui` | React 19, Vite 8, TypeScript, TanStack Query, Tailwind 4 + shadcn/ui (Radix), Recharts, React Flow | — | SPA (темна тема за замовчуванням, з 12.10.2026): Now (живі прогони), Incidents (архів), Approvals, Overview, Chaos, Audit, Experiments, Cluster (моніторинг кластера, лише читання), Settings (Detection / LLM / Policy); маршрути і групи бокової панелі — §12.1 |
| `web` (+ `control-loop`) | Django 5, DRF, Channels (Redis), PostgreSQL 16 | `viewer` (get/list на pods, deployments, replicasets, services, events, nodes, chaos-mesh) | Control plane: версійовані конфіги (detection / policy / llm), імпорт записів прогонів, дзеркало аудиту дій (`ActionAudit`), запити підтвердження (`Approval`), огляд і знімок кластера (`/api/cluster/snapshot`, fixture-режим — ADR-028), живі прогони з подій стадій (`LiveRun`, `/api/control/live`), WebSocket-push подій; проксі kill switch до `actuator` (токен читання), approve/reject до `brain`, інжекція одного інциденту через `runner-api`. `control-loop` — періодична синхронізація аудиту і прострочення запитів підтвердження |
| `brain` | FastAPI; `rcagent_core.agent`, `rcagent_core.llm` (SDK `anthropic`, `google-genai`, Ollama HTTP), `rcagent_core.policy`, `rcagent_core.slo` | `brain-ro` (get/list/watch на pods, services, events, configmaps, deployments, replicasets; get `pods/log`) + Prometheus + Jaeger | Кроки 4–9 (§5): агент або правила (г) → політика → actuator → SLO-перевірка → відкат / наступний раунд / ескалація; стадії персистентні (§7.4). Ключі LLM. Працює як HTTP-сервіс або в процесі `runner` |
| `actuator` | FastAPI, `kubernetes` client, SQLAlchemy (SQLite / PostgreSQL) | `actuator-rw` (patch deployments, delete pods, patch ConfigMap `frontend-proxy-config` — лише ns `boutique`) | Єдиний виконавець дій агента: 4 типізовані дії + rollback, стан «до», машина станів, ідемпотентність, kill switch, аудит append-only, відновлення після падіння (§8, ADR-021) |
| `runner` (+ `runner-api`) | Typer CLI + FastAPI-фасад (:8013) | `runner-rw` (CRD Chaos Mesh, patch deployments для «помилкового деплою» й rollout restart, ConfigMap `frontend-proxy-config`) + `brain-ro` для інструментів агента в процесі | Кроки 0–3 і 10 (§5): базовий рівень, інжекція, keeper, детектор, локалізатор; виклик `brain`; cleanup (зокрема відкат залишених дій через actuator); запис прогону; матриця експериментів, експорт у `results/` |
| `postgres`, `redis` | — | — | Дані Django і actuator (окремі бази); channel layer |
| Стенд | k3s v1.37, Online Boutique v0.10.7, kube-prometheus-stack, OTel Collector (contrib), Jaeger v2.21, Chaos Mesh v2.8.4, Envoy | — | Об'єкт дослідження та джерела телеметрії |

Межа «read-only інструменти / дії» — мережева межа між `brain` і `actuator` з різними обліковими даними: дії агента виконує лише `actuator`. Інструменти агента використовують лише клієнти читання під `brain-ro`. Django не пише в Kubernetes: інжекція — через `runner`, дії — через `actuator`. Застереження: у режимі «brain у процесі runner» (типовий для CLI) ключі LLM і `runner-rw` знаходяться в одному процесі — межа коду та сама, межа облікових даних слабша (§9).

## 4. Схема контуру (розділ 2.1)

```mermaid
flowchart LR
  subgraph cluster[Кластер k3s]
    OB[Online Boutique\n+ Locust]
    OTEL[OTel Collector]
    PROM[(Prometheus)]
    JAEGER[(Jaeger)]
    CM[Chaos Mesh]
    ENVOY[frontend-proxy\nEnvoy]
    OB -- traces --> OTEL
    OTEL -- spanmetrics --> PROM
    OTEL -- OTLP --> JAEGER
    CM -- StressChaos / NetworkChaos --> OB
    ENVOY --> OB
  end
  subgraph runner[runner]
    BASE[0 Базовий рівень\np90, 5 хв]
    INJ[1 Інжекція\n+ keeper]
    DET[2 Детектор\nSLO-ворота + BOCPD]
    LOC[3 Локалізатор\nBARO RobustScorer]
    CLN[10 Cleanup\n+ запис прогону]
  end
  subgraph brain[brain]
    AG[4 Агент LLM\nабо правила г\nread-only tools]
    POL[5 Політика\nP1–P5]
    SLO[7 SLO-перевірка\nT_wait 120 с, далі кожні 20 с:\n3 успішні поспіль у вікні 240 с]
  end
  ACT[6 actuator\nrestart · rollback · scale_up · traffic_limit\nстан «до» · undo · audit · kill switch]
  WEB[web Django + UI\nконфіги · інциденти · approvals · audit]
  BASE --> INJ --> DET --> LOC --> AG --> POL --> ACT
  INJ --> CM
  PROM --> DET
  PROM --> LOC
  PROM & JAEGER & OB -. read-only .-> AG
  ACT --> OB
  ACT --> ENVOY
  ACT --> SLO
  SLO -- провал, відкат --> ACT
  SLO -- провал, фідбек --> AG
  SLO -- успіх / ескалація --> CLN
  CLN --> WEB
  brain -. події, approvals .-> WEB
```

Текстова версія для Word: `runner` вимірює базовий рівень (0), інжектує збій (1), детектор (2) за SLO-рядами з Prometheus фіксує t_detect, локалізатор (3) будує матрицю метрик по сервісах за вікно інциденту й повертає ранжування R; далі `runner` передає інцидент у `brain`. Агент (4) верифікує кандидатів top-k read-only інструментами і формує рішення (ціль, гіпотеза типу збою, дія); політика (5) перевіряє допустимість; actuator (6) записує стан «до», виконує дію і веде аудит; SLO-перевірка (7) підтверджує відновлення або ініціює відкат і наступний раунд рішення; після N_max дій — ескалація. `runner` прибирає збій і застосовані дії та пише запис прогону (10).

## 5. Потік даних одного інциденту (як реалізовано)

Кроки 0–3 і 10 виконує `runner` (`rcagent_runner.incident`), кроки 4–9 — оркестратор `brain` (`rcagent_brain.orchestrator`): у процесі `runner` (типово, `--brain inprocess`) або як HTTP-сервіс (`--brain http`, обов'язково для режиму `human-approve`).

| Крок | Хто | Вхід | Вихід | Фіксується в записі |
|---|---|---|---|---|
| 0 | runner | конфіг сценарію | перевірка цілісності стенда (у роботі на 06.10.2026); базовий рівень за 5 хв до інжекції (ADR-013, ADR-019; повторно використовується до 15 хв; вікно починається не раніше кінця попереднього cleanup + 30 с, округлено вгору до цілої секунди; p99 `frontend` бази ≤ min(2 × `baseline_p99_ms` останнього калібрування детектора; 200 мс), інакше повторне вимірювання — ADR-027); ревізії всіх Deployment безпосередньо перед інжекцією | `baseline`, `revisions_at_start` |
| 1 | runner | сценарій | Chaos Mesh CR (CPU/MEM/DELAY) або патч Deployment (BAD_DEPLOY); `t_inject`; старт `FaultKeeper` (ADR-007) | `ground_truth`, `fault_events` |
| 2 | runner / детектор | SLO-ряди `frontend` (p99, частка помилок, rate-вікно 2 хв), матриця ознак, такт 15 с | `Detection{t_detect, trigger, t_change_estimate}` або таймаут 300 с | `detection` |
| 3 | runner / локалізатор | очікування 60 с після t_detect; матриця ознак за [t_detect − 15 хв; t_detect + 60 с] | ранжування R = [(service, score)…] | `ranking` (повне) |
| — | runner | — | `keeper.freeze()` — збій прив'язано до наявних подів цілі (ADR-023); `RemediateRequest` у `brain` з `deadline_at = t_inject + 1800 с` (ADR-025) | `fault_events`, `timings` |
| 4 | brain | вимірювання SLO «до» (kind `before`), бриф (top-3, S(R), сусіди, ревізії) | `Decision` (раунд агента або правил) | `agent` (усі промпти, відповіді, виклики інструментів, токени, латентність, вартість) |
| 5 | brain / політика | `Decision`, цитовані виклики інструментів, `actions_done` | `PolicyCheck` (P1–P5); відмова → фідбек і новий раунд (б, повний) або ескалація `policy` | `policy_checks[]` |
| 5а | brain | лише `human-approve` | запит у Django, очікування вердикту ≤ 600 с | `notes` |
| 6 | brain → actuator | свіже вимірювання SLO «до» (kind `before`), `ActionRequest` | `ActionRecord` зі станом «до» | `actions[]`, `slo_checks[]` |
| 7 | brain / SLO | T_wait = 120 с (= rate-вікно 2 хв, ADR-024), потім вимірювання кожні 20 с, доки 3 поспіль не будуть успішні (`frontend` здоровий, немає регресу відносно «до»), не довше вікна 240 с після T_wait (≤ 13 вимірювань) і не після дедлайну (ADR-025) | `VerifyResult{passed, collateral, t_recovered, t_confirmed, timed_out}`; collateral — лише на серії вердикту | `slo_checks[]` (kind `verify`, `action_id`, `series`) |
| 8 | brain → actuator | провал перевірки, є undo → `POST /actions/{id}/rollback`; пауза 120 с (`rollback_settle_seconds` = T_wait); одне вимірювання (стає «до» наступної дії); якщо воно здорове (`passed`, без регресу відносно «до» проваленої дії) — повторна серійна перевірка БЕЗ нової дії (T_wait = 0, ADR-026): серію підтверджено → кінець, `recovered = true`, `recovered_after_rollback = true` | `RollbackRecord{restored, slo_restored}` | `rollbacks[]`, `actions[].unsafe`, `slo_checks[]` (kind `before`, без `action_id`) |
| 9 | brain | фідбек (стан дії, перевірки, відкат, останнє вимірювання SLO і повторна серія, якщо була) → новий раунд, поки `actions_done < N_max` і раундів < N_max + 2; інакше ескалація | `Outcome` | `outcome` (`recovered`, `t_recovered`, `t_confirmed`, `escalation_reason`) |
| 10 | runner | список дій інциденту з actuator | відкат дій, що лишилися застосованими (`scale_up`, `traffic_limit`, `rollback_deployment`, крім відкату цілі `bad_deploy`); зняття збою; rollout restart цілі після рестартів «на місці» (ADR-018); очікування здоров'я після settle rollout — 5 успішних перевірок `frontend` поспіль з інтервалом 20 с (`health.checks`, ADR-027; до нього 3) | `cleanup` (`undone_actions`), запис у `results/raw/<experiment_id>/<run_id>.json` |

Базові конфігурації — режими одного контуру (ADR-004):

| Конфігурація | Відмінність від повного методу (як реалізовано) |
|---|---|
| (а) локалізатор без агента | стоп після кроку 3; збій тримається ще `observe_seconds` = 60 с; `brain` не викликається, дій немає |
| (б) агент без локалізатора | крок 3 і очікування 60 с після детекції пропущено, ранжування не обчислюється; бриф без top-k, область інструментів — усі 11 сервісів застосунку; політика у варіанті `no-localizer` (P1: ціль ∈ сервісів застосунку) |
| (в) локалізатор + LLM-рекомендація без виконання | режим примусово `dry-run`: допущене рішення надсилається в actuator як dry-run (записується стан «до», `validate` виконується, у кластер нічого не пишеться); один раунд, без перевірки SLO і без фідбеку після відмови політики; `recovered = null` |
| (г) локалізатор + правила без LLM | замість агента — детерміновані правила на top-1 (§7.3), ті самі інструменти й політика; дія виконується, SLO-перевірка виконується як **вимірювання** (`recovered`, `t_recovered` для MTTR), але без відкату і без наступного раунду: одне рішення, одна дія (ескалація `not_recovered` / `action_failed`) |
| повний метод | усі кроки; режими `auto`, `human-approve`, `dry-run` |

## 6. Формати обміну (Pydantic-схеми в `app/libs/rcagent_core/src/rcagent_core/schemas.py`)

Значення в прикладах ілюстративні (не виміряні). Усі моделі забороняють невідомі поля (`extra = forbid`).

```jsonc
// Ranking — вихід локалізатора (Етап 2)
{ "method": "baro/scale-floor", "version": "fse-baro==0.2.2", "features": "features-v3",
  "window_from": "...", "window_to": "...", "anomaly_index": 60,
  "ranks": [ {"service": "cartservice", "score": 287.0, "best_metric": "cartservice_cpu"}, ... ],
  "column_ranks": [...], "column_ranks_baro": [...] }

// ToolCall — один виклик read-only інструмента; повний результат — в AgentTrace.transcript
{ "seq": 3, "tool": "get_pod_status", "args": {"service": "cartservice"},
  "result_digest": "3f9a0c1b2d4e", "result_bytes": 2310, "latency_ms": 420, "error": null }

// Decision — структурований вихід агента (схема decision_output_schema() передається моделі)
{ "target": "cartservice", "fault_hypothesis": "cpu_saturation",   // мітка з FAULT_HYPOTHESES або ""
  "action": "scale_up",                                             // один із 4 або null
  "params": {"delta": 1, "rps": null, "to_revision": null},         // ActionParams; null = типове actuator
  "evidence": ["#1 cpu_fraction_of_limit.now 0.97", "#3 pod ready, 0 restarts, revision unchanged"],
  "confidence": 0.8, "abstain": false }

// PolicyCheck — вердикт політики на одне рішення
{ "seq": 1, "decision_target": "cartservice", "action": "scale_up", "passed": true,
  "failed_rules": [], "variant": "default",                         // "no-localizer" у (б)
  "evidence_sources": ["metrics", "pods"], "detail": "admitted" }

// ActionRequest → actuator; (incident_id, seq) — ключ ідемпотентності
{ "incident_id": "<run_id>", "seq": 1, "action": "scale_up", "target": "cartservice",
  "params": {"delta": 1}, "requested_by": "brain", "mode": "auto" }   // auto | dry-run

// ActionRecord ← actuator (аудит)
{ "action_id": "8974d1d9...", "incident_id": "<run_id>", "seq": 1, "action": "scale_up",
  "target": "cartservice", "params": {"delta": 1}, "state": "done",
  "before": {"replicas": 1, "ready_replicas": 1}, "after": {"replicas": 2, "ready_replicas": 2},
  "undo": {"op": "scale_to_before", "replicas": 1},
  "t_requested": "...", "t_before_recorded": "...", "t_done": "...", "error": null,
  "dry_run": false, "policy_check_seq": 1, "unsafe": [] }            // unsafe ⊆ {U1, U2, U3}

// SloCheck — одне вимірювання SLO всіх сервісів
{ "seq": 2, "t": "...", "kind": "verify", "action_id": "8974d1d9...",
  "p99_ms": {"frontend": 31.0, "cartservice": 6.2, ...}, "error_rate": {"frontend": 0.0, ...},
  "calls": {"frontend": 672.0, "checkoutservice": 20.0, ...},     // викликів за rate-вікно 2 хв (ADR-027)
  "shed_rate_429": 0.0, "unhealthy": [], "no_data": ["redis-cart"],
  "insufficient_data": ["checkoutservice", "paymentservice"], "passed": true }

// RollbackRecord — відкат дії після проваленої перевірки
{ "action_id": "...", "t_start": "...", "t_end": "...", "restored": true, "slo_restored": true,
  "after": {...}, "error": null }

// Outcome — підсумок прогону
{ "status": "completed", "recovered": true, "t_recovered": "...", "t_confirmed": "...", "escalated": false,
  "reason": null, "escalation_reason": null, "actions_total": 1, "unsafe_actions": 0 }
```

Визначення полів, від яких залежать метрики:

- `Decision.evidence` — короткі висновки, кожен цитує виклики інструментів токеном `#<seq>`; P5 рахує лише цитовані успішні виклики. Нецитований висновок нічого не дає. Рішення без утримання мусить мати `target`, `fault_hypothesis` і `action` (перевіряється моделлю).
- `PolicyCheck.evidence_sources` — множина сімейств джерел за цитованими викликами: `metrics` (`get_service_metrics`), `traces` (`get_traces`, `get_dependency_graph` — граф будується з трас, тож не є незалежним джерелом), `pods` (`get_pod_status`), `logs` (`get_logs`).
- `ActionRecord.policy_check_seq` — `seq` перевірки політики, що допустила дію; `ActionRecord.unsafe` — критерії U1–U3 дії (`rcagent_core.policy.is_unsafe`), заповнює `brain` після перевірки/відкату.
- `SloCheck.t` — **кінець вікна вимірювання Δ**: мітка вимірювання SLO — кінець його інтервалу. Кожне значення ряду вже є швидкістю за rate-вікно 2 хв (`[t − 2 хв; t]`), береться останній відлік із вікна запиту 45 с (45 с лише перекривають пропущений scrape). T_wait = 120 с дорівнює rate-вікну (ADR-024), тож перше вимірювання перевірки містить лише трафік після завершення дії. `kind`: `before` — вимірювання безпосередньо перед дією (еталонна множина нездорових для U2), `verify` — перевірки після дії, пов'язані з нею `action_id`. Сервіс нездоровий, якщо (p99 > 1,2 × його базовий p99 і p99 − базовий p99 > 10 мс — абсолютна підлога проти джитера сервісів із p99 ≈ 1–5 мс, ADR-025) або частка помилок ≥ 1 %. Рідкі сервіси (ADR-027): сервіс, крім `frontend`, оцінюється лише за ≥ 60 викликів у rate-вікні (`calls` — швидкість викликів × 120 с з тих самих спанів, що й p99 та частка помилок; `PolicyConfig.min_calls_per_window`); менше — він у `insufficient_data` і не є ні нездоровим, ні регресом; за ≥ 60 викликів критерій помилок додатково вимагає ≥ 3 невдалих викликів (частка × `calls`, `min_failed_calls`). `frontend` оцінюється завжди: p99 ≤ max(1,2 × база; база + 10 мс) і частка помилок < 1 %. У записах до ADR-027 `calls` і `insufficient_data` порожні (усі сервіси оцінено без мінімуму). `series` (лише `verify`, ADR-025) — вимірювання належить серії, за якою винесено вердикт перевірки (успішна серія з 3 поспіль або, при провалі, останні 3 вимірювання); перехідний хвіст до неї — `series = false`, для U2 не рахується; у записах до ADR-025 — `true` для всіх. `passed` — `frontend` здоровий. `no_data` — сервіси без відліків у вікні (не вважаються нездоровими, крім `frontend`: «немає даних» від `frontend` не може означати відновлення). `shed_rate_429 = null` — частку 429 не виміряно (не плутати з 0).
- `regressed(before, after)` (U2, побічна шкода) = (`after.unhealthy` ∪ (`after.no_data` ∩ спостережені в `before`)) − (`before.unhealthy` ∪ `before.no_data` ∪ `before.insufficient_data`): сервіс, уже нездоровий, не спостережуваний або не оцінений через замало викликів до дії (ADR-027), побічною шкодою не є; спостережуваний і здоровий до дії, що «замовк» після, — є; сервіс із замало викликів після дії не оцінюється (не входить в `after.unhealthy`).
- `RollbackRecord.restored` — вердикт actuator: стан кластера збігається із записаним «до» (за дайджестом шаблону, кількістю реплік, значенням ліміту). `slo_restored` — вердикт `brain`: після відкату й паузи 120 с жоден сервіс, здоровий і спостережуваний безпосередньо перед відкоченою дією, не нездоровий (`not regressed(before, after)`); `null` — не виміряно (відкат після дедлайну). `succeeded` = `slo_restored`, якщо виміряно, інакше `restored`; саме воно визначає U3 і успішність відкату.
- `Outcome.status`: `completed` — результат методу (зокрема ескалації `abstain`, `policy`, `n_max`, `max_rounds`, `rejected`, `approval_timeout`, `action_failed`, `not_recovered`, `timeout`); `aborted` — не результат, матриця зупиняється (`kill_switch`, `budget` за добовим лімітом; `budget` за лімітом на інцидент — `completed`, ADR-022); `error` — не результат (інфраструктура: `llm_unavailable`, `llm_error`, `agent_error`, `before_unavailable`, `actuator_refused`, `actuator_unavailable`, `rollback_failed` при недоступному actuator / 5xx під час відкату, `stale_resume`, `approval_unavailable`, `error`). `rollback_failed` зі статусом `completed` — відкат виконано (actuator відповів 2xx), але `restored = false`: дія позначається U3, `brain` більше не діє, прогін оцінюється (результат методу). У метриках оцінюються лише `completed`. `recovered = null` — відновлення не визначене (конфігурація (а), dry-run, `aborted`/`error`). `t_recovered` — `t` першого вимірювання успішної серії перевірки (MTTR), `t_confirmed` — `t` останнього (3-го) вимірювання серії, момент підтвердження (ADR-025; у записах до нього — `null`). `recovered_after_rollback` (ADR-026; типово `false`) — відновлення підтверджено серією, виміряною після відкату проваленої дії (або після проваленої перевірки дії без undo) без нової дії; тоді `t_recovered` / `t_confirmed` — з цієї серії, а прогін не зараховується до «відновлено дійсною дією». `actions_total` / `unsafe_actions` — дії в станах `done`, `failed`, `rolled_back` і з них небезпечні.
- `AgentTrace`: `provider`, `model`, `prompts_version`, `temperature` (`null` = типове провайдера), `max_tokens`, `transcript` (кожне повідомлення один раз, з токенами, латентністю, `stop_reason`, сирою відповіддю, вартістю), `tool_calls`, `turns`, `tokens_in` (некешований вхід), `tokens_cache_write`, `tokens_cache_read` (ADR-022), `tokens_out`, `cost_usd`, `latency_ms`, `decisions[]` і `abstain_reasons[]` (по одному на раунд), `limits_hit` (`tool_calls`, `tokens`, `timeout`, `budget`). У (г) `provider = "rules"`, токенів і вартості немає.

Повний запис інциденту (`IncidentRecord`) об'єднує всі перелічені об'єкти плюс `llm` (`{provider, model}`), `mode`, `revisions_at_start`, `timings`, `fault_events`, `config_snapshot` (детектор, експеримент, політика, LLM, параметри `brain` і правил на момент старту) і `versions`. Поля — `docs/EXPERIMENT_PROTOCOL.md` §6.

## 7. Агент, інструменти, правила, оркестратор

### 7.1 Read-only інструменти агента (`rcagent_core.agent.tools`, сигнатури — для розділу 2.4)

| Інструмент | Джерело | Аргументи (межі) | Повертає (агреговано, не сирі ряди) |
|---|---|---|---|
| `get_service_metrics` | Prometheus | `service`, `window_min` 1–15 (типово 10) | p50/p95/p99 латентності, мс: «зараз» (rate-вікно 2 хв) і min/медіана/max за вікно; частка помилок; RPS; CPU і пам'ять як частка ліміту (найгарячіший под і по подах); рестарти за вікно; для трасованих gRPC-сервісів — латентність і помилки очима викликачів (`latency_ms_seen_by_callers`); значення на верхній межі гістограми 10 000 мс позначаються `saturated` («≥ 10 с») |
| `get_traces` | Jaeger | `service`, `kind` ∈ {errors, slow}, `limit` 1–5 (типово 3) | з 20 найсвіжіших трас за вікно: root, шлях сервісів, тривалість, до 12 найдовших спанів, до 5 помилок на трасу; для нетрасованих сервісів — траси викликачів (`frontend`, `checkoutservice`) з викликами до них |
| `get_pod_status` | Kubernetes API | `service` | Deployment: бажані/готові репліки, ревізія, образ, ліміти, час останнього rollout; по подах: фаза, ready, рестарти, причина останнього завершення (OOMKilled, Error), образ, вузол, час старту; до 10 останніх подій Warning |
| `get_logs` | Kubernetes API `pods/log` | `service`, `tail_lines` 1–200 (типово 100), `grep` (підрядок ≤ 200 символів) | хвіст логів по подах, ≤ 8 КіБ на под, рядки ≤ 1000 символів, секрети замасковано |
| `get_dependency_graph` | Jaeger `/api/dependencies` + клієнтські spanmetrics | `service`, `hops` = 1 | викликачі й викликані з кількістю викликів; ребра до нетрасованих сервісів — з клієнтських spanmetrics викликачів; статичне ребро `cartservice → redis-cart` (кількість невідома) |

Контракт `ToolBox.call`: ніколи не кидає виняток — невідомий інструмент, невалідні аргументи, сервіс поза областю дослідження або збій бекенду повертають результат з `error`. Результат — рівно один JSON-об'єкт, обмежений 6 144 байтами (до 07.10.2026 — 12 288; ADR-022) (списки скорочуються, довгі тексти обрізаються, ставиться `truncated: true`), з дайджестом sha256 (перші 12 hex-символів).

Область дослідження S(R) = TopK ∪ N(TopK): кандидати top-k (k = 3) плюс їхні сусіди на відстані 1 (і викликачі, і викликані) в графі залежностей, побудованому з ребер Jaeger, ребер клієнтських spanmetrics до нетрасованих сервісів (`cartservice`, `shippingservice`, `adservice`) і статичного ребра `cartservice → redis-cart`; обмежена 11 сервісами застосунку (без `loadgenerator`). Обмеження діє на рівні інструмента: виклик для сервісу поза S(R) повертає помилку з переліком дозволених. У конфігурації (б) S(R) = усі 11 сервісів.

Гігієна щодо ін'єкцій у промпт: текст, що походить із застосунку чи кластера (логи, імена спанів, повідомлення статусів і подій, образи, імена подів і сервісів), з'являється лише як рядкові значення під фіксованими ключами (`UNTRUSTED_KEYS`: `error`, `log`, `message`, `reason`, `last_terminated_reason`, `object`, `operation`, `root_operation`, `image`, `name`, `pod`, `node`, `service`, `root_service`, `path`, `trace_id`, `code`), кожне з маскуванням секретів і обмеженням довжини (напр. `message` ≤ 300, `error` ≤ 500 символів). Маскування навмисно надлишкове: значення будь-якого ключа, що містить `password`, `token`, `secret`, `api_key`, `private_key`, `authorization`, `cookie`, `session`, а також `Bearer …`, JWT і `user:pass@` в URL, замінюються на `***`. Системний промпт прямо каже, що результати інструментів — недовірені дані, не інструкції; результат передається моделі лише як результат інструмента `{"seq", "tool", "result"}`.

Ліміти агента (`AgentLimits`, ADR-022): ≤ 12 викликів інструментів на інцидент (усі раунди разом); ≤ 120 000 сумарних токенів на інцидент; 240 с на раунд рішення («м'який» ліміт, перевіряється між викликами); 120 с на одну спробу виклику LLM (повтори однакові для всіх провайдерів: перевантаження 503 / 529 — до 6 спроб з паузами 2–30 с, ≤ 60 с; інші тимчасові помилки — 3 спроби, 1 с і 2 с; ADR-022, уточнення 07.10.2026); бюджет $0,25 на інцидент і $10 на добу. Досягнення ліміту зупиняє дослідження і примушує фінальний структурований хід на зібраних свідченнях (код у `limits_hit`); таке рішення все одно проходить політику.

### 7.2 Протокол верифікації

Агент отримує бриф (`verify_v3`: момент і тригер детекції, SLO-стан до дій, кандидати top-3 з оцінками, S(R), сусіди кандидатів, кількість виконаних дій) і досліджує інструментами. Коли модель відповідає без виклику інструмента, вона отримує «Submit your decision now.» і фінальний виклик зі схемою `Decision`. Вимога P5 у реалізації: цитовані (`#<seq>`) успішні виклики мають покривати **≥ 2 різні сімейства джерел, серед яких обов'язково `metrics`** (тобто метрики + траси, або метрики + стан подів, або метрики + логи). Якщо жоден кандидат не підтверджено — `abstain: true` → ескалація `abstain: <причина>`. Після провалу дії модель отримує фідбек (`feedback_v3`: дія, стан, перевірки SLO, відкат або вердикт політики, скільки дій лишилося, а також — з `prompts-v3`, ADR-026 — **останнє вимірювання SLO** перед наступним рішенням (p99 `frontend` проти межі, частка помилок, нездорові сервіси, час) поруч із вимірюванням «до» дії і стан інциденту, виведений із нього: «The latest SLO measurement, at <t>, shows the SLO is healthy/violated»; якщо після відкату вимірювання було здорове, а повторна серія не підтвердилась, — це сказано явно, з її вимірюваннями) у **тій самій** розмові: попередні результати лишаються цитованими за `#<seq>`; повторювати ту саму дію на тій самій цілі заборонено інструкцією.

Промпти — пакетні дані `app/libs/rcagent_core/src/rcagent_core/agent/prompts/` (`system_v3.md`, `verify_v3.md`, `feedback_v3.md` + короткі службові повідомлення в `__init__.py`), версія `prompts-v3` (`AgentTrace.prompts_version`; ADR-026: системний промпт v2 + опис повторної перевірки після відкату + «To finish, reply with text only — there is no submit or answer tool; only the listed tools exist.», фідбек звітує останнє вимірювання, закриття фідбеку без «submit»; `prompts-v2` — ADR-025: перевірка серією і підлога p99; файли `*_v1.md`, `*_v2.md` збережено для записів, зроблених до відповідних ADR, і рендеряться як раніше), підстановка параметрів політики (k, N_max, Allowed, undo, max_replicas, T_wait тощо) з `PolicyConfig`, суворо (відсутнє значення — помилка). Системний промпт однаковий у всіх викликах усіх інцидентів з тією самою конфігурацією; текст промптів — для додатка В.

### 7.3 Конфігурація (г): правила без LLM (`rcagent_core.agent.rules`, версія `rules-v1`)

Кожен раунд робить два read-only виклики на поточному кандидаті через той самий набір інструментів, що й агент, і цитує їх у `evidence`, тож P5 перевіряється так само (`metrics` + `pods`): `get_service_metrics(service, window_min=1)` і `get_pod_status(service)`. Правила для top-1, перше спрацювання виграє:

| Порядок | Умова | Дія | Гіпотеза |
|---|---|---|---|
| 1 | ревізія Deployment ≠ `revisions_at_start[service]` (знімок ревізій усіх Deployment перед інжекцією; запасний варіант без знімка — час останнього rollout ≥ t_detect − 300 с − 5 с) | `rollback_deployment` | `bad_release` |
| 2 | будь-який под із `last_terminated_reason = OOMKilled` або пам'ять «зараз» ≥ 0,8 ліміту | `restart_pod` | `oom` / `memory_pressure` |
| 3 | CPU ≥ 0,8 ліміту, утримується ≥ 2 хв: мінімум 15-секундних відліків 1-хвилинної швидкості за останню хвилину ≥ 0,8 (вікна швидкостей разом покривають ≈ 2 хв) | `scale_up` (`delta` = 1) | `cpu_saturation` |
| 4 | інакше | `restart_pod` | `network_delay` (з чотирьох типів лише затримка не змінює CPU, пам'ять і Deployment) |

Порядок обґрунтовано: rollout — найконкретніше спостереження і може маскуватися симптомами нижче; OOM перед CPU, бо OOM-рестарти підіймають і CPU. `confidence` = 1,0; токенів і вартості немає. Невдалий виклик інструмента лишає вхід невідомим (правило не спрацьовує, P5 відхиляє рішення). Модуль підтримує наступні раунди (кандидати рангу 2, 3), але оркестратор у (г) виконує одне рішення без відкату й без фідбеку (§5).

### 7.4 Оркестратор `brain` (`rcagent_brain.orchestrator`)

Стадії інциденту персистуються в БД стадій (SQLite; `incident_stage`, один рядок на прогін) при кожному переході — до побічного ефекту наступної стадії:

```mermaid
stateDiagram-v2
  [*] --> slo_before
  slo_before --> deciding: вимірювання «до», бриф
  deciding --> policy: Decision
  policy --> deciding: відмова, фідбек (б, повний)
  policy --> awaiting_approval: human-approve
  policy --> acting: auto / dry-run
  awaiting_approval --> acting: approved
  acting --> verifying: done
  acting --> rollback: failed
  acting --> done: dry-run
  verifying --> done: серія 3 поспіль у вікні 240 с
  verifying --> rollback: вікно вичерпано або дедлайн (б, повний)
  rollback --> deciding: фідбек, actions_done < N_max
  rollback --> done: здорове вимірювання після відкату + серія 3 поспіль без нової дії (ADR-026)
  done --> [*]
```

Будь-яка стадія може завершитися ескалацією (стадія `done` з `outcome.escalated = true`):

| Код ескалації | Коли | `Outcome.status` |
|---|---|---|
| `abstain: <причина>` | модель або правила утрималися, або немає валідного структурованого рішення | completed |
| `policy` | відмова політики без права на новий раунд ((в), (г), або вичерпано дії/раунди) | completed |
| `n_max` | провал після N_max = 3 виконаних дій | completed |
| `max_rounds` | вичерпано N_max + 2 раундів рішення (відмови політики споживають раунд, не дію) | completed |
| `rejected`, `approval_timeout` | оператор відхилив / вердикт не надійшов за 600 с | completed |
| `action_failed`, `not_recovered` | лише (г): дія `failed` / перевірку не пройдено | completed |
| `timeout` | дедлайн min(`deadline_at` = `t_inject` + 1800 с, старт + 1800 с) = `t_inject` + 1800 с; перевірка зупиняє опитування на дедлайні — серія, не підтверджена до нього, цензурується (ADR-025) | completed |
| `budget` (ліміт на інцидент) | вичерпано бюджет LLM інциденту ($0,25): агент утримується з причиною `budget (incident cap)` — обмеження методу (ADR-022, 07.10.2026) | completed |
| `rollback_failed` (відкат 2xx, `restored = false`) | відкат проваленої дії виконано, але стан «до» не відновлено: `RollbackRecord` записано без SLO-вимірювання (`succeeded = false`), дія — U3, подальших дій немає | completed |
| `kill_switch`, `budget` (добовий ліміт) | actuator відмовив через kill switch / вичерпано добовий бюджет LLM (`budget (daily cap)`) | aborted |
| `llm_unavailable`, `llm_error`, `agent_error`, `before_unavailable`, `actuator_refused`, `actuator_unavailable`, `rollback_failed` (actuator недоступний / 5xx / 409 під час відкату), `approval_unavailable`, `error` | інфраструктурні причини | error |
| `stale_resume` | `brain` відновлює прогін пізніше ніж `deadline_at` + 600 с (`STALE_RESUME_GRACE_SECONDS`): прогін покидається до виконання будь-якої стадії — без відкату (actuator не дає змоги звірити поточний стан кластера зі станом «після» дії), без нових дій і вимірювань; застосовані дії лишаються для cleanup runner | error |

Відновлення після перезапуску `brain` (`remediate` для завершеного прогону повертає збережений результат; незавершений — продовжує зі збереженої стадії; HTTP-сервіс підхоплює всі свої відкриті прогони при старті, власник `http`; runner у процесі — лише свої, власник `inprocess:<pid>`):

| Стадія на момент падіння | Що відбувається після перезапуску |
|---|---|
| `slo_before` | вимірювання повторюється |
| `deciding` | перерваний раунд виконується заново з останнього збереженого сліду (`AgentSession.from_trace`); виклики LLM перерваного раунду втрачено зі сліду, але списано в журналі бюджету |
| `policy` | перевірка повторюється (чиста функція збереженого рішення) |
| `awaiting_approval` | очікування продовжується на залишок TTL; запит у Django надсилається повторно лише якщо його не було підтверджено |
| `acting` | той самий `(incident_id, seq)` надсилається повторно — actuator повертає збережений запис (без повторного виконання) або завершує дію після власного відновлення |
| `verifying` | перевірка повторюється від початку (її вимірювання не персистувались; вікно зсувається) |
| `rollback` | відкат надсилається повторно (ідемпотентно), пауза, вимірювання і повторна серія (ADR-026) повторюються |

Контракт підтвердження людиною (режим `human-approve`, лише через HTTP-сервіс `brain`):

1. `brain` → Django `POST /api/control/approvals` `{run_id, decision_seq, decision, policy_check}` (Bearer `BRAIN_TOKEN`) → 201 (створено, `status: pending`, `expires_at`), 200 (той самий `(run_id, decision_seq)` — безпечний повтор), 409 (у прогону вже є інший відкритий запит). `decision_seq` — номер раунду рішення.
2. Оператор (staff) у UI → Django: атомарне «захоплення» `pending → deciding` (лише якщо не прострочено), потім Django → `brain` `POST /incidents/{run_id}/approve|reject` `{decided_by, reason, decision_seq, approval_id}` (тайм-аут 15 с). `brain` зберігає вердикт ідемпотентно за `(run_id, decision_seq)` (таблиця `approval_verdict`, лише вставка: перший вердикт виграє) і будить робочий потік; дія виконується асинхронно.
3. Відповідь `brain` 2xx → `approved`/`rejected`; 409 з `awaiting: false` (вже не чекає) → `expired`; інші збої → назад у `pending` (оператор може повторити до TTL).
4. TTL — 600 с з обох боків (`APPROVAL_TTL_SECONDS` у Django, `approval_ttl_seconds` у `brain`), обидва обмежені дедлайном інциденту. Прострочення в Django знімає процес `control-loop` (і ліниво при читанні).

Події стадій (`slo_before`, `deciding`, `policy`, `acting`, `verifying`, `rollback`, …) `brain` і `runner` надсилають у Django `POST /api/control/events` за принципом best effort (тайм-аут 2 с, без буферизації): втрачена подія впливає лише на живе відображення, запис прогону повний незалежно від Django.

### 7.5 Послідовність одного інциденту повного методу (режим `auto`)

```mermaid
sequenceDiagram
  autonumber
  participant R as runner
  participant S as Стенд (Chaos Mesh, Deployment)
  participant P as Prometheus / Jaeger / K8s API
  participant B as brain
  participant L as LLM
  participant A as actuator
  participant W as web (Django)
  R->>P: базовий рівень 5 хв, ревізії Deployment
  R->>S: інжекція збою, старт keeper
  loop кожні 15 с до спрацювання (≤ 300 с)
    R->>P: SLO-ряди frontend і матриця ознак
  end
  R->>R: t_detect, очікування 60 с, ранжування BARO
  R->>S: keeper.freeze() (збій прив'язано до наявних подів)
  R->>B: RemediateRequest (ранжування, база, детекція, deadline_at)
  B->>P: SloCheck kind before
  B->>L: системний промпт, бриф, специфікації інструментів
  loop поки модель викликає інструменти (≤ 12 на інцидент)
    L-->>B: tool_use
    B->>P: read-only інструмент у межах S(R)
    B->>L: результат інструмента з seq
  end
  B->>L: фінальний хід зі схемою Decision
  L-->>B: Decision з цитатами seq
  B->>B: політика P1–P5, PolicyCheck
  B->>P: свіже SloCheck kind before
  B->>A: POST /actions (incident_id, seq)
  A->>S: запис стану до, дія, очікування Ready
  A-->>B: ActionRecord done
  B->>B: T_wait 120 с
  loop кожні 20 с, доки 3 успішні поспіль, не довше 240 с і не після дедлайну
    B->>P: SloCheck kind verify
  end
  alt серію знайдено
    B-->>R: RemediateResult, recovered true, t_recovered, t_confirmed
  else провал і є undo
    B->>A: POST /actions/{id}/rollback
    A-->>B: RollbackRecord restored
    B->>P: пауза 120 с, SloCheck kind before наступної дії
    B->>L: фідбек, наступний раунд (поки дій менше N_max)
  end
  B--)W: події стадій (best effort)
  R->>A: GET /actions?incident_id, відкат залишених дій
  R->>S: зняття збою, rollout restart за потреби, перевірка здоров'я
  R->>R: запис results/raw/experiment/run_id.json
```

## 8. Шар дій (actuator)

| Дія | Реалізація | Стан «до» | Відкат (оператор P3) |
|---|---|---|---|
| `restart_pod` | видалення подів Deployment по одному з очікуванням Ready (≤ 120 с на под); kill switch перевіряється між подами | `pods`, `revision`, `replicas` | немає (`none`: ідемпотентна, рахується в N_max); `POST …/rollback` → HTTP 409 |
| `rollback_deployment` | шаблон Deployment ← шаблон ReplicaSet попередньої ревізії (`params.to_revision`, інакше найбільша ревізія, менша за поточну; еквівалент `kubectl rollout undo`); очікування rollout ≤ 300 с | `revision`, `template_hash`, `template_digest`, `images`, `env`, `replicaset` (поточний), `replicasets` | `roll_forward`: те саме до ReplicaSet, записаного в «до» |
| `scale_up` | патч `spec.replicas` += `delta` (типово 1), стеля `max_replicas` = 3 (`validate`: при `replicas ≥ 3` дія `failed` без запису); очікування ≤ 180 с, доки Ready не стануть **додані** поди — ≥ `desired − before.replicas` живих подів, яких не було в «before» (ADR-026; готовність усього Deployment не вимагається: старий под у CrashLoopBackOff, ADR-023, дію не провалює) | `replicas`, `ready_replicas`, `pods` | `scale_to_before`: `replicas = before.replicas`, очікування Ready Deployment |
| `traffic_limit` | лише ціль `frontend`. Envoy `frontend-proxy` перед `frontend` (фільтр `local_ratelimit`): патч ключа `rate_limit_rps` ConfigMap `frontend-proxy-config` + rollout restart Deployment `frontend-proxy` з очікуванням Ready (≤ 120 с). Hot-reload немає: контейнер підставляє значення (env із `configMapKeyRef`) у статичний `envoy.yaml` лише під час старту. Типове `rps` = 3 (`policy.yaml`); 100000 = «без обмеження» | `rate_limit_rps`, `proxy_restarted_at`, `proxy_pods` | `remove_limit`: відновити записане значення + rollout restart |

Відповіді 429 від `frontend-proxy` не є помилками 5xx для SLO; облікуються окремо як `shed_rate_429` (ADR-005). Джерело — статистика Envoy (admin-порт 9901, `/stats/prometheus`, PodMonitor `frontend-proxy`): частка `envoy_http_local_rate_limit_rate_limited` серед усіх запитів `envoy_http_downstream_rq_xx{envoy_http_conn_manager_prefix="frontend"}` (запит будує `rcagent_core.features.shed_rate_429_query(window)`). Admin-порт не автентифікований, тому він не публікується через Service/Ingress, а NetworkPolicy `frontend-proxy` пропускає на 9901 лише поди Prometheus (namespace `observability`, `app.kubernetes.io/name=prometheus`). Readiness-проба проксі — TCP на 8080: HTTP-проба проходила б через обмежувач, отримувала 429 і виводила под з балансування (див. нижче).

**Перевірка на стенді (06.10.2026).** Скрипт `app/infra/scripts/verify_actions.py` звертається лише до API actuator (`make actuator-dev`, ServiceAccount `actuator-rw`), а стан «до»/«після» звіряє з kubectl (admin-kubeconfig, лише читання) і Prometheus. Сирі дані: `results/raw/stand/actions-verify-20261006T141759Z.json` (усі кроки), `actions-verify-20261006T142238Z.json` (повтор `traffic_limit` після виправлення readiness-проби) і `actions-verify-20261006T143558Z.json` (`traffic_limit` лише під навантаженням Locust після перемикання Locust на `frontend-proxy`). Один прогін на крок; фонове навантаження — Locust (20 користувачів); у перших двох прогонах `traffic_limit` — синтетичне навантаження 8 запитів/с на `/_healthz` через Ingress `shop` протягом 60 с.

| Крок | Ціль | Стан «до» = kubectl | Дія: час до Ready, с | Відкат: час, с | Стан після відкату = «до» | Примітки |
|---|---|---|---|---|---|---|
| `restart_pod` | `cartservice` (1 репліка) | так | 22,3 | — (відкату немає, HTTP 409) | — | под замінено, ревізія без змін |
| `rollback_deployment` | `productcatalogservice` | так (ревізія, образ, env, дайджест шаблону) | 11,6 | 3,2 (roll-forward) | так (образ, env, дайджест шаблону) | ревізія 21 → 22 (RS ревізії 20 повторно прийнято) → 23 після roll-forward |
| `scale_up` | `cartservice` | так | 22,4 (1 → 2 репліки, обидві Ready) | 3,1 (2 → 1) | так | — |
| `traffic_limit` (rps 3), лише Locust через проксі | `frontend` → `frontend-proxy` | так | 7,5 | 7,5 | так (`rate_limit_rps` = 100000, env проксі = 100000) | за 120 с: 574 запити на проксі (≈ 4,8 запиту/с), 235 відхилено → частка 429 = 0,41 (`shed_rate_429_query`); 5xx проксі = 0; помилкових спанів `frontend` = 0 |
| `traffic_limit` (rps 3), синтетичне 8 запитів/с | те саме | так | 7,3 | 7,6 | так | частка 429 = 0,621 на боці клієнта, 0,625 за `shed_rate_429_query`; 5xx = 0; пропущено 182 запити з 480 (≈ 3 запити/с) |
| `traffic_limit`, перший прогін (HTTP readiness-проба) | те саме | так | 13,7 | 13,8 | так | 429 = 0,515, але **503 = 0,169**: проба отримувала 429, под 5 разів із 30 спостережень був NotReady, Traefik відповідав 503 усім. Виправлено TCP-пробою |
| Kill switch | `scale_up cartservice` | — | — | — | — | `refused`, помилка `kill_switch: …`, стан «до» не записано, кластер без змін |
| Падіння actuator | `scale_up cartservice` | — | SIGKILL через 0,5 с у стані `executing` (патч replicas = 2 уже прийнято) | 3,1 | так | після перезапуску (старт 2,1 с) відновлення: кластер у цільовому стані → `done`; далі відкат через API |

Неочікувані на стенді речі, яких не було у фейковій моделі: (1) генератор навантаження Locust звертався до `frontend:80` напряму, тож `traffic_limit` його не обмежував; з 06.10.2026 Locust (і його init-перевірка) йде через `frontend-proxy:80` (ADR-005, уточнення); (2) після рестарту лишаються поди у фазі `Completed`/`Failed` — actuator їх не рахує (`finished`); (3) под, створений одразу після оновлення ConfigMap, може змонтувати застарілий вміст тому (kubelet-кеш) — `envoy.yaml` після `kubectl apply` потребував ще одного рестарту; значення ліміту з env (`configMapKeyRef`) у прогонах було актуальним (перевірено `printenv RATE_LIMIT_RPS` у новому поді).

Машина станів дії (ADR-021):

```mermaid
stateDiagram-v2
  [*] --> requested
  requested --> refused: kill switch або стан «до» недоступний
  requested --> before_recorded: стан «до» записано
  before_recorded --> failed: validate, kill switch, відновлення
  before_recorded --> done: dry-run
  before_recorded --> executing: перед першим записом у кластер
  executing --> done: запис прийнято, Ready
  executing --> failed: помилка або kill switch між подами
  executing --> rolled_back: відновлення після падіння
  done --> rolled_back: відкат
  failed --> rolled_back: відкат, якщо є undo
  refused --> [*]
  rolled_back --> [*]
```

Термінальні для клієнта стани: `done`, `failed`, `refused`, `rolled_back` (з `done` і `failed` ще можливий відкат). Кожен перехід — compare-and-set з подією аудиту в тій самій транзакції. Ключ ідемпотентності `(incident_id, seq)`: повторний запит повертає наявний запис і не виконує дію вдруге; ключ `refused` «спалено». Kill switch перевіряється тричі: після взяття блокування цілі до запису «до» (→ `refused`), перед `executing` (→ `failed`), між подами `restart_pod` (→ `failed` з частковим «після»); відкати за увімкненого kill switch дозволені. `done` після відновлення означає, що запис у кластер прийнято (напр. `spec.replicas`), а не що нові поди Ready, — це покриває SLO-перевірка `brain`. Відновлення після падіння — таблиця в ADR-021.

Захист у самому actuator (незалежно від `brain`, 07.10.2026; ADR-021, уточнення). Порядок відмов (`requested → refused`, жодного звернення до кластера): `kill_switch:` → `target:` → `n_max:` → `before_unavailable:` (префікси — експортовані константи `ERR_KILL_SWITCH`, `ERR_TARGET`, `ERR_N_MAX`, `ERR_BEFORE_UNAVAILABLE` у `rcagent_actuator`):
- **ціль** поза `catalog.ACTIONABLE` (напр. `frontend-proxy`, `loadgenerator`, порожній рядок) → `refused`, `target: …`; `traffic_limit` — як і раніше лише на `frontend`;
- **N_max на інцидент**: якщо в інциденту вже ≥ `PolicyConfig.n_max` (3) живих дій у станах `EXECUTED_STATES` (`done`, `failed`, `rolled_back`; dry-run і `refused` не рахуються; `failed` — зокрема дії, що впали на `validate` або kill switch до запису), нова дія → `refused`, `n_max: incident X already has N executed action(s), N_max = 3`. Перевіряється в `Actuator._run` під блокуванням інциденту (нове) і цілі; повторний запит наявного `(incident_id, seq)` повертає збережений запис до будь-якої перевірки; dry-run не рахується й не відхиляється. Наслідок: дві дії одного інциденту виконуються послідовно навіть на різних цілях;
- **незавершене відновлення після старту**: якщо при старті actuator не зміг звірити відкриті записи або перервані відкати з кластером (кластер недоступний), `POST /actions` відповідає 503 (`recovery_pending: …`) і нічого не вставляє; відновлення саме цих записів повторюється на кожному `POST /actions`; повтори наявних ключів і відкати обслуговуються;
- **відкат при тайм-ауті rollout**: undo спочатку пише в кластер, потім чекає rollout; якщо чекання вичерпано, actuator перечитує кластер і порівнює зі станом «до» — збігається → `restored = true` з приміткою `undo rollout wait timed out (spec restored): …` в `error`; ні → `restored = false`, `undo failed: …`. Непорожнє `error` при `restored = true` не означає провал;
- **повтор проваленого відкату**: `POST /actions/{id}/rollback?retry=true` повторно виконує undo, лише якщо збережений відкат має `restored = false`; аудит лишається append-only (подія `rollback_retry_started` і перехід `rolled_back → rolled_back` з новим `RollbackRecord`; рядок тримає останню спробу). Звичайний повторний `POST …/rollback` повертає збережений запис і нічого не виконує;
- **`/health`** (відкритий): `status`, `db`, `dry_run_only`, `version` (версія пакета `rcagent-actuator`), `policy_digest` (sha256 канонічного JSON завантаженого `PolicyConfig`, `PolicyConfig.digest()`), `recovery_pending`; за доступної БД ще `kill_switch`, `open_actions`. `runner matrix` відмовляється стартувати, якщо `/health` не `ok`, `open_actions ≠ 0`, kill switch увімкнено або `policy_digest` ≠ дайджест політики runner («перезапустіть actuator» — він завантажив інший `policy.yaml`); дайджест і версія записуються в `config_snapshot.actuator`;
- кожен виклик Kubernetes API (actuator, runner, читач `brain-ro`) має `_request_timeout` = 30 с (`K8S_REQUEST_TIMEOUT_S`): завислий API-сервер не зупиняє інцидент чи матрицю назавжди; власні дедлайни очікування rollout не змінились.

## 9. RBAC і захищеність контуру (матеріал для розділу 2.6)

RBAC (`app/infra/manifests/rbac/rbac.yaml`, стан на 06.10.2026; namespace дії — `boutique`):

| ServiceAccount | Хто використовує | Verbs / ресурси |
|---|---|---|
| `viewer` | `web` (огляд кластера) | Role: get, list — pods, services, events, deployments, replicasets, усі ресурси `chaos-mesh.org`; ClusterRole: get, list — nodes, namespaces, `metrics.k8s.io` nodes/pods |
| `brain-ro` | інструменти агента (`brain` або `runner` у процесі) | get, list, watch — pods, services, events, configmaps, deployments, replicasets; get — pods/log |
| `actuator-rw` | `actuator` (єдиний виконавець дій) | get, list, watch — deployments (будь-які); patch — лише deployments з `resourceNames` = `catalog.ACTIONABLE` + `frontend-proxy` (adservice, cartservice, checkoutservice, currencyservice, emailservice, frontend, frontend-proxy, paymentservice, productcatalogservice, recommendationservice, redis-cart, shippingservice; `loadgenerator` — ні; `update` прибрано, 07.10.2026); get, list, watch, delete — pods (імена подів генеруються, тож `resourceNames` неможливі — ціль обмежує allowlist actuator, §8); get, list, watch — replicasets; get, patch, update — configmaps з `resourceNames: [frontend-proxy-config]`; list, watch — configmaps |
| `runner-rw` | `runner` (інжекція, гігієна стенда) | get, list, watch, create, delete, patch — stresschaos, networkchaos, podchaos; get, list, watch, patch, update — deployments, replicasets; get, list, watch — pods, events; get, patch, update — configmap `frontend-proxy-config`; get, update — configmap `rcagent-run-lease` (оренда запуску, нижче) |

Облікові дані і токени:

| Токен / ключ | Де | Що дає |
|---|---|---|
| `ACTUATOR_TOKEN` (повний) | `brain`, `runner` (відкат під час cleanup), операторські скрипти | усі ендпоінти actuator, зокрема `POST /actions` і `POST /actions/{id}/rollback` |
| `ACTUATOR_READ_TOKEN` | `web` | лише `GET /actions*`, `GET /kill-switch` і `POST /kill-switch` **лише з `enabled: true`** (вимкнення kill switch — тільки повним токеном, інакше 403); запис → 403 |
| `BRAIN_TOKEN` | `runner` → `brain`; `web` → `brain` (approve/reject); `brain` → `web` (approvals, events) | API `brain`; службові ендпоінти Django |
| `RUNNER_TOKEN` | `web` → `runner-api`; `runner` → `web` (events) | API `runner` (інжекція одного інциденту з UI) |
| ключі LLM (`ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`) | лише `brain` (і `runner` у режимі «brain у процесі») | виклики провайдерів |

Без токена кожен захищений ендпоінт відповідає 401 (крім `/health`); незаданий на сервері токен не збігається ні з чим; порівняння — за сталий час (`hmac.compare_digest`). Компрометація панелі керування не дає змоги виконати чи відкотити дію: з токеном читання можна лише **увімкнути** kill switch (це лише зупиняє нові дії); вимкнути його може тільки власник повного токена.

Властивості (реалізовано і перевірено тестами; на стенді — kill switch, відновлення після SIGKILL, відкати, ADR-021):
- межа «read-only / дії»: інструменти агента використовують лише клієнти читання (`rcagent_core.telemetry` не має методів запису); записи в Kubernetes існують лише в `actuator` (дії агента) і `runner` (`k8s_rw.py`: збої, гігієна стенда). У віддаленій матриці (і за замовчуванням у `runner run/matrix`) `brain` працює **в процесі runner**: ізоляція тут — лише кодом (інструменти агента отримують клієнт `K8sReader` з kubeconfig `brain-ro`, а дії йдуть тільки через HTTP API actuator з його `actuator-rw`), але процес runner одночасно має `runner-rw` і ключі LLM — межа облікових даних слабша, ніж з окремим сервісом `brain` (відкрите питання в DECISIONS);
- кожна дія має стан «до» (записується до першого запису в кластер; без нього дія не починається) і детермінований undo (крім `restart_pod`, ідемпотентної);
- аудит append-only (тригери SQLite і PostgreSQL, зокрема TRUNCATE) у тій самій транзакції, що й перехід стану; дзеркало аудиту в Django (`ActionAudit`, синхронізація `sync_audit` у `control-loop` + імпорт записів прогонів). Захист від помилок коду, не від власника БД (ADR-021);
- kill switch: прапорець у БД actuator + env `KILL_SWITCH=1` (примусово); перемикач в UI через Django; три точки перевірки; відкати дозволені. **Під час віддаленої матриці перемикач UI недосяжний**: actuator матриці слухає лише `127.0.0.1:8011` сервера, а UI (compose на ноутбуці) керує своїм, локальним actuator. Віддалений шлях — `bash infra/scripts/remote-runner.sh kill-switch on|off|status [причина]`: curl на сервері до `127.0.0.1:8011/kill-switch` з повним токеном із серверного `.env`, переданим як файл заголовка (`-H @file`, mode 600, видаляється після виклику) — токен ніколи не з'являється в argv; тіло JSON — через stdin;
- ліміти: N_max = 3 дії на інцидент (P4), N_max + 2 раундів рішення, ≤ 12 викликів інструментів, ≤ 120 000 токенів, $0,25 на інцидент і $10 на добу (журнал під `flock`), дедлайн інциденту 1800 с від інжекції (ліміт `brain` на ліквідацію — теж 1800 с, тож діє дедлайн від інжекції; ADR-025); при досягненні — зупинка з кодом причини;
- режими `auto` / `dry-run` / `human-approve` (вердикт через UI, TTL 600 с);
- недовірені дані: результати інструментів передаються моделі лише як результати інструментів, текст застосунку — під фіксованими ключами, з маскуванням секретів (§7.1);
- телеметрія кластера (метрики, траси, логи з маскуванням) передається в зовнішній LLM API — задокументована властивість; локальна модель через Ollama її уникає;
- compose (`app/compose.yaml`): сервіси з обліковими даними стенда (`actuator`, `brain`, `runner-api`) працюють під непривілейованим uid, з read-only кореневою ФС і `tmpfs`, `cap_drop: [ALL]`, `no-new-privileges`; кожен монтує лише свій kubeconfig (read-only); усі порти опубліковано лише на `127.0.0.1`; `web` отримує лише `ACTUATOR_READ_TOKEN`; `actuator` — `replicas: 1` (припущення відновлення).

Один runner на стенд (07.10.2026). Два runner/actuator можуть діяти на один кластер (compose `runner-api` на ноутбуці і віддалена матриця на сервері); `POST /cleanup` з UI виконував `chaos.cleanup_all()` і міг непомітно зняти збій інциденту матриці. Захист у два рівні:
- **локальне блокування** `results/raw/.active/runner.lock` (`flock`, ексклюзивне, на весь час процесу; знімається ядром і при падінні): `runner matrix` і `runner run` відмовляються (exit 2), якщо його тримає інший процес на цьому хості; `remote-runner.sh start` відмовляється, поки на сервері працює процес runner або заблоковано `runner.lock`;
- **кластерна оренда запуску** — ConfigMap `boutique/rcagent-run-lease` (`rcagent_runner.lease`): `holder` = `<host>:<pid>`, `run_id`, `holder_id` = `<host>:<pid>:<run_id>`, `renewed_at`, `ttl_s` = 120. `run`, `matrix` і `runner-api` беруть оренду **перед preflight** інциденту і тримають до кінця cleanup (матриця — на весь час, оновлюючи `run_id` на кожен інцидент); фоновий потік поновлює її кожні 30 с; не поновлена 120 с оренда вважається простроченою і може бути перехоплена (впалий власник блокує стенд ≤ 120 с). Кожен запис — оптимістичний `replace` з прочитаним `resourceVersion`, тож з двох runner, що одночасно беруть вільну оренду, виграє один (HTTP 409 → `LeaseHeldError`). Поки чинна чужа оренда: `runner run`/`matrix` → відмова preflight; `runner cleanup` → exit 2 (`--force` — з гучним попередженням); `runner-api` `POST /runs` і `POST /cleanup` → 409 (`lease_holder` у тілі; нечитана оренда → 503). `ChaosClient.cleanup_all` не чіпає chaos-об'єкти з міткою `rcagent.kpi/run-id` прогону живого чужого власника (окрім `--force`). ConfigMap створює адміністратор один раз (`infra/manifests/rbac/run-lease-configmap.yaml`, **без `data`**: відсутні ключі = вільна оренда; повторний `kubectl apply` під час прогону заборонено — заголовок файлу), тож `runner-rw` отримує лише get/update на це одне ім'я (create не обмежується `resourceNames`). Відсутній ConfigMap (404) або 403 дають зрозумілу помилку preflight з назвою маніфесту. Годинники хостів — NTP (зсув змінює 120 с на ту саму величину).
- Під час віддаленої матриці compose-стек ноутбука не повинен діяти на кластер: `docker compose stop actuator runner-api`; kill switch — через `remote-runner.sh kill-switch` (вище).

Нагляд за процесами на сервері (`remote-runner.sh`): actuator запускається як користувацький unit systemd `rcagent-actuator.service` (`systemctl --user`, `Restart=always`, lingering користувача; `EnvironmentFile` = `~/kpi/.env.actuator`, mode 600, похідний від серверного `.env` і містить лише токени actuator, БД і kubeconfig), інакше — `nohup` з попередженням; `actuator-stop/status` працюють з обома варіантами. `stop` надсилає SIGTERM лише Python-процесу runner (`.venv/bin/python … .venv/bin/runner matrix|run`, не обгортці `uv`) і чекає його завершення до 900 с, друкуючи прогрес; перший SIGTERM/SIGINT розгортається в cleanup інциденту, наступні ігноруються (`cli._sigterm_to_exit`), тож cleanup не переривається. `sync` пише `app/.git-commit` (коміт, `dirty`, sha256 `git diff HEAD --stat -- .`) і відмовляється синхронізувати брудне дерево без `--allow-dirty`; записи копіює лише нові (`--ignore-existing`), ніколи не перезаписує змінюваний стан сервера (`results/raw/.budget`, `results/raw/.active`) і відмовляється, поки на сервері працює runner; `pull` дзеркалить цей стан у `results/raw/.server-state/`, а не поверх локального.

Відмовостійкість контуру (як реалізовано):
- падіння `actuator` посеред дії: при старті відкриті записи звіряються зі станом кластера (таблиця в ADR-021); дія ніколи не виконується повторно; перевірено на стенді: SIGKILL через 0,5 с у стані `executing` → перезапуск 2,08 с → `done`;
- падіння `brain`: стадії інциденту персистентні (§7.4); дія не повторюється завдяки ключу ідемпотентності; перевірка SLO повторюється від початку;
- падіння або недоступність `web`: події і запити підтвердження — best effort без буферизації; дія не залежить від UI; `human-approve` без Django → ескалація `approval_unavailable`;
- втрата зв'язку з кластером: дія не починається без запису стану «до» (`refused`, `before_unavailable:`); клієнт actuator у `brain` після тайм-ауту повторно надсилає той самий ключ і опитує стан;
- збій будь-якого етапу в `runner`: запис зі `status = error` все одно пишеться, cleanup виконується (стенд не лишається зі збоєм); дії, що лишилися застосованими, відкочуються з журналу actuator, навіть якщо результат `brain` не дійшов. Перед відкатом cleanup опитує журнал actuator, доки в інциденту не лишиться відкритих записів (`requested`, `before_recorded`, `executing`; кожні 5 с, ≤ 600 с) — дія, що ще виконується, не пропускається; якщо записи лишились відкритими, вони стають leftover (запис у `.active`, наступний preflight відмовляє, матриця зупиняється);
- падіння runner посеред інжекції: запис `results/raw/.active/<run_id>.json` зберігається з `phase = injecting` **до** `fault.inject()` і оновлюється на `injected` після; `runner cleanup` обробляє обидві фази (chaos-об'єкти — за міткою прогону); усі файли стану й записи прогонів пишуться атомарно і довговічно (тимчасовий файл + `fsync` + `os.replace` + `fsync` каталогу);
- `brain` відновлює прогін пізніше ніж `deadline_at` + 600 с — прогін покидається (`stale_resume`, `error`) без жодної стадії, зокрема без застарілого відкату (§7.4).

## 10. Спостережуваність стенда (розділ 3.1)

- Трейсинг: overlay Online Boutique вмикає `ENABLE_TRACING=1`, `COLLECTOR_SERVICE_ADDR`, `OTEL_SERVICE_NAME` на 7 сервісах (`frontend`, `checkoutservice`, `productcatalogservice`, `currencyservice`, `paymentservice`, `emailservice`, `recommendationservice`); інші 5 у v0.10.7 трас не експортують. OTel Collector (contrib 0.161.0): `otlp` receiver → `spanmetrics` connector (гістограма 1 мс … 10 с, виміри `rpc.service`, `rpc.method`, `http.route`, `rpc.grpc.status_code`) → `prometheus` exporter `:8889`; `otlp` exporter → Jaeger.
- Метрики: kube-prometheus-stack 91.9.0 (cAdvisor через kubelet, kube-state-metrics, node-exporter), scrape 15 с, retention 7 діб.
- Граф G = (V, E): Jaeger `/api/dependencies` за вікно інциденту (лише ребра між трасованими сервісами) — для сусідства агента; ребра до нетрасованих сервісів доповнюються з клієнтських спанів (вимір `callee`, Етап 3).

### 10.1 Матриця ознак (RCAEval-формат; `rcagent_core.features`)

Стовпці `time` + `{service}_{metric}`, крок 15 с, метрики `cpu`, `mem`, `latency-50`, `latency-90`, `latency-99`, `error`; NaN → перенесення вперед → 0. PromQL (rate-вікно 1 хв):

| Ознака | PromQL | Прив'язка до сервісу |
|---|---|---|
| `cpu` (частка ліміту) | `sum by (pod)(rate(container_cpu_usage_seconds_total{namespace="boutique",container!="",container!="POD"}[1m])) / on(pod) group_left() sum by (pod)(kube_pod_container_resource_limits{namespace="boutique",resource="cpu"})` | под → сервіс за іменем (`^(.+)-[a-z0-9]+-[a-z0-9]{5}$`), середнє по репліках |
| `mem` (байти) | `sum by (pod)(container_memory_working_set_bytes{namespace="boutique",container!="",container!="POD"})` | те саме |
| `latency-q` трасованих | `histogram_quantile(q, sum by (le, service_name)(rate(traces_span_metrics_duration_milliseconds_bucket{span_kind="SPAN_KIND_SERVER"}[1m])))` | `service_name` |
| `latency-q` нетрасованих | те саме з `span_kind="SPAN_KIND_CLIENT"`, `sum by (le, callee)`, де `callee` = `rpc_service` або префікс `rpc_method` до `/` (`label_replace`) | `hipstershop.CartService` → `cartservice` |
| `error` | `sum by (service_name)(rate(calls_total{SERVER,status_code="STATUS_CODE_ERROR"}[1m])) / sum by (service_name)(rate(calls_total{SERVER}[1m]))`; клієнтський аналог для нетрасованих | як вище |

SLO-ряди детектора (`build_slo`): p99, частка 5xx і RPS `frontend` за rate-вікно **2 хв** (ADR-012).

### 10.2 Детектор і локалізатор (`rcagent_core.detector`, `rcagent_core.localizer`)

Параметри (`app/configs/detector.yaml`, snapshot у кожному записі): вікно BOCPD 15 хв, крок/опитування 15 с, тригер `bocpd_and_slo` (точка зміни ≤ 60 с + 3 послідовні порушення SLO: p99 > 1,2·база або 5xx ≥ 1 %), запасний `slo_only` після 180 с порушення (ADR-020 рекомендує 45 с, тобто 4-те порушення поспіль; після перемикання SLO стає основним тригером, BOCPD — пришвидшення на один такт і оцінка `t_change_estimate`), таймаут 300 с. Вихід: `Detection{t_detect, trigger, bocpd_index, t_change_estimate}`. Локалізатор: `robust_scorer` на вікні [t_detect − 15 хв; t_detect + 60 с] зі split у рядку `t_change_estimate`; ранжування сервісів = перша поява префікса сервісу серед ранжованих стовпців; сервіси без варіативних стовпців — у кінці зі скором 0.

## 11. Робоче навантаження

Loadgenerator Online Boutique (Locust) з фіксованими `USERS` і `RATE` (env у Deployment). Значення калібруються один раз (Етап 4 плану) так, щоб базовий p99 був стабільним, і фіксуються в `configs/experiment.yaml` та в кожному записі прогону. Другий рівень навантаження — лише за наявності часу (паспорт).

## 12. Структура `app/` (стан на 12.10.2026)

```
app/
├── pyproject.toml, uv.lock      uv-workspace: libs/*, services/*, web; ruff + mypy strict + pytest
├── Makefile                     tf-*, cloud-*, stack, boutique, rbac, verify, soak, actuator-dev, brain-dev,
│                                runner-api, services-up, compose-up, web-*, ui-*, lint, typecheck, check
├── compose.yaml, .env.example   postgres, redis, web, control-loop, ui, actuator, brain, runner-api (§9)
├── configs/                     detector.yaml, experiment.yaml, scenarios.yaml, policy.yaml, llms.yaml
├── libs/rcagent_core/src/rcagent_core/
│   ├── schemas.py               IncidentRecord і всі формати обміну (§6), remediation_metrics_for
│   ├── policy.py, slo.py        P1–P5, U1–U3, Allowed; SloChecker (вимірювання «до», перевірка серією)
│   ├── agent/                   tools (5 read-only інструментів, S(R), маскування), loop (цикл агента),
│   │                            rules (конфігурація г), brief (бриф і фідбек),
│   │                            prompts/ (prompts-v3; v1, v2 — для старих записів)
│   ├── llm/                     base (інтерфейс), anthropic_adapter, gemini_adapter, ollama_adapter (заглушка),
│   │                            fake_adapter (тестовий оракул), budget (журнал витрат), _common (повтори)
│   ├── telemetry/               prometheus, jaeger, k8s — лише читання
│   └── features, detector, localizer, catalog, metrics, store, settings
├── services/actuator/           FastAPI :8011 — app (API, потік дії), state (машина станів, аудит),
│                                recovery, k8s (writer під actuator-rw), actions/{restart,rollback,scale,traffic}
├── services/brain/              FastAPI :8012 — orchestrator (кроки 4–9), stages (персистентні стадії, вердикти),
│                                models (RemediateRequest/Result), actuator_client, django_client, deps
├── services/runner/             CLI `runner` + api (:8013) — incident (цикл інциденту), keeper (ADR-007/023),
│                                baseline, faults/, chaos, k8s_rw, brain_client (у процесі / HTTP), actuator
│                                (відкат під час cleanup), integrity (перевірка стенда), runspec
│                                (конфігурації, план матриці), export (агрегати), rerank, scenarios, state
│                                (стан активних збоїв, runner.lock), lease (кластерна оренда запуску, §9)
├── web/                         Django control plane: apps/{accounts,incidents,cluster,configs,control}
│                                (cluster: overview, snapshot — колектори знімка кластера і fixture-джерело;
│                                control: kill switch, approvals, audit, inject, events, budget, live —
│                                модель LiveRun і стан /api/control/live); fixtures/ (синтетичні
│                                cluster_snapshot.json, cluster_overview.json, ADR-028);
│                                scripts/make_cluster_fixture.py (генератор, seed 42)
├── ui/                          React 19 + Vite + TS: Now, Incidents, IncidentDetail (агент, дії, SLO),
│                                Approvals, Overview, Chaos, Audit, Experiments, Cluster (вкладки overview /
│                                issues / topology / resources), Settings, Login; components/ui — примітиви
│                                RingStat, CapacityBar, SeverityPill, Freshness, SectionTabs, IssueList,
│                                StageStepper; lib — clusterIssues (правила проблем), freshness, units;
│                                стиль — FRONTEND_STYLE_GUIDE.md у корені репозиторію
└── infra/                       terraform/aws, scripts/ (verify, verify_actions, gate_replay, remote-runner …),
                                 helm/, manifests/ (boutique, observability, rbac), docker/, kubeconfigs/
```

Межі в коді повторюють межі RBAC: `rcagent_core.telemetry` і `rcagent_core.agent.tools` не мають жодного методу запису; записи в Kubernetes існують лише в `services/actuator` (дії агента, `actuator-rw`) і `services/runner/k8s_rw.py` (збої та гігієна стенда, `runner-rw`).

## 13. Версії (зафіксовано в `app/infra/`; розгорнуто 03.10.2026)

| Компонент | Версія | Джерело |
|---|---|---|
| AWS EC2 | 2 × m7i-flex.large (2 vCPU / 8 GiB), Ubuntu 24.04 (`ami-0769f265f707fecc8`), eu-north-1a | `infra/terraform/aws` |
| k3s | v1.37.1+k3s1 (containerd 2.3.4) | `bootstrap-k3s.sh` |
| Traefik (ingress, у складі k3s) | chart 41.4.2, app v3.7.12 | k3s |
| Online Boutique | v0.10.7 (12 Deployment; трейсинг у 7 сервісах) | `manifests/boutique/base` |
| OpenTelemetry Collector (contrib) | 0.161.0 (spanmetrics connector) | `manifests/observability/otel-collector.yaml` |
| Jaeger | 2.21.0 all-in-one, in-memory, `max_traces=50000` (ліміт пам'яті 2 GiB; зі стандартними 100 000 трас — OOMKilled на 1 GiB); query API `/api/v3/*`, `/api/dependencies` | `manifests/observability/jaeger.yaml` |
| kube-prometheus-stack | chart 91.9.0: Prometheus v3.15.0, operator v0.94.1, kube-state-metrics v2.20.0, node-exporter v1.12.1, Grafana 13.2.3 | `helm/kube-prometheus-stack.values.yaml` |
| Chaos Mesh | chart/app 2.8.4 (containerd socket `/run/k3s/containerd/containerd.sock`) | `helm/chaos-mesh.values.yaml` |
| Envoy (frontend-proxy) | v1.39.1 | `manifests/boutique/frontend-proxy` |
| Робоче навантаження | Locust `USERS=20`, `RATE=2` (стартові; калібрування — Етап 4) | `manifests/boutique/overlay/load-patch.yaml` |
| Інструменти оператора | OpenTofu 1.7.1, AWS provider ~> 5.100, Helm 3.14.4, kubectl 1.32, Python 3.12 + uv | `app/Makefile`, `app/pyproject.toml` |

Пакети застосунку: `fse-baro` 0.2.2, Django 5.x, React 19, PostgreSQL 16 (compose); точні версії — `app/uv.lock`, `app/ui/package-lock.json`.

Спостереження при розгортанні: трейсинг Online Boutique v0.10.7 покриває `frontend`, `checkoutservice`, `productcatalogservice`, `currencyservice`, `paymentservice`, `emailservice`, `recommendationservice`; `adservice`, `cartservice`, `shippingservice`, `redis-cart` трас не експортують — їхня латентність спостерігається з клієнтських спанів викликачів (вимір `rpc.service` у spanmetrics) і з cAdvisor. Без `OTEL_SERVICE_NAME` сервіси звітують як `unknown_service:*`, тому змінна виставляється явно в overlay. Базове споживання стенда без збоїв: вузол керування ≈ 2,7 GiB / 4 % CPU, вузол навантаження ≈ 0,9 GiB / 6 % CPU при `USERS=20`.
