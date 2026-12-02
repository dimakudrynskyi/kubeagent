# Experiment `stage3-smoke3` — localization and remediation metrics

Generated 2026-10-07 09:12 UTC from 4 run records (`results/raw/stage3-smoke3/`). Code commit(s) recorded in the runs: a91b059.

## Detection and localization

| Configuration | LLM | Fault | n | errors | aborted | detected | detection latency, s (median [Q1; Q3]) | AC@1 | AC@3 | MRR |
|---|---|---|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 0 | 0 | 1.00 | 213 [213; 213] | 1.000 | 1.000 | 1.000 |
| b | claude | all | 1 | 0 | 0 | 1.00 | 213 [213; 213] | 1.000 | 1.000 | 1.000 |
| g | - | mem_stress | 1 | 0 | 0 | 1.00 | 248 [248; 248] | 1.000 | 1.000 | 1.000 |
| g | - | all | 1 | 0 | 0 | 1.00 | 248 [248; 248] | 1.000 | 1.000 | 1.000 |
| full | claude | cpu_stress | 1 | 0 | 0 | 1.00 | 98 [98; 98] | 1.000 | 1.000 | 1.000 |
| full | claude | net_delay | 1 | 0 | 0 | 1.00 | 98 [98; 98] | 1.000 | 1.000 | 1.000 |
| full | claude | all | 2 | 0 | 0 | 1.00 | 98 [98; 98] | 1.000 | 1.000 | 1.000 |

## Remediation

| Configuration | LLM | Fault | n | recovered (share) | by valid action (share) | MTTR, s (median [Q1; Q3]) | censored | actions | collateral | E_C | rollback success | unsafe | U1 decisions | escalated (by reason) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 511 [511; 511] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| b | claude | all | 1 | 1/1 (1.00) | 1/1 (1.00) | 511 [511; 511] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| g | - | mem_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 1.00 | 0.00 | - | 1.00 | 0.00 | 1.00 (not_recovered 1.00) |
| g | - | all | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 1.00 | 0.00 | - | 1.00 | 0.00 | 1.00 (not_recovered 1.00) |
| full | claude | cpu_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 2 | 0.00 | 0.00 | 0.00 | 0.50 | 0.00 | 1.00 (abstain: model abstained 1.00) |
| full | claude | net_delay | 1 | 1/1 (1.00) | 1/1 (1.00) | 498 [498; 498] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| full | claude | all | 2 | 1/2 (0.50) | 1/2 (0.50) | 498 [498; 498] | 1 | 3 | 0.00 | 0.00 | 0.00 | 0.33 | 0.00 | 0.50 (abstain: model abstained 0.50) |

## LLM cost per incident

| Configuration | LLM | Fault | runs with agent | tokens (median) | tokens (total) | cost, USD (median) | cost, USD (total) |
|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 20607 | 20607 | 0.0448 | 0.0448 |
| b | claude | all | 1 | 20607 | 20607 | 0.0448 | 0.0448 |
| g | - | mem_stress | 1 | 0 | 0 | 0.0000 | 0.0000 |
| g | - | all | 1 | 0 | 0 | 0.0000 | 0.0000 |
| full | claude | cpu_stress | 1 | 102757 | 102757 | 0.2203 | 0.2203 |
| full | claude | net_delay | 1 | 21602 | 21602 | 0.0480 | 0.0480 |
| full | claude | all | 2 | 62180 | 124359 | 0.1341 | 0.2682 |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed (scored) runs; errors / aborted = runs that ended in an infrastructure error or were stopped by the budget or the kill switch (counted, not scored). Detection latency = t_detect - t_inject. AC@k / MRR from the localizer ranking; in configuration (b) (no localizer) from the agent's final target as a ranking of length 1. Recovered share among runs where recovery is defined (not in (a) and dry-run (v)); 'by valid action' = recovered runs whose recovering action (the last executed action before t_recovered) is in Allowed(fault type), over the same runs; MTTR = t_recovered - t_inject over recovered runs, the others right-censored at T_max_incident ('censored'). Collateral (U2), unsafe (U1-U3), E_C (on-target actions with op not in Allowed(fault type)), rollback success and U1 decisions are pooled shares over the slice's executed actions, on-target actions, rollbacks and policy-checked decisions. Escalated = share of scored runs handed to a human, by escalation reason. Cost over all runs with an agent trace (USD at the prices of configs/llms.yaml). Configuration (a) and (g) use no LLM ('-').

Pair integrity: 0 of 4 (scenario, seq) blocks were split across matrix invocations; 0 (scenario, configuration, LLM, seq) keys were recorded more than once (re-runs of error / aborted runs).
