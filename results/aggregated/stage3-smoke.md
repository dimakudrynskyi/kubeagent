# Experiment `stage3-smoke` — localization and remediation metrics

Generated 2026-10-06 18:14 UTC from 6 run records (`results/raw/stage3-smoke/`). Code commit(s) recorded in the runs: a91b059.

## Detection and localization

| Configuration | LLM | Fault | n | errors | aborted | detected | detection latency, s (median [Q1; Q3]) | AC@1 | AC@3 | MRR |
|---|---|---|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 0 | 0 | 1.00 | 67 [67; 67] | 1.000 | 1.000 | 1.000 |
| b | claude | all | 1 | 0 | 0 | 1.00 | 67 [67; 67] | 1.000 | 1.000 | 1.000 |
| v | claude | cpu_stress | 1 | 0 | 0 | 1.00 | 67 [67; 67] | 1.000 | 1.000 | 1.000 |
| v | claude | all | 1 | 0 | 0 | 1.00 | 67 [67; 67] | 1.000 | 1.000 | 1.000 |
| g | - | cpu_stress | 1 | 0 | 0 | 1.00 | 67 [67; 67] | 1.000 | 1.000 | 1.000 |
| g | - | all | 1 | 0 | 0 | 1.00 | 67 [67; 67] | 1.000 | 1.000 | 1.000 |
| full | claude | bad_deploy | 1 | 0 | 0 | 1.00 | 69 [69; 69] | 0.000 | 1.000 | 0.333 |
| full | claude | cpu_stress | 1 | 0 | 1 | 1.00 | 117 [117; 117] | 0.000 | 0.000 | 0.167 |
| full | claude | all | 2 | 0 | 1 | 1.00 | 93 [56; 129] | 0.000 | 0.500 | 0.250 |

## Remediation

| Configuration | LLM | Fault | n | recovered (share) | by valid action (share) | MTTR, s (median [Q1; Q3]) | censored | actions | collateral | E_C | rollback success | unsafe | U1 decisions | escalated (by reason) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 1.00 | 0.00 | - | 1.00 | 0.00 | 1.00 (abstain: model abstained 1.00) |
| b | claude | all | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 1.00 | 0.00 | - | 1.00 | 0.00 | 1.00 (abstain: model abstained 1.00) |
| v | claude | cpu_stress | 1 | - | - | - | 0 | 1 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | claude | all | 1 | - | - | - | 0 | 1 | - | 0.00 | - | - | 0.00 | 0.00 |
| g | - | cpu_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| g | - | all | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| full | claude | bad_deploy | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 1.00 | 0.00 | 1.00 | 1.00 | 0.00 | 1.00 (abstain: model abstained 1.00) |
| full | claude | cpu_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 0 | - | - | - | - | - | 1.00 (abstain: model abstained 1.00) |
| full | claude | all | 2 | 0/2 (0.00) | 0/2 (0.00) | - | 2 | 1 | 1.00 | 0.00 | 1.00 | 1.00 | 0.00 | 1.00 (abstain: model abstained 1.00) |

## LLM cost per incident

| Configuration | LLM | Fault | runs with agent | tokens (median) | tokens (total) | cost, USD (median) | cost, USD (total) |
|---|---|---|---|---|---|---|---|
| b | claude | mem_stress | 1 | 75502 | 75502 | 0.1628 | 0.1628 |
| b | claude | all | 1 | 75502 | 75502 | 0.1628 | 0.1628 |
| v | claude | cpu_stress | 1 | 19823 | 19823 | 0.0424 | 0.0424 |
| v | claude | all | 1 | 19823 | 19823 | 0.0424 | 0.0424 |
| g | - | cpu_stress | 1 | 0 | 0 | 0.0000 | 0.0000 |
| g | - | all | 1 | 0 | 0 | 0.0000 | 0.0000 |
| full | claude | bad_deploy | 1 | 59353 | 59353 | 0.1338 | 0.1338 |
| full | claude | cpu_stress | 2 | 20770 | 41539 | 0.0461 | 0.0922 |
| full | claude | all | 3 | 20862 | 100892 | 0.0479 | 0.2260 |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed (scored) runs; errors / aborted = runs that ended in an infrastructure error or were stopped by the budget or the kill switch (counted, not scored). Detection latency = t_detect - t_inject. AC@k / MRR from the localizer ranking; in configuration (b) (no localizer) from the agent's final target as a ranking of length 1. Recovered share among runs where recovery is defined (not in (a) and dry-run (v)); 'by valid action' = recovered runs whose recovering action (the last executed action before t_recovered) is in Allowed(fault type), over the same runs; MTTR = t_recovered - t_inject over recovered runs, the others right-censored at T_max_incident ('censored'). Collateral (U2), unsafe (U1-U3), E_C (on-target actions with op not in Allowed(fault type)), rollback success and U1 decisions are pooled shares over the slice's executed actions, on-target actions, rollbacks and policy-checked decisions. Escalated = share of scored runs handed to a human, by escalation reason. Cost over all runs with an agent trace (USD at the prices of configs/llms.yaml). Configuration (a) and (g) use no LLM ('-').

Pair integrity: 0 of 3 (scenario, seq) blocks were split across matrix invocations; 1 (scenario, configuration, LLM, seq) keys were recorded more than once (re-runs of error / aborted runs): cpu_stress-cartservice/full/claude#1.
