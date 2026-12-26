from django.urls import path
from django.views.i18n import set_language

from apps.core.access import public

from . import views

app_name = "website"
urlpatterns = [
    path("signup/", public(views.signup), name="signup"),
    path("signup/<str:token>/", public(views.confirm), name="confirm"),
    path("rules/", public(views.rules), name="rules"),
    path("examples/<slug:kind>/", public(views.example), name="example"),
    path("language/", public(set_language), name="language"),
]
