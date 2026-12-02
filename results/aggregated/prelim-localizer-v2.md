# Experiment `prelim-localizer-v2` — localization metrics

Generated 2026-10-05 14:36 UTC from 37 run records (`results/raw/prelim-localizer-v2/`). Code commit(s) recorded in the runs: n/a.

| Slice | n | errors | AC@1 | AC@3 | MRR | detected | detection latency, s (median [Q1; Q3]) |
|---|---|---|---|---|---|---|---|
| overall | 36 | 1 | 0.333 | 0.667 | 0.540 | 1.00 | 78 [63; 169] |
| fault: bad_deploy | 9 | 0 | 0.333 | 0.444 | 0.488 | 1.00 | 63 [47; 150] |
| fault: cpu_stress | 9 | 0 | 0.556 | 0.889 | 0.722 | 1.00 | 63 [63; 150] |
| fault: mem_stress | 9 | 1 | 0.222 | 0.444 | 0.422 | 1.00 | 189 [79; 229] |
| fault: net_delay | 9 | 0 | 0.222 | 0.889 | 0.528 | 1.00 | 63 [47; 87] |
| configuration: a | 36 | 1 | 0.333 | 0.667 | 0.540 | 1.00 | 78 [63; 169] |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed runs scored; errors = runs that ended in an infrastructure error (counted, not scored). Detection latency = t_detect - t_inject; 'detected' = share of scored runs where the detector fired before t_max_detect.
