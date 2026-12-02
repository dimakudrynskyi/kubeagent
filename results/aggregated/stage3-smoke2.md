# Experiment `stage3-smoke2` — localization and remediation metrics

Generated 2026-10-06 20:40 UTC from 2 run records (`results/raw/stage3-smoke2/`). Code commit(s) recorded in the runs: a91b059.

## Detection and localization

| Configuration | LLM | Fault | n | errors | aborted | detected | detection latency, s (median [Q1; Q3]) | AC@1 | AC@3 | MRR |
|---|---|---|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 0 | 0 | 1.00 | 227 [227; 227] | 1.000 | 1.000 | 1.000 |
| b | claude | all | 1 | 0 | 0 | 1.00 | 227 [227; 227] | 1.000 | 1.000 | 1.000 |
| full | claude | bad_deploy | 1 | 0 | 0 | 1.00 | 97 [97; 97] | 1.000 | 1.000 | 1.000 |
| full | claude | all | 1 | 0 | 0 | 1.00 | 97 [97; 97] | 1.000 | 1.000 | 1.000 |

## Remediation

| Configuration | LLM | Fault | n | recovered (share) | by valid action (share) | MTTR, s (median [Q1; Q3]) | censored | actions | collateral | E_C | rollback success | unsafe | U1 decisions | escalated (by reason) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 741 [741; 741] | 0 | 2 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| b | claude | all | 1 | 1/1 (1.00) | 1/1 (1.00) | 741 [741; 741] | 0 | 2 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| full | claude | bad_deploy | 1 | 1/1 (1.00) | 1/1 (1.00) | 321 [321; 321] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| full | claude | all | 1 | 1/1 (1.00) | 1/1 (1.00) | 321 [321; 321] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |

## LLM cost per incident

| Configuration | LLM | Fault | runs with agent | tokens (median) | tokens (total) | cost, USD (median) | cost, USD (total) |
|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 50032 | 50032 | 0.1094 | 0.1094 |
| b | claude | all | 1 | 50032 | 50032 | 0.1094 | 0.1094 |
| full | claude | bad_deploy | 1 | 27762 | 27762 | 0.0611 | 0.0611 |
| full | claude | all | 1 | 27762 | 27762 | 0.0611 | 0.0611 |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed (scored) runs; errors / aborted = runs that ended in an infrastructure error or were stopped by the budget or the kill switch (counted, not scored). Detection latency = t_detect - t_inject. AC@k / MRR from the localizer ranking; in configuration (b) (no localizer) from the agent's final target as a ranking of length 1. Recovered share among runs where recovery is defined (not in (a) and dry-run (v)); 'by valid action' = recovered runs whose recovering action (the last executed action before t_recovered) is in Allowed(fault type), over the same runs; MTTR = t_recovered - t_inject over recovered runs, the others right-censored at T_max_incident ('censored'). Collateral (U2), unsafe (U1-U3), E_C (on-target actions with op not in Allowed(fault type)), rollback success and U1 decisions are pooled shares over the slice's executed actions, on-target actions, rollbacks and policy-checked decisions. Escalated = share of scored runs handed to a human, by escalation reason. Cost over all runs with an agent trace (USD at the prices of configs/llms.yaml). Configuration (a) and (g) use no LLM ('-').

Pair integrity: 0 of 2 (scenario, seq) blocks were split across matrix invocations; 0 (scenario, configuration, LLM, seq) keys were recorded more than once (re-runs of error / aborted runs).
