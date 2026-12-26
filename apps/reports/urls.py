from django.urls import path

from apps.core.access import company_page

from . import views

app_name = "reports"
see = company_page("reports.view")

urlpatterns = [
    path("", see(views.report), name="report"),
    path("excel/", see(views.excel), name="excel"),
    path("pdf/", see(views.pdf), name="pdf"),
]
