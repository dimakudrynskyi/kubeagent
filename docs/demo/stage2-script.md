# Демо-відео для заліку з практики: збій → детекція → ранжування BARO

Тривалість: 3–4 хв. Екран поділено: ліворуч термінал (`app/`), праворуч браузер (Grafana або UI control plane). Усі команди — з `app/` із завантаженим `../.env`.

## Підготовка (до запису)

```bash
make cloud-status          # обидва інстанси running
make verify                # 14/14
make web-migrate web-import && make web-dev   # Django на :8000 (окремий термінал)
make ui-dev                # Vite на :5173 (окремий термінал), увійти в UI
uv run runner -v status    # active chaos: [], frontend p99 ≈ 25 ms
```

Відкрити в браузері: `http://localhost:5173/` (Overview), Grafana `http://grafana.<EIP>.nip.io` (панель p99 frontend + CPU cartservice), Jaeger `http://jaeger.<EIP>.nip.io` (System Architecture → DAG).

## Сценарій запису

1. **Стенд** (30 с). UI Overview: 2 вузли, 12 сервісів, p99 frontend ≈ 25 мс, граф залежностей з Jaeger. Коротко: «Online Boutique v0.10.7 у k3s на AWS, трейсинг у 7 сервісах, метрики через OTel spanmetrics + cAdvisor».
2. **Запуск інциденту** (10 с):
   ```bash
   uv run runner -v run cpu_stress-cartservice --experiment demo --seq 1
   ```
   У логах: `baseline_measured stable=true`, потім `chaos_created StressChaos/...`.
3. **Деградація** (60 с). У Grafana CPU cartservice → 100 % ліміту, p99 frontend 25 → ~100 мс. У логах `detector_tick`: `cps=[...]`, `slo_consecutive` 1 → 2 → 3.
4. **Детекція і ранжування** (30 с). `incident_detection trigger=bocpd_and_slo latency_s≈48`, далі `incident_ranking top3=[...]` з `cartservice` у top-3. Пояснити: BOCPD дає момент зміни, SLO підтверджує, RobustScorer ранжує сервіси за максимальним робастним z-score метрик після зміни.
5. **Cleanup і запис** (40 с). `chaos_deleted`, `health_check ok streak 3`, `incident_recorded path=results/raw/demo/...json`. У UI: Incidents → новий запис → IncidentDetail: таймлайн (inject → change estimate → detect), стовпчикова діаграма ранжування з позначкою `◀ truth`, сирий JSON.
6. **Що далі** (20 с). Етап 3: агент з LLM верифікує top-3 і виконує одну типізовану дію через actuator з SLO-перевіркою та відкатом.

## Якщо щось піде не так

- Базовий рівень нестабільний (`baseline_measured stable=false`) — почекати 2–3 хв після попереднього збою; runner сам повторює вимір до 6 разів.
- Детектор не спрацював до таймауту 300 с — показати `results/raw/demo/*.json` з `trigger=timeout` як чесний запис; повторити з `net_delay-productcatalogservice` (сильніший симптом).
- Після запису: `uv run runner cleanup --all`, `make cloud-stop`, якщо кластер не потрібен.
