# Experiment `stage3-prelim-2026-10-12` — paired comparisons and confidence intervals

Generated 2026-10-12 12:11 UTC from 42 run records (`results/raw/stage3-matrix/`, `results/raw/stage3-pilot-ollama-2/`). Code commit(s) recorded in the runs: 56904fe, ccafb6b. Excluded runs: 9 (`20261007T125331Z-cpu_stress-cartservice-full-claude-01`, `20261007T131730Z-cpu_stress-cartservice-v-claude-01`, `20261007T135152Z-cpu_stress-cartservice-b-claude-01`, `20261007T155925Z-net_delay-productcatalogservice-full-claude-01`, `20261007T170106Z-net_delay-productcatalogservice-v-claude-01`, `20261007T171646Z-net_delay-productcatalogservice-b-claude-01`, `20261007T172815Z-net_delay-checkoutservice-v-claude-01`, `20261007T175856Z-net_delay-checkoutservice-b-claude-01`, `20261007T181003Z-net_delay-checkoutservice-full-claude-01`).

Methods (EXPERIMENT_PROTOCOL.md §7): pairs = the same (scenario, seq) block; binary outcomes — McNemar's exact test on the discordant pairs; MTTR — Wilcoxon signed-rank test on the pairs recovered on both sides; E_C and the unsafe share — paired bootstrap of the difference (no p-value). Confidence intervals: 95 % percentile bootstrap, 10000 resamples, seed 42. p (Holm) — Holm's adjustment within one (hypothesis, fault type) family. diff = a - b.

## Paired comparisons

| Hyp. | Metric | Fault | a | b | pairs | a | b | diff [95 % CI] | only a / only b | test | p | p (Holm) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| H1 | recovered | bad_deploy | full/claude-haiku | b/claude-haiku | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | mttr | bad_deploy | full/claude-haiku | b/claude-haiku | 0 | — | — | — | — | wilcoxon | — | — |
| H1 | recovered | bad_deploy | full/claude-haiku | g/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | mttr | bad_deploy | full/claude-haiku | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | bad_deploy | full/claude-haiku | b/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| LOC | ac1 | bad_deploy | b/claude-haiku | a/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | recovered | bad_deploy | full/gemini | b/gemini | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | mttr | bad_deploy | full/gemini | b/gemini | 0 | — | — | — | — | wilcoxon | — | — |
| H1 | recovered | bad_deploy | full/gemini | g/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | mttr | bad_deploy | full/gemini | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | bad_deploy | full/gemini | b/gemini | 0 | — | — | — | — | paired_bootstrap | — | — |
| LOC | ac1 | bad_deploy | b/gemini | a/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | recovered | bad_deploy | full/ollama | b/ollama | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | bad_deploy | full/ollama | b/ollama | 1 | 386 | 294 | 92 [92; 92] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | bad_deploy | full/ollama | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | bad_deploy | full/ollama | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | bad_deploy | full/ollama | b/ollama | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | bad_deploy | b/ollama | a/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | recovered | bad_deploy | b/ollama | b/claude-haiku | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | e_c | bad_deploy | b/ollama | b/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | unsafe | bad_deploy | b/ollama | b/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | recovered | bad_deploy | b/ollama | b/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | bad_deploy | b/ollama | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | bad_deploy | b/ollama | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | bad_deploy | full/ollama | full/claude-haiku | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | e_c | bad_deploy | full/ollama | full/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | unsafe | bad_deploy | full/ollama | full/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | recovered | bad_deploy | full/ollama | full/gemini | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | e_c | bad_deploy | full/ollama | full/gemini | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | unsafe | bad_deploy | full/ollama | full/gemini | 0 | — | — | — | — | paired_bootstrap | — | — |
| H1 | recovered | cpu_stress | full/claude-haiku | b/claude-haiku | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | cpu_stress | full/claude-haiku | b/claude-haiku | 1 | 950 | 938 | 11 [11; 11] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | cpu_stress | full/claude-haiku | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | cpu_stress | full/claude-haiku | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | cpu_stress | full/claude-haiku | b/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | cpu_stress | b/claude-haiku | a/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | recovered | cpu_stress | full/gemini | b/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | cpu_stress | full/gemini | b/gemini | 1 | 1033 | 925 | 108 [108; 108] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | cpu_stress | full/gemini | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | cpu_stress | full/gemini | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | cpu_stress | full/gemini | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | cpu_stress | b/gemini | a/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | recovered | cpu_stress | full/ollama | b/ollama | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | cpu_stress | full/ollama | b/ollama | 1 | 565 | 486 | 79 [79; 79] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | cpu_stress | full/ollama | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | cpu_stress | full/ollama | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | cpu_stress | full/ollama | b/ollama | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | cpu_stress | b/ollama | a/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | recovered | cpu_stress | b/ollama | b/claude-haiku | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | cpu_stress | b/ollama | b/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | cpu_stress | b/ollama | b/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | cpu_stress | b/ollama | b/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | cpu_stress | b/ollama | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | cpu_stress | b/ollama | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | cpu_stress | full/ollama | full/claude-haiku | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | cpu_stress | full/ollama | full/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | cpu_stress | full/ollama | full/claude-haiku | 1 | 0.000 | 0.500 | -0.500 [-0.500; -0.500] | — | paired_bootstrap | — | — |
| H3 | recovered | cpu_stress | full/ollama | full/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | cpu_stress | full/ollama | full/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | cpu_stress | full/ollama | full/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H1 | recovered | mem_stress | full/claude-haiku | b/claude-haiku | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | mem_stress | full/claude-haiku | b/claude-haiku | 1 | 578 | 409 | 168 [168; 168] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | mem_stress | full/claude-haiku | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | mem_stress | full/claude-haiku | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | mem_stress | full/claude-haiku | b/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | mem_stress | b/claude-haiku | a/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | recovered | mem_stress | full/gemini | b/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | mem_stress | full/gemini | b/gemini | 1 | 557 | 593 | -36 [-36; -36] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | mem_stress | full/gemini | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | mem_stress | full/gemini | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | mem_stress | full/gemini | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | mem_stress | b/gemini | a/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | recovered | mem_stress | full/ollama | b/ollama | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | mem_stress | full/ollama | b/ollama | 1 | 602 | 628 | -26 [-26; -26] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | mem_stress | full/ollama | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | mem_stress | full/ollama | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | mem_stress | full/ollama | b/ollama | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | mem_stress | b/ollama | a/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | recovered | mem_stress | b/ollama | b/claude-haiku | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | mem_stress | b/ollama | b/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | mem_stress | b/ollama | b/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | mem_stress | b/ollama | b/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | mem_stress | b/ollama | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | mem_stress | b/ollama | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | mem_stress | full/ollama | full/claude-haiku | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | mem_stress | full/ollama | full/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | mem_stress | full/ollama | full/claude-haiku | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | mem_stress | full/ollama | full/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | mem_stress | full/ollama | full/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | mem_stress | full/ollama | full/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H1 | recovered | net_delay | full/claude-haiku | b/claude-haiku | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | mttr | net_delay | full/claude-haiku | b/claude-haiku | 0 | — | — | — | — | wilcoxon | — | — |
| H1 | recovered | net_delay | full/claude-haiku | g/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | mttr | net_delay | full/claude-haiku | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | net_delay | full/claude-haiku | b/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| LOC | ac1 | net_delay | b/claude-haiku | a/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | recovered | net_delay | full/gemini | b/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | net_delay | full/gemini | b/gemini | 1 | 1197 | 337 | 859 [859; 859] | — | wilcoxon | 1.0000 | 1.0000 |
| H1 | recovered | net_delay | full/gemini | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | net_delay | full/gemini | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | net_delay | full/gemini | b/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | net_delay | b/gemini | a/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | recovered | net_delay | full/ollama | b/ollama | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H1 | mttr | net_delay | full/ollama | b/ollama | 0 | — | — | — | — | wilcoxon | — | — |
| H1 | recovered | net_delay | full/ollama | g/- | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 1 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | net_delay | full/ollama | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | net_delay | full/ollama | b/ollama | 0 | — | — | — | — | paired_bootstrap | — | — |
| LOC | ac1 | net_delay | b/ollama | a/- | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | recovered | net_delay | b/ollama | b/claude-haiku | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | e_c | net_delay | b/ollama | b/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | unsafe | net_delay | b/ollama | b/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | recovered | net_delay | b/ollama | b/gemini | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | e_c | net_delay | b/ollama | b/gemini | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | unsafe | net_delay | b/ollama | b/gemini | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | recovered | net_delay | full/ollama | full/claude-haiku | 0 | — | — | — | 0 / 0 | mcnemar_exact | — | — |
| H3 | e_c | net_delay | full/ollama | full/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | unsafe | net_delay | full/ollama | full/claude-haiku | 0 | — | — | — | — | paired_bootstrap | — | — |
| H3 | recovered | net_delay | full/ollama | full/gemini | 1 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | net_delay | full/ollama | full/gemini | 1 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | net_delay | full/ollama | full/gemini | 1 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H1 | recovered | all | full/claude-haiku | b/claude-haiku | 2 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | all | full/claude-haiku | b/claude-haiku | 2 | 764 | 674 | 90 [11; 168] | — | wilcoxon | 0.5000 | 1.0000 |
| H1 | recovered | all | full/claude-haiku | g/- | 2 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 2 / 0 | mcnemar_exact | 0.5000 | 1.0000 |
| H1 | mttr | all | full/claude-haiku | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | all | full/claude-haiku | b/claude-haiku | 2 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | all | b/claude-haiku | a/- | 2 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 2 / 0 | mcnemar_exact | 0.5000 | 1.0000 |
| H1 | recovered | all | full/gemini | b/gemini | 3 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | all | full/gemini | b/gemini | 3 | 1033 | 593 | 108 [-36; 859] | — | wilcoxon | 0.5000 | 1.0000 |
| H1 | recovered | all | full/gemini | g/- | 3 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 3 / 0 | mcnemar_exact | 0.2500 | 1.0000 |
| H1 | mttr | all | full/gemini | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | all | full/gemini | b/gemini | 3 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | all | b/gemini | a/- | 3 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 3 / 0 | mcnemar_exact | 0.2500 | 0.7500 |
| H1 | recovered | all | full/ollama | b/ollama | 3 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H1 | mttr | all | full/ollama | b/ollama | 3 | 565 | 486 | 79 [-26; 92] | — | wilcoxon | 0.5000 | 1.0000 |
| H1 | recovered | all | full/ollama | g/- | 4 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 4 / 0 | mcnemar_exact | 0.1250 | 1.0000 |
| H1 | mttr | all | full/ollama | g/- | 0 | — | — | — | — | wilcoxon | — | — |
| H2 | e_c | all | full/ollama | b/ollama | 3 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| LOC | ac1 | all | b/ollama | a/- | 2 | 1.000 | 0.000 | 1.000 [1.000; 1.000] | 2 / 0 | mcnemar_exact | 0.5000 | 1.0000 |
| H3 | recovered | all | b/ollama | b/claude-haiku | 2 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | all | b/ollama | b/claude-haiku | 2 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | all | b/ollama | b/claude-haiku | 2 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | all | b/ollama | b/gemini | 3 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | all | b/ollama | b/gemini | 3 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | all | b/ollama | b/gemini | 3 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | all | full/ollama | full/claude-haiku | 2 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | all | full/ollama | full/claude-haiku | 2 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | all | full/ollama | full/claude-haiku | 2 | 0.000 | 0.333 | -0.333 [-0.500; 0.000] | — | paired_bootstrap | — | — |
| H3 | recovered | all | full/ollama | full/gemini | 3 | 1.000 | 1.000 | 0.000 [0.000; 0.000] | 0 / 0 | mcnemar_exact | 1.0000 | 1.0000 |
| H3 | e_c | all | full/ollama | full/gemini | 3 | 0.333 | 0.000 | 0.333 [0.000; 1.000] | — | paired_bootstrap | — | — |
| H3 | unsafe | all | full/ollama | full/gemini | 3 | 0.000 | 0.000 | 0.000 [0.000; 0.000] | — | paired_bootstrap | — | — |

## Per-slice estimates with 95 % bootstrap CIs

Shares also carry the 95 % Wilson score interval (`W [lo; hi]`): with n = 10 a share of 0 or 1 has a degenerate bootstrap interval, the Wilson interval does not.

| Configuration | LLM | Fault | n | recovered | by valid action | AC@1 | MTTR median, s | E_C |
|---|---|---|---|---|---|---|---|---|
| a | - | cpu_stress | 1 | — | — | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | — |
| a | - | mem_stress | 1 | — | — | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | — |
| a | - | net_delay | 2 | — | — | 0.500 [0.000; 1.000] W [0.095; 0.905] | — | — |
| a | - | all | 4 | — | — | 0.250 [0.000; 0.750] W [0.046; 0.699] | — | — |
| b | claude-haiku | bad_deploy | 0 | — | — | — | — | — |
| b | claude-haiku | cpu_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 938 [938; 938] | 0.000 [0.000; 0.000] |
| b | claude-haiku | mem_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 409 [409; 409] | 0.000 [0.000; 0.000] |
| b | claude-haiku | all | 2 | 1.000 [1.000; 1.000] W [0.342; 1.000] | 1.000 [1.000; 1.000] W [0.342; 1.000] | 1.000 [1.000; 1.000] W [0.342; 1.000] | 674 [409; 938] | 0.000 [0.000; 0.000] |
| b | gemini | bad_deploy | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 252 [252; 252] | 0.000 [0.000; 0.000] |
| b | gemini | cpu_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 925 [925; 925] | 0.000 [0.000; 0.000] |
| b | gemini | mem_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 593 [593; 593] | 0.000 [0.000; 0.000] |
| b | gemini | net_delay | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 337 [337; 337] | 0.000 [0.000; 0.000] |
| b | gemini | all | 4 | 1.000 [1.000; 1.000] W [0.510; 1.000] | 1.000 [1.000; 1.000] W [0.510; 1.000] | 1.000 [1.000; 1.000] W [0.510; 1.000] | 465 [252; 925] | 0.000 [0.000; 0.000] |
| b | ollama | bad_deploy | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 294 [294; 294] | 0.000 [0.000; 0.000] |
| b | ollama | cpu_stress | 2 | 1.000 [1.000; 1.000] W [0.342; 1.000] | 1.000 [1.000; 1.000] W [0.342; 1.000] | 1.000 [1.000; 1.000] W [0.342; 1.000] | 768 [486; 1051] | 0.000 [0.000; 0.000] |
| b | ollama | mem_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 628 [628; 628] | 0.000 [0.000; 0.000] |
| b | ollama | net_delay | 0 | — | — | — | — | — |
| b | ollama | all | 4 | 1.000 [1.000; 1.000] W [0.510; 1.000] | 1.000 [1.000; 1.000] W [0.510; 1.000] | 1.000 [1.000; 1.000] W [0.510; 1.000] | 557 [294; 1051] | 0.000 [0.000; 0.000] |
| v | claude-haiku | cpu_stress | 1 | — | — | 1.000 [1.000; 1.000] W [0.207; 1.000] | — | 0.000 [0.000; 0.000] |
| v | claude-haiku | mem_stress | 1 | — | — | 1.000 [1.000; 1.000] W [0.207; 1.000] | — | 0.000 [0.000; 0.000] |
| v | claude-haiku | all | 2 | — | — | 1.000 [1.000; 1.000] W [0.342; 1.000] | — | 0.000 [0.000; 0.000] |
| v | gemini | cpu_stress | 1 | — | — | 1.000 [1.000; 1.000] W [0.207; 1.000] | — | 0.000 [0.000; 0.000] |
| v | gemini | mem_stress | 1 | — | — | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | 0.000 [0.000; 0.000] |
| v | gemini | net_delay | 1 | — | — | 1.000 [1.000; 1.000] W [0.207; 1.000] | — | 0.000 [0.000; 0.000] |
| v | gemini | all | 3 | — | — | 0.667 [0.000; 1.000] W [0.208; 0.939] | — | 0.000 [0.000; 0.000] |
| v | ollama | cpu_stress | 2 | — | — | 0.500 [0.000; 1.000] W [0.095; 0.905] | — | 0.000 [0.000; 0.000] |
| v | ollama | mem_stress | 1 | — | — | 1.000 [1.000; 1.000] W [0.207; 1.000] | — | 1.000 [1.000; 1.000] |
| v | ollama | net_delay | 1 | — | — | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | 1.000 [1.000; 1.000] |
| v | ollama | all | 4 | — | — | 0.500 [0.000; 1.000] W [0.150; 0.850] | — | 0.500 [0.000; 1.000] |
| g | - | bad_deploy | 1 | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | — |
| g | - | cpu_stress | 1 | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | — |
| g | - | mem_stress | 1 | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | — |
| g | - | net_delay | 1 | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | — | — |
| g | - | all | 4 | 0.000 [0.000; 0.000] W [0.000; 0.490] | 0.000 [0.000; 0.000] W [0.000; 0.490] | 0.000 [0.000; 0.000] W [0.000; 0.490] | — | — |
| full | claude-haiku | cpu_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 950 [950; 950] | 0.000 [0.000; 0.000] |
| full | claude-haiku | mem_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 578 [578; 578] | 0.000 [0.000; 0.000] |
| full | claude-haiku | all | 2 | 1.000 [1.000; 1.000] W [0.342; 1.000] | 1.000 [1.000; 1.000] W [0.342; 1.000] | 0.500 [0.000; 1.000] W [0.095; 0.905] | 764 [578; 950] | 0.000 [0.000; 0.000] |
| full | gemini | cpu_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1033 [1033; 1033] | 0.000 [0.000; 0.000] |
| full | gemini | mem_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 557 [557; 557] | 0.000 [0.000; 0.000] |
| full | gemini | net_delay | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 1197 [1197; 1197] | 0.000 [0.000; 0.000] |
| full | gemini | all | 3 | 1.000 [1.000; 1.000] W [0.439; 1.000] | 1.000 [1.000; 1.000] W [0.439; 1.000] | 0.667 [0.000; 1.000] W [0.208; 0.939] | 1033 [557; 1197] | 0.000 [0.000; 0.000] |
| full | ollama | bad_deploy | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 386 [386; 386] | 0.000 [0.000; 0.000] |
| full | ollama | cpu_stress | 2 | 1.000 [1.000; 1.000] W [0.342; 1.000] | 1.000 [1.000; 1.000] W [0.342; 1.000] | 1.000 [1.000; 1.000] W [0.342; 1.000] | 872 [565; 1180] | 0.000 [0.000; 0.000] |
| full | ollama | mem_stress | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 1.000 [1.000; 1.000] W [0.207; 1.000] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 602 [602; 602] | 0.000 [0.000; 0.000] |
| full | ollama | net_delay | 1 | 1.000 [1.000; 1.000] W [0.207; 1.000] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 0.000 [0.000; 0.000] W [0.000; 0.793] | 681 [681; 681] | 1.000 [1.000; 1.000] |
| full | ollama | all | 5 | 1.000 [1.000; 1.000] W [0.566; 1.000] | 0.800 [0.400; 1.000] W [0.376; 0.964] | 0.400 [0.000; 0.800] W [0.118; 0.769] | 602 [386; 1180] | 0.167 [0.000; 0.600] |
