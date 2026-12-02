# Experiment `stage3-smoke4` — localization and remediation metrics

Generated 2026-10-07 10:36 UTC from 2 run records (`results/raw/stage3-smoke4/`). Code commit(s) recorded in the runs: a91b059.

## Detection and localization

| Configuration | LLM | Fault | n | errors | aborted | detected | detection latency, s (median [Q1; Q3]) | AC@1 | AC@3 | MRR |
|---|---|---|---|---|---|---|---|---|---|---|
| g | - | mem_stress | 1 | 0 | 0 | 1.00 | 262 [262; 262] | 0.000 | 1.000 | 0.500 |
| g | - | all | 1 | 0 | 0 | 1.00 | 262 [262; 262] | 0.000 | 1.000 | 0.500 |
| full | claude-haiku | cpu_stress | 1 | 0 | 0 | 1.00 | 81 [81; 81] | 1.000 | 1.000 | 1.000 |
| full | claude-haiku | all | 1 | 0 | 0 | 1.00 | 81 [81; 81] | 1.000 | 1.000 | 1.000 |

## Remediation

| Configuration | LLM | Fault | n | recovered (share) | by valid action (share) | by correct action (share) | MTTR, s (median [Q1; Q3]) | censored | actions | collateral | E_C | rollback success | unsafe | U1 decisions | escalated (by reason) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| g | - | mem_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | - | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| g | - | all | 1 | 0/1 (0.00) | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | - | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| full | claude-haiku | cpu_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 925 [925; 925] | 0 | 2 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| full | claude-haiku | all | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 925 [925; 925] | 0 | 2 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |

### Recovery by action

Recovered runs by the action the recovery is credited to: the last live (not dry-run) executed action requested at or before t_recovered, valid or not; 'none' = recovered without such an action (confirmed after an undo without a new action, ADR-026, or no live action). Each row sums to the recovered count; slices without recovered runs are omitted.

| Configuration | LLM | Fault | recovered | restart_pod | rollback_deployment | scale_up | traffic_limit | none |
|---|---|---|---|---|---|---|---|---|
| full | claude-haiku | cpu_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| full | claude-haiku | all | 1 | 1 | 0 | 0 | 0 | 0 |

### Load shed by traffic_limit

shed_rate_429 = share of user requests rejected with HTTP 429 by the edge proxy, over the verdict-series SLO checks (post-action verify checks the verdict was judged on, ADR-025) of live executed traffic_limit actions, pooled over the slice's scored runs; checks without a measurement are skipped. Slices without such checks are omitted.

| Configuration | LLM | Fault | runs with traffic_limit | checks | shed_rate_429 (median [Q1; Q3]) |
|---|---|---|---|---|---|

## LLM cost per incident

| Configuration | LLM | Fault | runs with agent | tokens (median) | tokens (total) | cost, USD (median) | cost, USD (total) |
|---|---|---|---|---|---|---|---|
| full | claude-haiku | cpu_stress | 1 | 80699 | 80699 | 0.0659 | 0.0659 |
| full | claude-haiku | all | 1 | 80699 | 80699 | 0.0659 | 0.0659 |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed (scored) runs; errors / aborted = runs that ended in an infrastructure error or were stopped by the budget or the kill switch (counted, not scored). Detection latency = t_detect - t_inject. AC@k / MRR from the localizer ranking; in configuration (b) (no localizer) from the agent's final target as a ranking of length 1. Recovered share among runs where recovery is defined (not in (a) and dry-run (v)); 'by valid action' = recovered runs whose recovering action (the last executed action before t_recovered) is in Allowed(fault type), over the same runs; 'by correct action' = those of them whose recovering action also targets the ground-truth service (traffic_limit acts only on frontend, never a fault target, so it is never correct), over the same runs; MTTR = t_recovered - t_inject over recovered runs, the others right-censored at T_max_incident ('censored'). Collateral (U2), unsafe (U1-U3), E_C (on-target actions with op not in Allowed(fault type)), rollback success and U1 decisions are pooled shares over the slice's executed actions, on-target actions, rollbacks and policy-checked decisions. Escalated = share of scored runs handed to a human, by escalation reason. Cost over all runs with an LLM agent trace, scored or not (USD at the prices of configs/llms.yaml); tokens = uncached input + cache writes + cache reads + output. Configurations (a) and (g) use no LLM ('-') and are not in the cost table (the rules decider of (g) spends no tokens).

Pair integrity: 0 of 2 (scenario, seq) blocks were split across matrix invocations; 0 (scenario, configuration, LLM, seq) keys were recorded more than once (re-runs of error / aborted runs).
