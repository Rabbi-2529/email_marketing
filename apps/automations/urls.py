from django.urls import path

from apps.core.access import company_page

from . import views

app_name = "automations"
guard = company_page("automations.edit")


def page(route, view, name):
    return path(route, guard(view), name=name)


urlpatterns = [
    page("", views.automations, "automations"),
    page("add/", views.add, "add"),
    page("<int:pk>/", views.automation_detail, "automation"),
    page("<int:pk>/settings/", views.settings, "settings"),
    page("<int:pk>/on/", views.turn_on, "on"),
    page("<int:pk>/off/", views.turn_off, "off"),
    page("<int:pk>/clear/", views.clear, "clear"),
    page("<int:pk>/delete/", views.delete, "delete"),
    page("<int:pk>/add/<slug:kind>/", views.step_form, "step_add"),
    page("steps/<int:step_pk>/", views.step_form, "step_edit"),
    page("steps/<int:pk>/delete/", views.step_delete, "step_delete"),
    page("steps/<int:pk>/move/", views.step_move, "step_move"),
]
