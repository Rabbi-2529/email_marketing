from django.urls import path

from apps.core.access import company_page

from . import views

app_name = "contacts"
guard = company_page("contacts.edit")


def page(route, view, name, **kwargs):
    return path(route, guard(view), kwargs, name=name)


def groups(kind):
    return [
        page(f"{kind}s/", views.GroupsView.as_view(kind=kind), f"{kind}s"),
        page(f"{kind}s/add/", views.group_form, f"{kind}_add", kind=kind),
        page(f"{kind}s/<int:pk>/", views.group_form, f"{kind}_edit", kind=kind),
        page(f"{kind}s/<int:pk>/delete/", views.group_delete, f"{kind}_delete", kind=kind),
    ]


urlpatterns = [
    page("contacts/", views.ContactsView.as_view(), "contacts"),
    page("contacts/add/", views.contact_form, "contact_add"),
    page("contacts/bulk/", views.contacts_bulk, "contacts_bulk"),
    page("contacts/export/", views.contacts_export, "contacts_export"),
    page("contacts/<int:pk>/", views.contact_form, "contact_edit"),
    page("contacts/<int:pk>/delete/", views.contact_delete, "contact_delete"),
    *groups("list"),
    *groups("tag"),
    page("fields/", views.fields, "fields"),
    page("fields/add/", views.field_form, "field_add"),
    page("fields/<int:pk>/", views.field_form, "field_edit"),
    page("fields/<int:pk>/remove/", views.field_remove, "field_remove"),
    page("segments/", views.SegmentsView.as_view(), "segments"),
    page("segments/add/", views.segment_form, "segment_add"),
    page("segments/count/", views.segment_count, "segment_count"),
    page("segments/<int:pk>/", views.segment_form, "segment_edit"),
    page("segments/<int:pk>/delete/", views.segment_delete, "segment_delete"),
    page("blocked/", views.BlockedView.as_view(), "blocked"),
    page("blocked/add/", views.block_form, "block"),
    page("blocked/<int:pk>/", views.unblock, "unblock"),
    page("imports/", views.imports, "imports"),
    page("imports/add/", views.import_upload, "import_upload"),
    page("imports/<int:pk>/", views.import_detail, "import"),
    page("imports/<int:pk>/columns/", views.import_map, "import_map"),
    page("imports/<int:pk>/retry/", views.import_retry, "import_retry"),
    page("imports/<int:pk>/problems/", views.import_problems, "import_problems"),
]
