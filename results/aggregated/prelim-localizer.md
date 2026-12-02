# Experiment `prelim-localizer` — localization metrics

Generated 2026-10-05 05:14 UTC from 36 run records (`results/raw/prelim-localizer/`). Code commit(s) recorded in the runs: 2e72de1, f357990, n/a.

| Slice | n | errors | AC@1 | AC@3 | MRR | detected | detection latency, s (median [Q1; Q3]) |
|---|---|---|---|---|---|---|---|
| overall | 35 | 1 | 0.257 | 0.657 | 0.458 | 0.80 | 82 [66; 117] |
| fault: bad_deploy | 9 | 0 | 0.333 | 0.667 | 0.527 | 1.00 | 117 [63; 170] |
| fault: cpu_stress | 9 | 1 | 0.222 | 0.889 | 0.519 | 0.89 | 80 [69; 127] |
| fault: mem_stress | 9 | 0 | 0.111 | 0.333 | 0.204 | 0.33 | 84 [78; 84] |
| fault: net_delay | 8 | 0 | 0.375 | 0.750 | 0.598 | 1.00 | 66 [64; 96] |
| configuration: a | 35 | 1 | 0.257 | 0.657 | 0.458 | 0.80 | 82 [66; 117] |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed runs scored; errors = runs that ended in an infrastructure error (counted, not scored). Detection latency = t_detect - t_inject; 'detected' = share of scored runs where the detector fired before t_max_detect.

Excluded runs (raw records kept, not aggregated): `20261004T134745Z-net_delay-productcatalogservice-a-01`
