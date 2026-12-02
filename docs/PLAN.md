# План реалізації

Версія: 0.1 (03.10.2026). Контрольні терміни — з `CLAUDE.md` і паспорта ред. 4. Кожен етап має критерій готовності (DoD), ризики і дію при зриві. Два треки: **Стенд/метод** (критичний для експериментів) і **UI** (Django + React); етапи UI не блокують експерименти.

## Етап 0 — Дизайн і документи (03.10)

DoD: `docs/ARCHITECTURE.md`, `PLAN.md`, `DECISIONS.md`, `EXPERIMENT_PROTOCOL.md`, `policy.md`, `STATUS.md`; git init. Виконано 03.10.

## Етап 1 — Стенд у хмарі (04.10 → 07.10)

Трек стенд:
1. Новий акаунт AWS, Free plan; підтвердити дозволені типи інстансів; IAM-користувач для Terraform; бюджет-алерт $50 і $90.
2. `infra/terraform/aws`: VPC, Security Group (allowlist IP), 2 × m7i-flex.large, EBS gp3 40 GB, Elastic IP, user-data → `bootstrap-k3s.sh` (server / agent, token).
3. `make cloud-start` / `make cloud-stop` (start/stop інстансів), `make kubeconfig`.
4. Helm/kustomize: kube-prometheus-stack, OTel Collector (spanmetrics → Prometheus, OTLP → Jaeger), Jaeger v2, Chaos Mesh, Online Boutique v0.10.7 + kustomize-компонент трейсингу + nodeSelector на node-2, loadgenerator з фіксованими USERS/RATE, `frontend-proxy` (Envoy), Traefik Ingress + basic auth.
5. RBAC: 4 ServiceAccount, Role, RoleBinding, kubeconfig-файли з токенами.
6. `make verify`: усі поди Ready; Prometheus має spanmetrics по ≥ 10 сервісах; Jaeger показує траси і `/api/dependencies`; тестовий StressChaos застосовується і знімається; frontend відповідає через Ingress.

DoD (07.10): `make up` з нуля піднімає стенд без ручних кроків; `make verify` зелений; 30-хвилинний прогін під навантаженням без OOM/throttling; ARCHITECTURE §13 заповнено версіями.

Ризики: (1) free plan не дозволяє m7i-flex.large → перейти на paid plan із t3.xlarge (ADR-001, рішення Дмитра того ж дня); (2) flex-CPU throttling → те саме; (3) spanmetrics/трейсинг Online Boutique не дає метрик по частині сервісів → доповнити blackbox/HTTP-пробами frontend і cAdvisor для всіх; (4) затримка з акаунтом AWS → тимчасово kind на ноутбуці для розробки коду (не для вимірювань).

## Етап 2 — Локалізатор і збої (08.10 → 12.10)

Трек стенд/метод:
1. `libs/rcagent_core`: клієнти Prometheus, Jaeger, Kubernetes; схеми; збирання матриці метрик у форматі BARO.
2. `runner` CLI: 4 типи збоїв × 3 цілі (сценарії в `configs/scenarios.yaml`), ground truth, очищення, повернення до бази; перевірка ADR-007 (чи зникає стрес після restart) і ADR-011 (readiness для bad_deploy).
3. `brain`: детектор (BOCPD на SLO-рядах, калібрований поріг), локалізатор (`fse-baro`), запис ranking; режим (а).
4. Перший вимір: ≥ 3 прогони на кожен із 4 типів → AC@1, AC@3, MRR у `results/aggregated/prelim_localizer.md`.
5. Демо-відео для заліку: інжекція → детекція → ранжування BARO (+ одна дія агента з однією LLM, якщо Етап 3 випередить).

Трек UI (паралельно, за наявності часу): скелет Django (моделі Incident, конфіги, API, admin), скелет React (Overview з показниками SLO, список інцидентів read-only), compose з postgres/redis.

DoD (12.10): BARO працює на живих метриках; 4 типи збоїв інжектуються і розмічаються автоматично; записи прогонів у форматі §6 протоколу; демо-відео; `docs/ARCHITECTURE.md` достатній для підрозділу 3.1.

Ризики: BARO дає шум на 12 сервісах — підбір вікна/ознак, фіксація в DECISIONS; детектор спрацьовує хибно під навантаженням — калібрування на 30-хвилинній базі.

## Етап 3 — Агент, дії, політика, 3 LLM, базові конфігурації (13.10 → 28.10)

Трек метод:
1. `actuator`: 4 дії + rollback, стан «до», state machine, ідемпотентність, kill switch, audit, відновлення після рестарту; тести з мок-клієнтом Kubernetes; інтеграційний тест на стенді (дія + відкат).
2. `brain/agent`: інструменти §7.1, промпти, структурований вихід `Decision`, ліміти; адаптери Anthropic / Gemini / Ollama з єдиним інтерфейсом; fake-адаптер для тестів.
3. `brain/policy` (P1–P5), SLO checker, оркестратор інциденту зі стадіями і відновленням після падіння; режими (б), (в), (г), (п), `auto`/`dry-run`/`human-approve`.
4. Ollama на ПК Дмитра: модель за ADR-002, перевірка JSON-виходу на 10 тестових інцидентах; вибір зафіксувати.
5. Ліміти вартості; `configs/llms.yaml` з цінами.

Трек UI: Django — settings (Detection/LLM/Policy, версії, snapshot), incidents detail (таймлайн, промпти, дії, SLO, відкат), chaos (інжекція через runner), audit; Channels + WebSocket; React — сторінки Incidents detail, Settings, Chaos, kill switch, approve/reject.

DoD (28.10): один інцидент end-to-end для кожної конфігурації × кожної LLM (≥ 15 записів); тести зелені; `human-approve` працює через UI; STATUS оновлено.

Ризики: якість JSON-виходу локальної моделі — fallback на іншу модель ≤ 14B; затримка з трьома адаптерами — спочатку Claude, інші — до 10.11; UI відстає — не блокує, експерименти йдуть через CLI.

## Етап 4 — Калібрування і попередні результати (29.10 → 10.11)

1. Калібрування: USERS/RATE, параметри збоїв (гарантоване порушення SLO), базові рівні; рішення ADR-007.
2. Pipeline аналізу (`libs/rcagent_core/metrics`, `services/runner/export`): агрегати, Мак-Немар, Вілкоксон, бутстреп; CSV + md у `results/aggregated/`.
3. Попередня матриця для публікації: (п) vs (б) vs (г), одна LLM (Claude), 4 типи × ≥ 5 прогонів = 60 інцидентів; звіт `results/aggregated/prelim_2026-11-10.md`.

Трек UI: Experiments (запуск матриці, прогрес, перегляд агрегатів).

DoD (10.11): попередні числа для тез; протокол §2 заповнений калібрувальними параметрами.

Ризик: мало часу на матрицю — тези на 3 типах збоїв, явно зазначено.

## Етап 5 — Повна матриця (11.11 → 18.11)

440 інцидентів блоками (≈ 37 год); compose-стек можна перенести на ВМ поруч із кластером; щоденний бекап `results/raw` поза ВМ. Агрегація, статистика, звіт `results/aggregated/final_<дата>.md` з таблицями для розділу 3.

DoD (18.11): усі числа для 3.3–3.6 у `results/aggregated/`; STATUS оновлено.

Ризик: не встигаємо → запасний протокол (280 інцидентів) за рішенням Дмитра до 12.11.

## Етап 6 — Лише виправлення (19.11 → 12.12)

Виправлення, документація, фінальне демо, при явній команді — NetPortal у режимі `dry-run`. Нових компонентів не додавати.

## Залежності від Дмитра

- 04.10: акаунт AWS, картка, доступ Terraform (ключі лише локально, поза git).
- До 07.10: нагадати керівникові про хмару КПІ (не блокує).
- Етап 3: ключі Anthropic і Google (`.env`), Ollama на ПК з доступом із ноутбука.
- Підтвердити: `docs/policy.md` «Уточнення для реалізації», ADR-003 (моделі), ADR-007 (після перевірки).
