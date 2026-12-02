from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include("apps.accounts.urls")),
    path("api/", include("apps.incidents.urls")),
    path("api/cluster/", include("apps.cluster.urls")),
    path("api/configs/", include("apps.configs.urls")),
    path("api/control/", include("apps.control.urls")),
]
