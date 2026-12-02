"""Stand-integrity preflight: the stand must equal its golden state before a fault is injected.

Checked before every incident (an action left applied by a previous run would otherwise leak into
the next baseline and change the experiment silently):

- replicas of every Deployment in the stand namespace == golden (1 for every Deployment when no
  golden snapshot exists);
- `frontend-proxy-config` `rate_limit_rps` == "100000" (unlimited: no traffic_limit left applied);
- no chaos object in the namespace (a stray one from a half-failed injection or re-injection);
- pod-template digest of every Deployment == golden (only with a golden snapshot), so a template
  left rolled back / patched is caught. Restart annotations (`kubectl.kubernetes.io/restartedAt`,
  the actuator's `rcagent/restartedAt`) and the `pod-template-hash` label are not part of the
  digest: rollout restarts (ADR-018, traffic_limit) do not change what runs.

The golden snapshot is taken on a known-clean stand by `runner golden-snapshot` and stored as
`results/raw/stand/golden-<UTC stamp>.json`; the newest file is used.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

PROXY_CONFIGMAP = "frontend-proxy-config"
PROXY_RPS_KEY = "rate_limit_rps"
PROXY_UNLIMITED = "100000"
IGNORED_ANNOTATIONS = ("kubectl.kubernetes.io/restartedAt", "rcagent/restartedAt")
TEMPLATE_HASH_LABEL = "pod-template-hash"
GOLDEN_GLOB = "golden-*.json"


def template_digest(template: dict[str, Any]) -> str:
    """sha256 (16 hex) of a pod template in API JSON form, without restart annotations and the
    pod-template-hash label."""
    t = copy.deepcopy(template)
    meta = t.get("metadata") or {}
    annotations = meta.get("annotations") or {}
    for key in IGNORED_ANNOTATIONS:
        annotations.pop(key, None)
    if "annotations" in meta and not annotations:
        meta.pop("annotations")
    (meta.get("labels") or {}).pop(TEMPLATE_HASH_LABEL, None)
    return hashlib.sha256(json.dumps(t, sort_keys=True, default=str).encode()).hexdigest()[:16]


def golden_path(stand_dir: Path, stamp: str) -> Path:
    return stand_dir / f"golden-{stamp}.json"


def load_golden(stand_dir: Path) -> tuple[Path, dict[str, Any]] | None:
    """The newest golden snapshot, or None."""
    files = sorted(stand_dir.glob(GOLDEN_GLOB)) if stand_dir.exists() else []
    if not files:
        return None
    return files[-1], json.loads(files[-1].read_text())


def check_integrity(
    deployments: dict[str, dict[str, Any]],
    proxy_rps: str | None,
    golden: dict[str, Any] | None,
    chaos_objects: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Problems (empty = the stand equals its golden state)."""
    problems: list[str] = []
    if chaos_objects:
        listed = ", ".join(f"{kind}/{name}" for kind, name in chaos_objects)
        problems.append(f"stray chaos objects in the namespace: {listed} (run `runner cleanup --all`)")
    gold: dict[str, dict[str, Any]] = (golden or {}).get("deployments", {})
    for name, cur in deployments.items():
        g = gold.get(name)
        want = int(g["replicas"]) if g is not None else 1
        if golden is not None and g is None:
            problems.append(f"deployment {name}: not in the golden snapshot")
        elif cur["replicas"] != want:
            problems.append(f"deployment {name}: replicas {cur['replicas']} != golden {want}")
        if g is not None and cur["digest"] != g["digest"]:
            problems.append(
                f"deployment {name}: pod template differs from golden ({cur['digest']} != {g['digest']}): "
                "a rollback or env patch was left applied"
            )
    problems.extend(
        f"deployment {name}: missing (in the golden snapshot)"
        for name in sorted(set(gold) - set(deployments))
    )
    if proxy_rps != PROXY_UNLIMITED:
        problems.append(
            f"{PROXY_CONFIGMAP} {PROXY_RPS_KEY} = {proxy_rps!r} != {PROXY_UNLIMITED!r}: "
            "a traffic_limit was left applied"
        )
    return problems
