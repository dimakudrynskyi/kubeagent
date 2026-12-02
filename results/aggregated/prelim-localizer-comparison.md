# Preliminary localizer matrices — v1 vs v2 vs offline re-ranking with features-v3

Generated 2026-10-05 from `results/raw/prelim-localizer*/`. Configuration (а) only (BARO localizer, no agent).
All numbers are measured on the AWS k3s stand (2 × m7i-flex.large, Online Boutique v0.10.7, Locust load from the
bundled loadgenerator). Definitions of AC@k, MRR, detection latency: `docs/EXPERIMENT_PROTOCOL.md` §5.
Statistics (McNemar, confidence intervals) are deferred to the full matrix (≥ 10 runs per cell); with n = 9 per fault
type the tables below are descriptive only.

## What differs between the four experiments

| Experiment | Runs | Fault parameters | Features | How produced |
|---|---|---|---|---|
| `prelim-localizer` (v1) | 12 scenarios × 3, 04–05.10 | `mem_stress` at 80–95 % of the memory limit; keeper without in-place-restart detection | features-v1 (server-side latency, error ratio, CPU, bytes of memory) | live matrix |
| `prelim-localizer-rr-features-v3` | same 36 raw records as v1 | same | features-v3 (ADR-014..016) | `runner rerank` — offline, same Prometheus window re-queried |
| `prelim-localizer-v2` | 12 scenarios × 3, 05.10, server-side runner | `mem_stress` at 1.2 × limit, `oomScoreAdj=-1000`; keeper with restart-count signatures (ADR-007) | features-v2 (v1 + client-side latency, errors/min, relaxed constant-column rule) | live matrix |
| `prelim-localizer-v2-rr-features-v3` | same 36 raw records as v2 | same | features-v3 (v2 + `error-client`, `restarts`, memory in MiB) | `runner rerank` |
| `prelim-localizer-rr-f3-floor`, `prelim-localizer-v2-rr-f3-floor` | same raw records | same | features-v3 + scale floor in RobustScorer (ADR-017, 06.10) | `runner rerank --out …` |

Re-ranking does not change detection (t_detect, trigger) — only the feature matrix and the BARO ranking are recomputed.

## Overall

| Experiment | n scored | errors (excluded) | AC@1 | AC@3 | MRR | detected | detection latency, s (median [Q1; Q3]) |
|---|---|---|---|---|---|---|---|
| v1, features-v1 | 35 | 1 | 0.257 | 0.657 | 0.458 | 0.80 | 82 [66; 117] |
| v1 raw, features-v3 (rerank) | 35 | 1 | 0.400 | 0.686 | 0.556 | 0.80 | 82 [66; 117] |
| v2, features-v2 | 36 | 1 (rerun) | 0.333 | 0.667 | 0.540 | 1.00 | 78 [63; 169] |
| v2 raw, features-v3 (rerank) | 36 | 1 (rerun) | 0.361 | 0.833 | 0.611 | 1.00 | 78 [63; 169] |
| v1 raw, features-v3 + scale floor | 35 | 1 | 0.600 | 0.743 | 0.679 | 0.80 | 82 [66; 117] |
| v2 raw, features-v3 + scale floor | 36 | 1 (rerun) | 0.528 | 0.917 | 0.729 | 1.00 | 78 [63; 169] |

v1 excludes one run interrupted by the laptop sleeping (`20261004T134745Z-net_delay-productcatalogservice-a-01`).
v2 contains one error record (`baseline never stabilised after 6 attempts`, 12:43Z); the pair was re-run by the
resumable matrix and the completed record is the one scored.

## By fault type

AC@1 / AC@3 / MRR; n = 9 per cell unless stated.

| Fault | v1, f-v1 | v1, f-v3 | v1, f-v3 + floor | v2, f-v2 | v2, f-v3 | v2, f-v3 + floor | detected v1 → v2 |
|---|---|---|---|---|---|---|---|
| `bad_deploy` | 0.333 / 0.667 / 0.527 | 0.444 / 0.778 / 0.650 | 0.444 / 0.889 / 0.667 | 0.333 / 0.444 / 0.488 | 0.111 / 0.556 / 0.435 | 0.111 / 0.889 / 0.472 | 1.00 → 1.00 |
| `cpu_stress` | 0.222 / 0.889 / 0.519 | 0.444 / 0.889 / 0.648 | 0.889 / 0.889 / 0.889 | 0.556 / 0.889 / 0.722 | 0.556 / 0.889 / 0.722 | 0.667 / 0.889 / 0.806 | 0.89 → 1.00 |
| `mem_stress` | 0.111 / 0.333 / 0.204 | 0.222 / 0.333 / 0.278 | 0.333 / 0.333 / 0.333 | 0.222 / 0.444 / 0.422 | 0.444 / 1.000 / 0.704 | 0.778 / 1.000 / 0.889 | 0.33 → 1.00 |
| `net_delay` (v1 n = 8) | 0.375 / 0.750 / 0.598 | 0.500 / 0.750 / 0.660 | 0.750 / 0.875 / 0.844 | 0.222 / 0.889 / 0.528 | 0.333 / 0.889 / 0.583 | 0.556 / 0.889 / 0.750 | 1.00 → 1.00 |

Detection latency by fault, v2: `bad_deploy` 63 s [47; 150], `cpu_stress` 63 [63; 150], `mem_stress` 189 [79; 229],
`net_delay` 63 [47; 87]. `mem_stress` is slow because the symptom appears only after the first OOM kill and pod restart.

## Rank of the true service per run (before > after re-ranking with features-v3)

`-` = not detected (no ranking). Order = seq 1, 2, 3.

| Scenario | v1 (f-v1 > f-v3) | v2 (f-v2 > f-v3) |
|---|---|---|
| bad_deploy / checkoutservice | 2>2 1>1 1>1 | 4>2 6>4 3>2 |
| bad_deploy / frontend | 10>2 9>10 2>2 | 1>2 7>6 1>2 |
| bad_deploy / productcatalogservice | 3>1 1>1 5>4 | 4>4 1>1 4>4 |
| cpu_stress / cartservice | 2>2 ->- 3>2 | 1>1 2>2 1>1 |
| cpu_stress / checkoutservice | 1>1 3>3 2>2 | 1>1 1>1 1>1 |
| cpu_stress / productcatalogservice | 1>1 2>1 2>1 (+1 excluded) | 3>3 2>2 6>6 |
| mem_stress / cartservice | 2>1 1>1 3>2 | 1>1 1>1 2>2 |
| mem_stress / checkoutservice | ->- ->- ->- | 10>3 4>2 2>1 |
| mem_stress / productcatalogservice | ->- ->- ->- | 6>1 7>2 7>2 (+1 error) |
| net_delay / cartservice | 1>1 1>1 2>1 | 1>1 2>1 2>2 |
| net_delay / checkoutservice | 2>4 2>2 5>5 | 2>2 3>3 4>4 |
| net_delay / productcatalogservice | 12>3 1>1 | 3>3 3>3 1>1 |

## Rank of the true service per run, features-v3 without > with the scale floor (ADR-017)

| Scenario | v1 | v2 |
|---|---|---|
| bad_deploy / checkoutservice | 2>2 1>1 1>1 | 2>2 4>4 2>1 |
| bad_deploy / frontend | 2>2 10>6 2>2 | 2>2 6>2 2>2 |
| bad_deploy / productcatalogservice | 1>1 1>1 4>3 | 4>3 1>3 4>3 |
| cpu_stress / cartservice | 2>1 ->- 2>1 | 1>1 2>1 1>1 |
| cpu_stress / checkoutservice | 1>1 3>1 2>1 | 1>1 1>1 1>1 |
| cpu_stress / productcatalogservice | 1>1 1>1 1>1 | 3>2 2>2 6>4 |
| mem_stress / cartservice | 1>1 1>1 2>1 | 1>1 1>1 2>1 |
| mem_stress / checkoutservice | ->- ->- ->- | 3>2 2>2 1>1 |
| mem_stress / productcatalogservice | ->- ->- ->- | 1>1 2>1 2>1 |
| net_delay / cartservice | 1>1 1>1 1>1 | 1>1 1>1 2>2 |
| net_delay / checkoutservice | 4>1 2>1 5>4 | 2>1 3>1 4>1 |
| net_delay / productcatalogservice | 3>1 1>2 | 3>2 3>2 1>4 |

Wrong rank-1 service after the floor, v2 (17 runs not at rank 1): `frontend` 11, `productcatalogservice` 3,
`checkoutservice` 2, `cartservice` 1. `frontend` is the user-facing service whose own p99 and errors degrade
under every fault; with near-constant columns no longer inflated, its genuine degradation is what remains above
the true target in most misses. This is the structural "symptom vs cause" ambiguity of a metric-only localizer
on a shallow call graph and is left to the agent's verification step.

## Observations (measured, for chapter 3 discussion)

1. **Detection.** The `mem_stress` fix (1.2 × limit, OOM-kill with re-injection by the keeper) raised detection from
   33 % to 100 %; overall detection 80 % → 100 %. All 36 v2 incidents were detected; 33 by `bocpd_and_slo`,
   3 by the `slo_only` fallback (two `bad_deploy/frontend`, one `mem_stress/checkoutservice`).
2. **features-v3 on the same raw data** improves AC@3 from 0.667 to 0.833 and MRR from 0.540 to 0.611 on v2, and
   AC@1 from 0.257 to 0.400 on v1. The gain is concentrated in `mem_stress` (v2: AC@3 0.444 → 1.000): the
   `restarts` and `error-client` features expose the OOM-killed service that server-side latency cannot see.
3. **`bad_deploy/frontend` regresses under features-v3** (rank 1 → 2 in two of three v2 runs). The fault is a wrong
   `PRODUCT_CATALOG_SERVICE_ADDR` in frontend; its client spans still carry `rpc.service=ProductCatalogService`, so
   the client-side error feature is attributed to the callee and `productcatalogservice` ranks first. This is a
   structural ambiguity of span-attributed client features (caller misconfiguration vs callee outage) that the
   localizer alone cannot resolve; it is exactly the case the agent verification step (Stage 3: read the Deployment
   of both candidates, compare revision and env) is designed to disambiguate. Logged as a threat in
   `docs/EXPERIMENT_PROTOCOL.md` §8.
4. **`net_delay`** stays in the top 3 in 8 of 9 v2 runs but is rarely first: delay on a traced service's egress is
   seen by the callee's client-latency column as much as by the target's own, and BARO orders by the strongest column.
5. **`cpu_stress/productcatalogservice`** rank 6 in one v2 run (seq 3) unchanged by re-ranking — the CPU-stress
   container competed with Locust traffic at the moment of detection; needs more runs before interpretation.
6. **Scale floor (ADR-017, 06.10).** Flooring the RobustScorer scale at the metric's resolution removes the
   near-constant-column artefact (`currencyservice` score 4895 in `20261005T142526Z-mem_stress-productcatalogservice-a-01`).
   On the same raw records: v2 AC@1 0.361 → 0.528, AC@3 0.833 → 0.917, MRR 0.611 → 0.729; v1 AC@1 0.400 → 0.600.
   `net_delay/checkoutservice` moves from ranks 2–4 to rank 1 in all three v2 runs. Two regressions:
   `bad_deploy/productcatalogservice` seq 2 (1 → 3) and `net_delay/productcatalogservice` seq 3 (1 → 4), both
   now behind `frontend`.
7. **Recovery after cleanup (ADR-018).** 9 of 36 v2 cleanups missed the 300 s health timeout (6 `mem_stress`,
   3 `net_delay`); pod restart counters reached 46 (cartservice), 13, 7 and kubelet's CrashLoopBackOff delayed
   each restart by up to 300 s. The runner now rollout-restarts the target after in-place restarts; effect to be
   measured in the next live matrix.
8. Live v2 with features-v2 vs v1 with features-v1 is not a clean comparison of features (fault parameters changed
   too); the offline re-ranks are the controlled comparison: same raw metrics, only the feature set differs.

## Decision for the full matrix

features-v3 with the scale-floored RobustScorer (`baro/scale-floor`, ADR-017) is the localizer configuration for
Stage 3 and the full matrix (`FEATURES_VERSION="features-v3"` in `app/libs/rcagent_core/src/rcagent_core/features.py`,
`SCALE_FLOORS` in `localizer.py`). The `bad_deploy/frontend` ambiguity is left to the agent and
reported as a known limitation of configuration (а).
