from django.urls import path

from apps.core.access import company_page, public

from . import views

app_name = "emails"
guard = company_page("templates.edit")


def page(route, view, name):
    return path(f"app/emails/{route}", guard(view), name=name)


urlpatterns = [
    page("", views.emails, "emails"),
    page("new/", views.choose, "choose"),
    page("new/<slug:kind>/", views.starter_preview, "starter"),
    page("preview/", views.preview, "preview"),
    page("test/", views.send_test, "test"),
    page("pictures/", views.pictures, "pictures"),
    page("blocks/", views.saved_blocks, "blocks"),
    page("<int:pk>/", views.edit, "edit"),
    page("<int:pk>/show/", views.email_preview, "show"),
    page("<int:pk>/save/", views.save, "save"),
    page("<int:pk>/copy/", views.copy, "copy"),
    page("<int:pk>/delete/", views.delete, "delete"),
    path("countdown/<str:code>.png", public(views.countdown), name="countdown"),
    path("unsubscribe/example/", public(views.unsubscribe_example), name="unsubscribe_example"),
]
