from django.urls import path

from apps.core.access import company_page

from . import views

app_name = "billing"
urlpatterns = [path("", company_page("billing.manage")(views.home), name="home")]
