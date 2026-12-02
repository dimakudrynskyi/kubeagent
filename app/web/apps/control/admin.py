from django.contrib import admin

from apps.control.models import ActionAudit, Approval, SyncCursor


@admin.register(ActionAudit)
class ActionAuditAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = (
        "action_id",
        "run_id",
        "seq",
        "action",
        "target",
        "state",
        "dry_run",
        "source",
        "t_updated",
    )
    list_filter = ("action", "state", "source", "dry_run")
    search_fields = ("action_id", "run_id", "target")
    readonly_fields = [f.name for f in ActionAudit._meta.fields]


@admin.register(Approval)
class ApprovalAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("id", "run_id", "status", "requested_at", "expires_at", "decided_by")
    list_filter = ("status",)
    search_fields = ("run_id",)
    readonly_fields = [f.name for f in Approval._meta.fields]


admin.site.register(SyncCursor)
