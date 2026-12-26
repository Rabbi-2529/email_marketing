from django.urls import path

from . import views
from .access import public, signed_in

app_name = "core"
urlpatterns = [
    path("", public(views.home), name="home"),
    path("start/", signed_in(views.start), name="start"),
    path("healthz", public(views.healthz), name="healthz"),
]
