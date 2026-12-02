from django.urls import path

from apps.control import views

urlpatterns = [
    path("kill-switch", views.kill_switch_view, name="control-kill-switch"),
    path("scenarios", views.scenarios_view, name="control-scenarios"),
    path("inject", views.inject_view, name="control-inject"),
    path("cleanup", views.cleanup_view, name="control-cleanup"),
    path("runner-status", views.runner_status_view, name="control-runner-status"),
    path("budget", views.budget_view, name="control-budget"),
    path("audit", views.AuditListView.as_view(), name="control-audit"),
    path("approvals", views.approvals_view, name="control-approvals"),
    path("approvals/<int:pk>", views.approval_detail_view, name="control-approval"),
    path("approvals/<int:pk>/approve", views.approve_view, name="control-approve"),
    path("approvals/<int:pk>/reject", views.reject_view, name="control-reject"),
    path("events", views.events_view, name="control-events"),
    path("live", views.live_view, name="control-live"),
]
