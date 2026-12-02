"""Actuator service (ARCHITECTURE.md §8): the only component with write credentials (actuator-rw).

Error prefixes make the causes of a refusal / stop machine-distinguishable for clients (brain, UI):

- `kill_switch:` — the kill switch was on (refused before "before" was recorded, failed when it
  flipped right before `executing`, or failed when it stopped a restart between pods);
- `target:` — the target is not an actionable service of the stand (`rcagent_core.catalog.ACTIONABLE`);
  refused before anything was read from the cluster;
- `n_max:` — the incident already has `PolicyConfig.n_max` executed (non-dry-run) actions (P4, enforced
  again by the actuator as defence in depth against a faulty brain); refused before anything was read;
- `before_unavailable:` — the "before" state could not be recorded (cluster unreachable, missing
  ReplicaSet / ConfigMap key, or the process died before recording it), so nothing was executed.
"""

ERR_KILL_SWITCH = "kill_switch:"
ERR_TARGET = "target:"
ERR_N_MAX = "n_max:"
ERR_BEFORE_UNAVAILABLE = "before_unavailable:"

__all__ = ["ERR_BEFORE_UNAVAILABLE", "ERR_KILL_SWITCH", "ERR_N_MAX", "ERR_TARGET"]
