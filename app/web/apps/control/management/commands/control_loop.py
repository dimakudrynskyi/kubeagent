"""Sidecar loop: `sync_audit` + `expire_approvals` every `--interval` seconds, forever.

Failures of one round (actuator down, database hiccup) are logged and the loop goes on.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from apps.control.audit import SyncError, sync_actuator
from apps.control.clients import actuator_client
from apps.control.models import Approval

log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Run sync_audit and expire_approvals every --interval seconds (compose sidecar)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--interval", type=float, default=5.0)
        parser.add_argument("--iterations", type=int, default=0, help="stop after N rounds (0 = forever)")

    def handle(self, *args: Any, **options: Any) -> None:
        interval: float = options["interval"]
        limit: int = options["iterations"]
        done = 0
        while limit == 0 or done < limit:
            close_old_connections()
            try:
                sync_actuator(actuator_client())
            except SyncError as exc:
                log.warning("control_loop: sync_audit failed: %s", exc)
            except Exception:
                log.exception("control_loop: sync_audit crashed")
            try:
                Approval.expire_overdue()
            except Exception:
                log.exception("control_loop: expire_approvals crashed")
            done += 1
            if limit == 0 or done < limit:
                time.sleep(interval)
