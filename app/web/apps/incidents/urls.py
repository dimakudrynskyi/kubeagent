from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.incidents import views

router = DefaultRouter()
router.register("incidents", views.IncidentViewSet, basename="incident")

urlpatterns = [
    path("experiments", views.experiments_view, name="experiments"),
    path("", include(router.urls)),
]
