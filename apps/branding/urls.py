from django.urls import path

from apps.core.access import company_page

from . import views

app_name = "branding"

branding = company_page("branding.manage")

urlpatterns = [
    path("", branding(views.edit), name="edit"),
    path("preview/", branding(views.preview), name="preview"),
]
