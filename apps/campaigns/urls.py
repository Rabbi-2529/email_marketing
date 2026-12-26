from django.urls import path

from apps.core.access import company_page, public

from . import compose_views, views

app_name = "campaigns"


def page(route, view, name, permission):
    return path(f"app/campaigns/{route}", company_page(permission)(view), name=name)


SEE, EDIT, SEND = "reports.view", "campaigns.edit", "campaigns.send"

urlpatterns = [
    path("app/send/", company_page(SEND)(compose_views.page), name="compose"),
    path("app/send/columns/", company_page(SEND)(compose_views.columns), name="columns"),
    page("", views.CampaignsView.as_view(), "campaigns", SEE),
    page("calendar/", views.calendar, "calendar", SEE),
    page("new/", views.campaign_form, "add", EDIT),
    page("<int:pk>/", views.campaign_detail, "campaign", SEE),
    page("<int:pk>/show/", views.campaign_preview, "show", SEE),
    page("<int:pk>/people/", views.PeopleView.as_view(), "people", "contacts.edit"),
    page("<int:pk>/people/export/", views.people_export, "people_export", "contacts.edit"),
    page("<int:pk>/pdf/", views.campaign_pdf, "pdf", SEE),
    page("<int:pk>/edit/", views.campaign_form, "edit", EDIT),
    page("<int:pk>/copy/", views.copy, "copy", EDIT),
    page("<int:pk>/delete/", views.delete, "delete", EDIT),
    page("<int:pk>/send/", views.send_now, "send", SEND),
    page("<int:pk>/schedule/", views.schedule, "schedule", SEND),
    page("<int:pk>/unschedule/", views.unschedule, "unschedule", SEND),
    page("<int:pk>/pause/", views.pause, "pause", SEND),
    page("<int:pk>/resume/", views.resume, "resume", SEND),
    page("<int:pk>/stop/", views.stop, "stop", SEND),
    path("o/<str:code>.gif", public(views.opened), name="opened"),
    path("c/<str:code>/<int:number>/", public(views.clicked), name="clicked"),
    path("hooks/ses/<int:pk>/", public(views.amazon_notice), name="amazon"),
    path("u/<str:code>/", public(views.unsubscribe), name="unsubscribe"),
]
