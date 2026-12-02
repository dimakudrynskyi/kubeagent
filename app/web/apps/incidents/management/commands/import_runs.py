from __future__ import annotations

from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.incidents.importer import import_dir


class Command(BaseCommand):
    help = "Import run records from results/raw/<experiment>/*.json (idempotent by run_id)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dir", default=str(Path(settings.RESULTS_DIR) / "raw"))

    def handle(self, *args: Any, **options: Any) -> None:
        stats = import_dir(Path(options["dir"]))
        self.stdout.write(f"imported: {stats}")
