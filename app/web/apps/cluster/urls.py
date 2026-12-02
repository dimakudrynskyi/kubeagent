from django.urls import path

from apps.cluster import views

urlpatterns = [
    path("overview", views.overview_view, name="cluster-overview"),
    path("snapshot", views.snapshot_view, name="cluster-snapshot"),
]
