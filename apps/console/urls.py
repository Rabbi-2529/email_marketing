from django.urls import path

from apps.core.access import root_only

from . import views

app_name = "console"


def page(route, view, name):
    return path(route, root_only(view), name=name)


urlpatterns = [
    page("", views.home, "home"),
    page("packages/", views.packages, "packages"),
    page("packages/add/", views.package_edit, "package_add"),
    page("packages/<int:pk>/", views.package_edit, "package_edit"),
    page("companies/", views.CompaniesView.as_view(), "companies"),
    page("companies/add/", views.company_add, "company_add"),
    page("companies/<int:pk>/", views.company_detail, "company"),
    page("companies/<int:pk>/rename/", views.company_rename, "company_rename"),
    page("companies/<int:pk>/package/", views.give_package, "give_package"),
    page("companies/<int:pk>/change/", views.change_package, "change_package"),
    page("companies/<int:pk>/dates/", views.change_dates, "change_dates"),
    page("companies/<int:pk>/payment/", views.add_payment, "add_payment"),
    page("companies/<int:pk>/limits/", views.change_limits, "change_limits"),
    page("companies/<int:pk>/suspend/", views.suspend, "suspend"),
    page("companies/<int:pk>/reactivate/", views.reactivate, "reactivate"),
    page("companies/<int:pk>/invite/<int:user_pk>/", views.invite_again, "invite_again"),
    page("payments/", views.PaymentsView.as_view(), "payments"),
    page("payments/<int:pk>/void/", views.void_payment, "void_payment"),
    page("calendar/", views.calendar, "calendar"),
]
