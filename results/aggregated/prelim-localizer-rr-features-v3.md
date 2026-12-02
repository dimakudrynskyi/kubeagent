# Experiment `prelim-localizer-rr-features-v3` — localization metrics

Generated 2026-10-05 14:38 UTC from 36 run records (`results/raw/prelim-localizer-rr-features-v3/`). Code commit(s) recorded in the runs: 2e72de1, f357990, n/a.

| Slice | n | errors | AC@1 | AC@3 | MRR | detected | detection latency, s (median [Q1; Q3]) |
|---|---|---|---|---|---|---|---|
| overall | 35 | 1 | 0.400 | 0.686 | 0.556 | 0.80 | 82 [66; 117] |
| fault: bad_deploy | 9 | 0 | 0.444 | 0.778 | 0.650 | 1.00 | 117 [63; 170] |
| fault: cpu_stress | 9 | 1 | 0.444 | 0.889 | 0.648 | 0.89 | 80 [69; 127] |
| fault: mem_stress | 9 | 0 | 0.222 | 0.333 | 0.278 | 0.33 | 84 [78; 84] |
| fault: net_delay | 8 | 0 | 0.500 | 0.750 | 0.660 | 1.00 | 66 [64; 96] |
| configuration: a | 35 | 1 | 0.400 | 0.686 | 0.556 | 0.80 | 82 [66; 117] |

Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed runs scored; errors = runs that ended in an infrastructure error (counted, not scored). Detection latency = t_detect - t_inject; 'detected' = share of scored runs where the detector fired before t_max_detect.

Excluded runs (raw records kept, not aggregated): `20261004T134745Z-net_delay-productcatalogservice-a-01`
