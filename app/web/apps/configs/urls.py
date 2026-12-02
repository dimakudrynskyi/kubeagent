from django.urls import path

from apps.configs import views

urlpatterns = [
    path("snapshot", views.snapshot_view, name="configs-snapshot"),
    path("<str:kind>", views.kind_view, name="configs-kind"),
    path("<str:kind>/schema", views.schema_view, name="configs-schema"),
    path("<str:kind>/<int:version>/activate", views.activate_view, name="configs-activate"),
]
