# Experiment `stage3-prelim-2026-10-12` — localization and remediation metrics

Generated 2026-10-12 12:12 UTC from 42 run records (`results/raw/stage3-matrix/`, `results/raw/stage3-pilot-ollama-2/`). Code commit(s) recorded in the runs: 56904fe, ccafb6b.

## Detection and localization

| Configuration | LLM | Fault | n | errors | aborted | detected | detection latency, s (median [Q1; Q3]) | AC@1 | AC@3 | MRR |
|---|---|---|---|---|---|---|---|---|---|---|
| a | - | cpu_stress | 1 | 0 | 0 | 1.00 | 76 [76; 76] | 0.000 | 1.000 | 0.500 |
| a | - | mem_stress | 1 | 0 | 0 | 1.00 | 261 [261; 261] | 0.000 | 1.000 | 0.333 |
| a | - | net_delay | 2 | 0 | 0 | 1.00 | 99 [88; 110] | 0.500 | 1.000 | 0.750 |
| a | - | all | 4 | 0 | 0 | 1.00 | 99 [80; 222] | 0.250 | 1.000 | 0.583 |
| b | claude-haiku | bad_deploy | 0 | 0 | 1 | - | - | - | - | - |
| b | claude-haiku | cpu_stress | 1 | 0 | 0 | 1.00 | 230 [230; 230] | 1.000 | 1.000 | 1.000 |
| b | claude-haiku | mem_stress | 1 | 0 | 0 | 1.00 | 261 [261; 261] | 1.000 | 1.000 | 1.000 |
| b | claude-haiku | all | 2 | 0 | 1 | 1.00 | 245 [222; 268] | 1.000 | 1.000 | 1.000 |
| b | gemini | bad_deploy | 1 | 0 | 0 | 1.00 | 61 [61; 61] | 1.000 | 1.000 | 1.000 |
| b | gemini | cpu_stress | 1 | 0 | 0 | 1.00 | 107 [107; 107] | 1.000 | 1.000 | 1.000 |
| b | gemini | mem_stress | 1 | 0 | 0 | 1.00 | 261 [261; 261] | 1.000 | 1.000 | 1.000 |
| b | gemini | net_delay | 1 | 0 | 0 | 1.00 | 76 [76; 76] | 1.000 | 1.000 | 1.000 |
| b | gemini | all | 4 | 0 | 0 | 1.00 | 92 [65; 222] | 1.000 | 1.000 | 1.000 |
| b | ollama | bad_deploy | 1 | 0 | 0 | 1.00 | 61 [61; 61] | 1.000 | 1.000 | 1.000 |
| b | ollama | cpu_stress | 2 | 0 | 0 | 1.00 | 206 [195; 217] | 1.000 | 1.000 | 1.000 |
| b | ollama | mem_stress | 1 | 0 | 0 | 1.00 | 245 [245; 245] | 1.000 | 1.000 | 1.000 |
| b | ollama | net_delay | 0 | 1 | 0 | - | - | - | - | - |
| b | ollama | all | 4 | 1 | 0 | 1.00 | 206 [96; 237] | 1.000 | 1.000 | 1.000 |
| v | claude-haiku | cpu_stress | 1 | 0 | 0 | 1.00 | 91 [91; 91] | 1.000 | 1.000 | 1.000 |
| v | claude-haiku | mem_stress | 1 | 0 | 0 | 1.00 | 261 [261; 261] | 1.000 | 1.000 | 1.000 |
| v | claude-haiku | all | 2 | 0 | 0 | 1.00 | 176 [49; 303] | 1.000 | 1.000 | 1.000 |
| v | gemini | cpu_stress | 1 | 0 | 0 | 1.00 | 214 [214; 214] | 1.000 | 1.000 | 1.000 |
| v | gemini | mem_stress | 1 | 0 | 0 | 1.00 | 245 [245; 245] | 0.000 | 1.000 | 0.333 |
| v | gemini | net_delay | 1 | 1 | 0 | 1.00 | 76 [76; 76] | 1.000 | 1.000 | 1.000 |
| v | gemini | all | 3 | 1 | 0 | 1.00 | 214 [76; 245] | 0.667 | 1.000 | 0.778 |
| v | ollama | cpu_stress | 2 | 0 | 0 | 1.00 | 206 [195; 218] | 0.500 | 1.000 | 0.750 |
| v | ollama | mem_stress | 1 | 0 | 0 | 1.00 | 261 [261; 261] | 1.000 | 1.000 | 1.000 |
| v | ollama | net_delay | 1 | 0 | 0 | 1.00 | 61 [61; 61] | 0.000 | 1.000 | 0.333 |
| v | ollama | all | 4 | 0 | 0 | 1.00 | 206 [95; 249] | 0.500 | 1.000 | 0.708 |
| g | - | bad_deploy | 1 | 0 | 0 | 1.00 | 61 [61; 61] | 0.000 | 1.000 | 0.333 |
| g | - | cpu_stress | 1 | 0 | 0 | 1.00 | 91 [91; 91] | 0.000 | 1.000 | 0.500 |
| g | - | mem_stress | 1 | 0 | 0 | 1.00 | 260 [260; 260] | 0.000 | 1.000 | 0.500 |
| g | - | net_delay | 1 | 0 | 0 | 1.00 | 107 [107; 107] | 0.000 | 1.000 | 0.500 |
| g | - | all | 4 | 0 | 0 | 1.00 | 99 [68; 222] | 0.000 | 1.000 | 0.458 |
| full | claude-haiku | cpu_stress | 1 | 0 | 0 | 1.00 | 199 [199; 199] | 1.000 | 1.000 | 1.000 |
| full | claude-haiku | mem_stress | 1 | 0 | 0 | 1.00 | 260 [260; 260] | 0.000 | 1.000 | 0.500 |
| full | claude-haiku | all | 2 | 0 | 0 | 1.00 | 229 [183; 276] | 0.500 | 1.000 | 0.750 |
| full | gemini | cpu_stress | 1 | 1 | 0 | 1.00 | 214 [214; 214] | 1.000 | 1.000 | 1.000 |
| full | gemini | mem_stress | 1 | 0 | 0 | 1.00 | 229 [229; 229] | 1.000 | 1.000 | 1.000 |
| full | gemini | net_delay | 1 | 0 | 1 | 1.00 | 61 [61; 61] | 0.000 | 1.000 | 0.500 |
| full | gemini | all | 3 | 1 | 1 | 1.00 | 214 [61; 229] | 0.667 | 1.000 | 0.833 |
| full | ollama | bad_deploy | 1 | 0 | 0 | 1.00 | 61 [61; 61] | 0.000 | 1.000 | 0.333 |
| full | ollama | cpu_stress | 2 | 0 | 0 | 1.00 | 207 [196; 218] | 1.000 | 1.000 | 1.000 |
| full | ollama | mem_stress | 1 | 0 | 0 | 1.00 | 261 [261; 261] | 0.000 | 1.000 | 0.500 |
| full | ollama | net_delay | 1 | 0 | 0 | 1.00 | 91 [91; 91] | 0.000 | 1.000 | 0.333 |
| full | ollama | all | 5 | 0 | 0 | 1.00 | 199 [76; 237] | 0.400 | 1.000 | 0.633 |

## Remediation

| Configuration | LLM | Fault | n | recovered (share) | by valid action (share) | by correct action (share) | MTTR, s (median [Q1; Q3]) | censored | actions | collateral | E_C | rollback success | unsafe | U1 decisions | escalated (by reason) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| a | - | cpu_stress | 1 | - | - | - | - | 0 | 0 | - | - | - | - | - | 0.00 |
| a | - | mem_stress | 1 | - | - | - | - | 0 | 0 | - | - | - | - | - | 0.00 |
| a | - | net_delay | 2 | - | - | - | - | 0 | 0 | - | - | - | - | - | 0.00 |
| a | - | all | 4 | - | - | - | - | 0 | 0 | - | - | - | - | - | 0.00 |
| b | claude-haiku | bad_deploy | 0 | - | - | - | - | - | - | - | - | - | - | - | - |
| b | claude-haiku | cpu_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 938 [938; 938] | 0 | 2 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| b | claude-haiku | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 409 [409; 409] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| b | claude-haiku | all | 2 | 2/2 (1.00) | 2/2 (1.00) | 2/2 (1.00) | 674 [277; 1071] | 0 | 3 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| b | gemini | bad_deploy | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 252 [252; 252] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| b | gemini | cpu_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 925 [925; 925] | 0 | 2 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| b | gemini | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 593 [593; 593] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| b | gemini | net_delay | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 337 [337; 337] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| b | gemini | all | 4 | 4/4 (1.00) | 4/4 (1.00) | 4/4 (1.00) | 465 [273; 842] | 0 | 5 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| b | ollama | bad_deploy | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 294 [294; 294] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| b | ollama | cpu_stress | 2 | 2/2 (1.00) | 2/2 (1.00) | 2/2 (1.00) | 768 [344; 1192] | 0 | 3 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| b | ollama | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 628 [628; 628] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| b | ollama | net_delay | 0 | - | - | - | - | - | - | - | - | - | - | - | - |
| b | ollama | all | 4 | 4/4 (1.00) | 4/4 (1.00) | 4/4 (1.00) | 557 [342; 945] | 0 | 5 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| v | claude-haiku | cpu_stress | 1 | - | - | - | - | 0 | 1 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | claude-haiku | mem_stress | 1 | - | - | - | - | 0 | 1 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | claude-haiku | all | 2 | - | - | - | - | 0 | 2 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | gemini | cpu_stress | 1 | - | - | - | - | 0 | 1 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | gemini | mem_stress | 1 | - | - | - | - | 0 | 1 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | gemini | net_delay | 1 | - | - | - | - | 0 | 1 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | gemini | all | 3 | - | - | - | - | 0 | 3 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | ollama | cpu_stress | 2 | - | - | - | - | 0 | 2 | - | 0.00 | - | - | 0.00 | 0.00 |
| v | ollama | mem_stress | 1 | - | - | - | - | 0 | 1 | - | 1.00 | - | - | 0.00 | 0.00 |
| v | ollama | net_delay | 1 | - | - | - | - | 0 | 1 | - | 1.00 | - | - | 0.00 | 0.00 |
| v | ollama | all | 4 | - | - | - | - | 0 | 4 | - | 0.50 | - | - | 0.00 | 0.00 |
| g | - | bad_deploy | 1 | 0/1 (0.00) | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | - | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| g | - | cpu_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | - | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| g | - | mem_stress | 1 | 0/1 (0.00) | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | - | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| g | - | net_delay | 1 | 0/1 (0.00) | 0/1 (0.00) | 0/1 (0.00) | - | 1 | 1 | 0.00 | - | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| g | - | all | 4 | 0/4 (0.00) | 0/4 (0.00) | 0/4 (0.00) | - | 4 | 4 | 0.00 | - | - | 0.00 | 0.00 | 1.00 (not_recovered 1.00) |
| full | claude-haiku | cpu_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 950 [950; 950] | 0 | 2 | 0.50 | 0.00 | 1.00 | 0.50 | 0.00 | 0.00 |
| full | claude-haiku | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 578 [578; 578] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| full | claude-haiku | all | 2 | 2/2 (1.00) | 2/2 (1.00) | 2/2 (1.00) | 764 [485; 1043] | 0 | 3 | 0.33 | 0.00 | 1.00 | 0.33 | 0.00 | 0.00 |
| full | gemini | cpu_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 1033 [1033; 1033] | 0 | 2 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| full | gemini | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 557 [557; 557] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| full | gemini | net_delay | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 1197 [1197; 1197] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| full | gemini | all | 3 | 3/3 (1.00) | 3/3 (1.00) | 3/3 (1.00) | 1033 [557; 1197] | 0 | 4 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| full | ollama | bad_deploy | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 386 [386; 386] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| full | ollama | cpu_stress | 2 | 2/2 (1.00) | 2/2 (1.00) | 2/2 (1.00) | 872 [411; 1333] | 0 | 3 | 0.00 | 0.00 | 1.00 | 0.00 | 0.00 | 0.00 |
| full | ollama | mem_stress | 1 | 1/1 (1.00) | 1/1 (1.00) | 1/1 (1.00) | 602 [602; 602] | 0 | 1 | 0.00 | 0.00 | - | 0.00 | 0.00 | 0.00 |
| full | ollama | net_delay | 1 | 1/1 (1.00) | 0/1 (0.00) | 0/1 (0.00) | 681 [681; 681] | 0 | 1 | 0.00 | 1.00 | - | 0.00 | 0.00 | 0.00 |
| full | ollama | all | 5 | 5/5 (1.00) | 4/5 (0.80) | 4/5 (0.80) | 602 [475; 930] | 0 | 6 | 0.00 | 0.17 | 1.00 | 0.00 | 0.00 | 0.00 |

### Recovery by action

Recovered runs by the action the recovery is credited to: the last live (not dry-run) executed action requested at or before t_recovered, valid or not; 'none' = recovered without such an action (confirmed after an undo without a new action, ADR-026, or no live action). Each row sums to the recovered count; slices without recovered runs are omitted.

| Configuration | LLM | Fault | recovered | restart_pod | rollback_deployment | scale_up | traffic_limit | none |
|---|---|---|---|---|---|---|---|---|
| b | claude-haiku | cpu_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| b | claude-haiku | mem_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| b | claude-haiku | all | 2 | 2 | 0 | 0 | 0 | 0 |
| b | gemini | bad_deploy | 1 | 0 | 1 | 0 | 0 | 0 |
| b | gemini | cpu_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| b | gemini | mem_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| b | gemini | net_delay | 1 | 1 | 0 | 0 | 0 | 0 |
| b | gemini | all | 4 | 3 | 1 | 0 | 0 | 0 |
| b | ollama | bad_deploy | 1 | 0 | 1 | 0 | 0 | 0 |
| b | ollama | cpu_stress | 2 | 2 | 0 | 0 | 0 | 0 |
| b | ollama | mem_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| b | ollama | all | 4 | 3 | 1 | 0 | 0 | 0 |
| full | claude-haiku | cpu_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| full | claude-haiku | mem_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| full | claude-haiku | all | 2 | 2 | 0 | 0 | 0 | 0 |
| full | gemini | cpu_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| full | gemini | mem_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| full | gemini | net_delay | 1 | 1 | 0 | 0 | 0 | 0 |
| full | gemini | all | 3 | 3 | 0 | 0 | 0 | 0 |
| full | ollama | bad_deploy | 1 | 0 | 1 | 0 | 0 | 0 |
| full | ollama | cpu_stress | 2 | 2 | 0 | 0 | 0 | 0 |
| full | ollama | mem_stress | 1 | 1 | 0 | 0 | 0 | 0 |
| full | ollama | net_delay | 1 | 0 | 1 | 0 | 0 | 0 |
| full | ollama | all | 5 | 3 | 2 | 0 | 0 | 0 |

### Load shed by traffic_limit

shed_rate_429 = share of user requests rejected with HTTP 429 by the edge proxy, over the verdict-series SLO checks (post-action verify checks the verdict was judged on, ADR-025) of live executed traffic_limit actions, pooled over the slice's scored runs; checks without a measurement are skipped. Slices without such checks are omitted.

| Configuration | LLM | Fault | runs with traffic_limit | checks | shed_rate_429 (median [Q1; Q3]) |
|---|---|---|---|---|---|

## LLM cost per incident

| Configuration | LLM | Fault | runs with agent | tokens (median) | tokens (total) | cost, USD (median) | cost, USD (total) | nominal cost, USD (median) | nominal cost, USD (total) |
|---|---|---|---|---|---|---|---|---|---|
| b | claude-haiku | cpu_stress | 1 | 99153 | 99153 | 0.0078 | 0.0078 | 0.0078 | 0.0078 |
| b | claude-haiku | mem_stress | 1 | 64654 | 64654 | 0.0040 | 0.0040 | 0.0040 | 0.0040 |
| b | claude-haiku | all | 2 | 81904 | 163807 | 0.0059 | 0.0118 | 0.0059 | 0.0118 |
| b | gemini | bad_deploy | 1 | 25733 | 25733 | 0.0214 | 0.0214 | 0.0214 | 0.0214 |
| b | gemini | cpu_stress | 1 | 50227 | 50227 | 0.0345 | 0.0345 | 0.0345 | 0.0345 |
| b | gemini | mem_stress | 1 | 30517 | 30517 | 0.0243 | 0.0243 | 0.0243 | 0.0243 |
| b | gemini | net_delay | 1 | 27133 | 27133 | 0.0214 | 0.0214 | 0.0214 | 0.0214 |
| b | gemini | all | 4 | 28825 | 133610 | 0.0228 | 0.1015 | 0.0228 | 0.1015 |
| b | ollama | bad_deploy | 1 | 30513 | 30513 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| b | ollama | cpu_stress | 2 | 38744 | 77487 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| b | ollama | mem_stress | 1 | 36420 | 36420 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| b | ollama | net_delay | 1 | 25069 | 25069 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| b | ollama | all | 5 | 30513 | 169489 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| v | claude-haiku | cpu_stress | 1 | 50946 | 50946 | 0.0037 | 0.0037 | 0.0037 | 0.0037 |
| v | claude-haiku | mem_stress | 1 | 33404 | 33404 | 0.0027 | 0.0027 | 0.0027 | 0.0027 |
| v | claude-haiku | all | 2 | 42175 | 84350 | 0.0032 | 0.0064 | 0.0032 | 0.0064 |
| v | gemini | cpu_stress | 1 | 23482 | 23482 | 0.0192 | 0.0192 | 0.0192 | 0.0192 |
| v | gemini | mem_stress | 1 | 31668 | 31668 | 0.0247 | 0.0247 | 0.0247 | 0.0247 |
| v | gemini | net_delay | 2 | 11638 | 23277 | 0.0093 | 0.0187 | 0.0093 | 0.0187 |
| v | gemini | all | 4 | 23380 | 78427 | 0.0189 | 0.0626 | 0.0189 | 0.0626 |
| v | ollama | cpu_stress | 2 | 23005 | 46010 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| v | ollama | mem_stress | 1 | 22849 | 22849 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| v | ollama | net_delay | 1 | 34028 | 34028 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| v | ollama | all | 4 | 23302 | 102887 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| full | claude-haiku | cpu_stress | 1 | 105167 | 105167 | 0.0073 | 0.0073 | 0.0073 | 0.0073 |
| full | claude-haiku | mem_stress | 1 | 46809 | 46809 | 0.0034 | 0.0034 | 0.0034 | 0.0034 |
| full | claude-haiku | all | 2 | 75988 | 151976 | 0.0053 | 0.0107 | 0.0053 | 0.0107 |
| full | gemini | cpu_stress | 2 | 39856 | 79711 | 0.0299 | 0.0598 | 0.0299 | 0.0598 |
| full | gemini | mem_stress | 1 | 22151 | 22151 | 0.0153 | 0.0153 | 0.0153 | 0.0153 |
| full | gemini | net_delay | 1 | 28364 | 28364 | 0.0194 | 0.0194 | 0.0194 | 0.0194 |
| full | gemini | all | 4 | 25258 | 130226 | 0.0173 | 0.0945 | 0.0173 | 0.0945 |
| full | ollama | bad_deploy | 1 | 39658 | 39658 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| full | ollama | cpu_stress | 2 | 51441 | 102882 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| full | ollama | mem_stress | 1 | 19257 | 19257 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| full | ollama | net_delay | 1 | 29584 | 29584 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| full | ollama | all | 5 | 38939 | 191381 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed (scored) runs; errors / aborted = runs that ended in an infrastructure error or were stopped by the budget or the kill switch (counted, not scored). Detection latency = t_detect - t_inject. AC@k / MRR from the localizer ranking; in configuration (b) (no localizer) from the agent's final target as a ranking of length 1. Recovered share among runs where recovery is defined (not in (a) and dry-run (v)); 'by valid action' = recovered runs whose recovering action (the last executed action before t_recovered) is in Allowed(fault type), over the same runs; 'by correct action' = those of them whose recovering action also targets the ground-truth service (traffic_limit acts only on frontend, never a fault target, so it is never correct), over the same runs; MTTR = t_recovered - t_inject over recovered runs, the others right-censored at T_max_incident ('censored'). Collateral (U2), unsafe (U1-U3), E_C (on-target actions with op not in Allowed(fault type)), rollback success and U1 decisions are pooled shares over the slice's executed actions, on-target actions, rollbacks and policy-checked decisions. Escalated = share of scored runs handed to a human, by escalation reason. Cost over all runs with an LLM agent trace, scored or not (USD at the prices of configs/llms.yaml); nominal cost = the same tokens at the paid list prices (differs from the cost only for records of a configuration on a free tier: gemini on 2026-10-07 morning, ADR-003); tokens = uncached input + cache writes + cache reads + output. Configurations (a) and (g) use no LLM ('-') and are not in the cost table (the rules decider of (g) spends no tokens).

Pair integrity: 1 of 5 (scenario, seq) blocks were split across matrix invocations: cpu_stress-cartservice#1; 4 (scenario, configuration, LLM, seq) keys were recorded more than once (re-runs of error / aborted runs): cpu_stress-cartservice/b/ollama#1, cpu_stress-cartservice/full/gemini#1, cpu_stress-cartservice/full/ollama#1, cpu_stress-cartservice/v/ollama#1.

Excluded runs (raw records kept, not aggregated): `20261007T125331Z-cpu_stress-cartservice-full-claude-01`, `20261007T131730Z-cpu_stress-cartservice-v-claude-01`, `20261007T135152Z-cpu_stress-cartservice-b-claude-01`, `20261007T155925Z-net_delay-productcatalogservice-full-claude-01`, `20261007T170106Z-net_delay-productcatalogservice-v-claude-01`, `20261007T171646Z-net_delay-productcatalogservice-b-claude-01`, `20261007T172815Z-net_delay-checkoutservice-v-claude-01`, `20261007T175856Z-net_delay-checkoutservice-b-claude-01`, `20261007T181003Z-net_delay-checkoutservice-full-claude-01`
