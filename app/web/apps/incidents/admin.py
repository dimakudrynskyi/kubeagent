from django.contrib import admin

from apps.incidents.models import Incident


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = (
        "run_id",
        "experiment_id",
        "configuration",
        "fault_type",
        "target",
        "trigger",
        "rank_of_truth",
        "outcome_status",
    )
    list_filter = ("experiment_id", "configuration", "fault_type", "outcome_status")
    search_fields = ("run_id", "target")
    readonly_fields = [f.name for f in Incident._meta.fields]
