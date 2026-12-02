from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.control.audit import SyncError, sync_actuator
from apps.control.clients import actuator_client


class Command(BaseCommand):
    help = "Pull changed actions from the actuator (GET /actions?since=<cursor>) into the audit (idempotent)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--page-size", type=int, default=500)

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            stats = sync_actuator(actuator_client(), page_size=options["page_size"])
        except SyncError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(f"synced: {stats}")
