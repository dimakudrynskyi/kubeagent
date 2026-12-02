"""Versioned runtime configuration (ADR-009): detector, policy, LLM.

Every save creates a new version; exactly one version per kind is active. Services read the active
version when an incident starts and snapshot it into the run record, so a UI change never alters a
running incident (settings apply to the next incident).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models, transaction

KINDS = (("detector", "Detector"), ("policy", "Policy"), ("llm", "LLM"), ("experiment", "Experiment"))


class ConfigVersion(models.Model):
    kind = models.CharField(max_length=16, choices=KINDS, db_index=True)
    version = models.PositiveIntegerField()
    data = models.JSONField()
    is_active = models.BooleanField(default=False)
    comment = models.CharField(max_length=240, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        unique_together = [("kind", "version")]
        ordering = ["kind", "-version"]

    def __str__(self) -> str:
        return f"{self.kind} v{self.version}{' *' if self.is_active else ''}"

    @classmethod
    def active(cls, kind: str) -> ConfigVersion | None:
        return cls.objects.filter(kind=kind, is_active=True).first()

    @classmethod
    def publish(cls, kind: str, data: dict, comment: str = "", user=None) -> ConfigVersion:  # type: ignore[no-untyped-def,type-arg]
        """Create the next version of `kind` and make it the active one (atomic)."""
        with transaction.atomic():
            last = cls.objects.filter(kind=kind).order_by("-version").first()
            cls.objects.filter(kind=kind, is_active=True).update(is_active=False)
            return cls.objects.create(
                kind=kind,
                version=(last.version + 1) if last else 1,
                data=data,
                is_active=True,
                comment=comment,
                created_by=user,
            )

    @classmethod
    def snapshot(cls) -> dict[str, dict]:  # type: ignore[type-arg]
        """Active data of every kind — attached to each incident record as config_snapshot.

        `version` and `config_version` are both the ConfigVersion number (the version the incident
        ran with). A `version` key inside the data (the file-format field of policy.yaml / llms.yaml)
        is kept as `format_version`. To validate a kind with its pydantic model (`PolicyConfig`,
        `LLMsFile`), drop `config_version` and `format_version` first.
        """
        out: dict[str, dict] = {}  # type: ignore[type-arg]
        for c in cls.objects.filter(is_active=True):
            entry = {**c.data, "version": c.version, "config_version": c.version}
            if "version" in c.data:
                entry["format_version"] = c.data["version"]
            out[c.kind] = entry
        return out
