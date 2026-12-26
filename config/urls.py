from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

urlpatterns = [
    path("", include("apps.core.urls")),
    path("", include("apps.accounts.urls")),
    path("app/", include("apps.dashboard.urls")),
    path("app/branding/", include("apps.branding.urls")),
    path("", include("apps.templates_lib.urls")),
    path("", include("apps.campaigns.urls")),
    path("app/automations/", include("apps.automations.urls")),
    path("app/reports/", include("apps.reports.urls")),
    path("app/", include("apps.contacts.urls")),
    path("app/sending/", include("apps.sending.urls")),
    path("", include("apps.billing.urls")),
    path("", include("apps.website.urls")),
    path("api/v1/", include("apps.api.urls")),
    path("", include("apps.api.page_urls")),
    path("console/", include("apps.console.urls")),
]

# Uploaded files in local development. In production Nginx serves them.
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
