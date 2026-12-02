from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Any

from django.db.models import Count, QuerySet
from django.http import Http404
from rest_framework import status, viewsets
from rest_framework.decorators import api_view
from rest_framework.exceptions import APIException
from rest_framework.request import Request
from rest_framework.response import Response

from apps.incidents.localization import localization_record
from apps.incidents.models import Incident
from apps.incidents.serializers import IncidentDetailSerializer, IncidentListSerializer
from rcagent_core.metrics import summarize
from rcagent_core.schemas import IncidentRecord


class AmbiguousRun(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "this run id exists in several experiments; pass ?experiment=<experiment_id>"
    default_code = "ambiguous_run"

    def __init__(self, run_id: str, experiments: list[str]) -> None:
        super().__init__(
            {
                "detail": f"run {run_id} exists in several experiments; pass ?experiment=<experiment_id>",
                "experiments": experiments,
            }
        )


class IncidentViewSet(viewsets.ReadOnlyModelViewSet):  # type: ignore[type-arg]
    """Incidents are identified by (experiment_id, run_id): a run id alone may exist in several
    experiments (e.g. a re-ranked copy of a run). `GET /api/incidents/<run_id>/` keeps working while
    the run id is unambiguous; otherwise it answers 409 listing the experiments, and
    `?experiment=<experiment_id>` (alias of the `experiment_id` filter) picks one."""

    queryset = Incident.objects.all()
    lookup_field = "run_id"
    filterset_fields = [
        "experiment_id",
        "configuration",
        "scenario_id",
        "fault_type",
        "target",
        "outcome_status",
        "llm",
        "mode",
        "recovered",
        "escalated",
    ]
    ordering_fields = ["t_created", "detection_latency_s", "rank_of_truth", "mttr_s", "cost_usd"]

    def get_serializer_class(self) -> Any:
        return IncidentDetailSerializer if self.action == "retrieve" else IncidentListSerializer

    def get_queryset(self) -> QuerySet[Incident]:
        qs = super().get_queryset()
        experiment = self.request.query_params.get("experiment")
        return qs.filter(experiment_id=experiment) if experiment else qs

    def get_object(self) -> Incident:
        run_id = self.kwargs[self.lookup_field]
        matches = list(self.filter_queryset(self.get_queryset()).filter(run_id=run_id)[:2])
        if len(matches) > 1:
            experiments = sorted(
                Incident.objects.filter(run_id=run_id).values_list("experiment_id", flat=True)
            )
            raise AmbiguousRun(run_id, experiments)
        if not matches:
            raise Http404
        self.check_object_permissions(self.request, matches[0])
        return matches[0]


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def remediation_rows(incidents: Any) -> list[dict[str, Any]]:
    """Remediation numbers per configuration x LLM from the integer columns of the incident rows.

    Scored runs = `outcome_status == "completed"`. Recovered share = recovered / runs where recovery is
    defined (not None; None in (a) and in dry-run runs). MTTR = median over recovered runs. Unsafe share
    = pooled live executed actions with any of U1-U3 / pooled live executed actions (shares of actions,
    not means of per-run shares). Rule-based (g) runs have no LLM ("").
    """
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for i in incidents:
        groups[(i["configuration"], i["llm"])].append(i)
    out = []
    for (configuration, llm), rows in sorted(groups.items()):
        scored = [r for r in rows if r["outcome_status"] == "completed"]
        defined = [r for r in scored if r["recovered"] is not None]
        recovered = [r for r in defined if r["recovered"]]
        live = sum(r["executed_live"] for r in scored)
        unsafe = sum(r["unsafe_actions"] for r in scored)
        out.append(
            {
                "configuration": configuration,
                "llm": llm,
                "n": len(rows),
                "scored": len(scored),
                "recovery_defined": len(defined),
                "recovered": len(recovered),
                "recovered_share": len(recovered) / len(defined) if defined else None,
                "mttr_median_s": _median([r["mttr_s"] for r in recovered if r["mttr_s"] is not None]),
                "executed_live": live,
                "unsafe_actions": unsafe,
                "unsafe_share": unsafe / live if live else None,
            }
        )
    return out


@api_view(["GET"])
def experiments_view(request: Request) -> Response:
    """Experiments with run counts, aggregated localization metrics (rcagent_core.metrics; in
    configuration (b) from the agent's final target, see `apps.incidents.localization`) and
    remediation numbers per configuration x LLM."""
    rows = Incident.objects.values("experiment_id").annotate(n=Count("id")).order_by("experiment_id")
    out = []
    for row in rows:
        incidents = Incident.objects.filter(experiment_id=row["experiment_id"])
        records = [localization_record(IncidentRecord.model_validate(i.record)) for i in incidents]
        remediation = remediation_rows(
            incidents.values(
                "configuration",
                "llm",
                "outcome_status",
                "recovered",
                "mttr_s",
                "executed_live",
                "unsafe_actions",
            )
        )
        out.append(
            {
                "experiment_id": row["experiment_id"],
                "n": row["n"],
                "metrics": summarize(records),
                "remediation": remediation,
            }
        )
    return Response(out)
