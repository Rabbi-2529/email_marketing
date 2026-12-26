from django.urls import path

from apps.core.access import company_page

from . import views

app_name = "dashboard"
urlpatterns = [path("", company_page()(views.home), name="home")]
