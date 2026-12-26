from django.urls import path

from apps.core.access import company_page, public

from . import views

app_name = "billing"
guard = company_page("billing.manage", when_ended=True)

urlpatterns = [
    path("app/package/", guard(views.home), name="home"),
    path("app/package/pay/<int:pk>/", guard(views.pay), name="pay"),
    path("app/package/paid/<slug:number>/", guard(views.result), name="result"),
    path("pay/<slug:number>/back/", public(views.back), name="back"),
    path("pay/<slug:number>/notice/", public(views.notice), name="notice"),
]
