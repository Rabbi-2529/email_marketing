from django.urls import include, path

urlpatterns = [
    path("", include("apps.core.urls")),
    path("", include("apps.accounts.urls")),
    path("app/", include("apps.dashboard.urls")),
    path("console/", include("apps.console.urls")),
]
