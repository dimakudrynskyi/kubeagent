"""Seed the first config versions from app/configs/*.yaml (idempotent: skips kinds that exist)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from django.conf import settings
from django.core.management.base import BaseCommand

from apps.configs.models import ConfigVersion
from apps.configs.validation import validate_config

FILES = {
    "detector": "detector.yaml",
    "experiment": "experiment.yaml",
    "policy": "policy.yaml",
    "llm": "llms.yaml",
}


class Command(BaseCommand):
    help = "Seed detector/experiment/policy/llm config versions from app/configs/*.yaml."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dir", default=str(settings.CONFIGS_DIR))
        parser.add_argument("--force", action="store_true", help="publish a new version even if one exists")

    def handle(self, *args: Any, **options: Any) -> None:
        base = Path(options["dir"])
        for kind, filename in FILES.items():
            path = base / filename
            if not path.exists():
                self.stdout.write(f"{kind}: {path} missing, skipped")
                continue
            if ConfigVersion.active(kind) and not options["force"]:
                self.stdout.write(f"{kind}: active version exists, skipped")
                continue
            # policy / llm: validated and normalized like a UI save (also turns yaml dates into strings)
            data = validate_config(kind, yaml.safe_load(path.read_text()) or {})
            v = ConfigVersion.publish(kind, data, comment=f"seeded from {filename}")
            self.stdout.write(f"{kind}: published v{v.version}")
