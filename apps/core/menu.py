"""The sidebar. Each phase adds its pages here; people see only what they may open."""

from dataclasses import dataclass

from django.urls import reverse


@dataclass(frozen=True)
class Entry:
    label: str
    url_name: str
    icon: str
    permission: str | None = None


COMPANY_MENU = [
    ("", [Entry("Dashboard", "dashboard:home", "home")]),
    (
        "Emails",
        [
            Entry("Campaigns", "campaigns:campaigns", "megaphone", "reports.view"),
            Entry("Calendar", "campaigns:calendar", "calendar", "reports.view"),
            Entry("Designs", "emails:emails", "mail", "templates.edit"),
            Entry("Reports", "reports:report", "chart", "reports.view"),
        ],
    ),
    (
        "Audience",
        [
            Entry("Contacts", "contacts:contacts", "users", "contacts.edit"),
            Entry("Lists", "contacts:lists", "list", "contacts.edit"),
            Entry("Tags", "contacts:tags", "tag", "contacts.edit"),
            Entry("Segments", "contacts:segments", "filter", "contacts.edit"),
            Entry("Fields", "contacts:fields", "fields", "contacts.edit"),
            Entry("Imports", "contacts:imports", "upload", "contacts.edit"),
            Entry("Blocked", "contacts:blocked", "block", "contacts.edit"),
        ],
    ),
    (
        "Company",
        [
            Entry("Team", "accounts:team", "team", "team.manage"),
            Entry("Sending", "sending:home", "send", "domains.manage"),
            Entry("API", "api_pages:home", "key", "api.manage"),
            Entry("Branding", "branding:edit", "palette", "branding.manage"),
            Entry("Package", "billing:home", "card", "billing.manage"),
            Entry("Sign-in activity", "accounts:activity", "shield", "activity.view"),
        ],
    ),
]

ROOT_MENU = [
    (
        "",
        [
            Entry("Overview", "console:home", "home"),
            Entry("Companies", "console:companies", "building"),
            Entry("Packages", "console:packages", "box"),
            Entry("Sending servers", "console:servers", "send"),
            Entry("Payments", "console:payments", "card"),
            Entry("Reports", "console:reports", "chart"),
            Entry("Renewals", "console:calendar", "calendar"),
            Entry("API", "api_pages:root", "key"),
        ],
    ),
]


def build_menu(user, path):
    menu = []
    for title, entries in ROOT_MENU if user.is_root else COMPANY_MENU:
        items = []
        for entry in entries:
            if entry.permission and not user.can(entry.permission):
                continue
            url = reverse(entry.url_name)
            items.append(
                {
                    "label": entry.label,
                    "url": url,
                    "icon": entry.icon,
                    "active": _is_open(path, url),
                }
            )
        if items:
            menu.append({"title": title, "items": items})
    return menu


def _is_open(path, url):
    if url in _home_urls():
        return path == url
    if url == reverse("campaigns:campaigns") and path == reverse("campaigns:calendar"):
        return False  # it has its own entry
    return path.startswith(url)


def _home_urls():
    """Prefixes of every other page, so they match only themselves."""
    return {reverse("dashboard:home"), reverse("console:home")}
