from django.urls import path

from apps.core.access import company_page, public, root_only

from . import pages

app_name = "api_pages"
manage = company_page("api.manage")


def page(route, view, name):
    return path(route, manage(view), name=name)


urlpatterns = [
    page("app/api/", pages.home, "home"),
    page("app/api/keys/add/", pages.key_add, "key_add"),
    page("app/api/keys/<int:pk>/revoke/", pages.key_revoke, "key_revoke"),
    page("app/api/webhooks/add/", pages.hook_add, "hook_add"),
    page("app/api/webhooks/<int:pk>/", pages.hook, "hook"),
    page("app/api/webhooks/<int:pk>/test/", pages.hook_test, "hook_test"),
    page("app/api/webhooks/<int:pk>/secret/", pages.hook_secret, "hook_secret"),
    page("app/api/webhooks/<int:pk>/delete/", pages.hook_delete, "hook_delete"),
    page("app/api/emails/", pages.MessagesView.as_view(), "messages"),
    path("api/docs/", public(pages.documentation), name="docs"),
    path("api/openapi.json", public(pages.openapi), name="openapi"),
    path("console/api/", root_only(pages.root_home), name="root"),
    path("console/api/add/", root_only(pages.root_key_add), name="root_key_add"),
    path("console/api/<int:pk>/revoke/", root_only(pages.root_key_revoke), name="root_key_revoke"),
]
