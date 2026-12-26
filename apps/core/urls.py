from django.urls import path

from apps.website.views import home

from . import views
from .access import public, signed_in

app_name = "core"
urlpatterns = [
    path("", public(home), name="home"),
    path("start/", signed_in(views.start), name="start"),
    path("healthz", public(views.healthz), name="healthz"),
]
