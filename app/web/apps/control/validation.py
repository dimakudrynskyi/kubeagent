"""Allowed values of an injection request, read from the configs the services use.

Scenario ids mirror `rcagent_runner.scenarios.load_scenarios` (the runner package is not a
dependency of the control-plane image, so the catalogue is read from the same yaml here):
`<fault_type>-<target>` for the Chaos Mesh faults over `targets`, and `bad_deploy-<target>` over the
targets of `faults.bad_deploy`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from django.conf import settings

from apps.configs.models import ConfigVersion
from rcagent_core.llm.base import LLMS_FILE, load_llms

CHAOS_FAULTS = ("cpu_stress", "mem_stress", "net_delay")


class ConfigUnavailable(Exception):  # noqa: N818 - the condition, as the view reports it (503)
    """A config file needed to validate the request is missing or unreadable."""


def load_scenarios(configs_dir: Path | None = None) -> list[dict[str, Any]]:
    """The scenario catalogue as `{id, fault_type, target, params}`, in the runner's order."""
    path = Path(configs_dir or settings.CONFIGS_DIR) / "scenarios.yaml"
    try:
        raw: dict[str, Any] = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigUnavailable(f"scenario catalogue {path} unavailable: {exc}") from None
    faults: dict[str, Any] = raw.get("faults") or {}
    out: list[dict[str, Any]] = []
    for fault in CHAOS_FAULTS:
        if fault not in faults:
            continue
        params = {k: v for k, v in (faults[fault] or {}).items() if k != "kind"}
        out.extend(
            {"id": f"{fault}-{target}", "fault_type": fault, "target": target, "params": dict(params)}
            for target in raw.get("targets") or []
        )
    for target, spec in ((faults.get("bad_deploy") or {}).get("targets") or {}).items():
        out.append(
            {"id": f"bad_deploy-{target}", "fault_type": "bad_deploy", "target": target, "params": dict(spec)}
        )
    return out


def known_scenarios(configs_dir: Path | None = None) -> set[str]:
    return {sc["id"] for sc in load_scenarios(configs_dir)}


def known_llms() -> set[str]:
    """LLM configuration names: the active `llm` config version (what the next incident uses),
    else `configs/llms.yaml`."""
    active = ConfigVersion.active("llm")
    if active is not None and isinstance(active.data.get("providers"), dict):
        return set(active.data["providers"])
    path = Path(settings.CONFIGS_DIR) / LLMS_FILE
    try:
        return set(load_llms(path).providers)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise ConfigUnavailable(f"LLM configs {path} unavailable: {exc}") from None
