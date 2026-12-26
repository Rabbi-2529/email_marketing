from django.urls import path

from apps.core.access import root_only

from . import views

app_name = "console"
urlpatterns = [path("", root_only(views.home), name="home")]
