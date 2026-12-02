from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.control.models import Approval


class Command(BaseCommand):
    help = "Mark pending approvals past expires_at as expired (reads also expire them lazily)."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"expired: {Approval.expire_overdue()}")
