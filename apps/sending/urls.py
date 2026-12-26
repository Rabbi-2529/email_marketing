from django.urls import path

from apps.core.access import company_page

from . import views

app_name = "sending"
guard = company_page("domains.manage")


def page(route, view, name):
    return path(route, guard(view), name=name)


urlpatterns = [
    page("", views.sending, "home"),
    page("domains/add/", views.domain_add, "domain_add"),
    page("domains/<int:pk>/", views.domain_detail, "domain"),
    page("domains/<int:pk>/check/", views.domain_check, "domain_check"),
    page("domains/<int:pk>/delete/", views.domain_delete, "domain_delete"),
    page("senders/add/", views.sender_form, "sender_add"),
    page("senders/<int:pk>/", views.sender_form, "sender_edit"),
    page("senders/<int:pk>/delete/", views.sender_delete, "sender_delete"),
    page("senders/<int:pk>/test/", views.sender_test, "sender_test"),
]
