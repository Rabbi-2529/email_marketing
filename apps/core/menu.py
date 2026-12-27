"""The sidebar. Each phase adds its pages here; people see only what they may open."""

from dataclasses import dataclass

from django.urls import reverse


@dataclass(frozen=True)
class Entry:
    label: str
    url_name: str
    icon: str
    permission: str | None = None


# (title, icon, entries). A title makes a group that opens and closes.
COMPANY_MENU = [
    ("", "", [Entry("Dashboard", "dashboard:home", "home")]),
    (
        "Messaging",
        "send",
        [
            Entry("Send Email", "campaigns:compose", "mail", "campaigns.send"),
            Entry("Campaign", "campaigns:campaigns", "megaphone", "reports.view"),
            Entry("Schedule", "campaigns:calendar", "calendar", "reports.view"),
            Entry("Sender Email", "sending:home", "send", "domains.manage"),
            Entry("Templates", "emails:emails", "palette", "templates.edit"),
        ],
    ),
    (
        "Contacts",
        "users",
        [
            Entry("All Contacts", "contacts:contacts", "users", "contacts.edit"),
            Entry("Groups", "contacts:lists", "list", "contacts.edit"),
            Entry("Import File", "contacts:imports", "upload", "contacts.edit"),
            Entry("Blocked", "contacts:blocked", "block", "contacts.edit"),
            Entry("Tags", "contacts:tags", "tag", "contacts.edit"),
            Entry("Segments", "contacts:segments", "filter", "contacts.edit"),
            Entry("Extra Fields", "contacts:fields", "fields", "contacts.edit"),
        ],
    ),
    ("", "", [Entry("Automations", "automations:automations", "bolt", "automations.edit")]),
    ("", "", [Entry("Reports", "reports:report", "chart", "reports.view")]),
    ("", "", [Entry("Developer API", "api_pages:home", "key", "api.manage")]),
    (
        "Settings",
        "shield",
        [
            Entry("Team", "accounts:team", "team", "team.manage"),
            Entry("Branding", "branding:edit", "palette", "branding.manage"),
            Entry("Package", "billing:home", "card", "billing.manage"),
            Entry("Sign-in activity", "accounts:activity", "shield", "activity.view"),
        ],
    ),
]

# A title without an icon is a plain heading.
ROOT_MENU = [
    (
        "",
        "",
        [
            Entry("Overview", "console:home", "home"),
            Entry("Reports", "console:reports", "chart"),
        ],
    ),
    (
        "Customers",
        "",
        [
            Entry("Companies", "console:companies", "building"),
            Entry("Packages", "console:packages", "box"),
            Entry("Payments", "console:payments", "card"),
            Entry("Renewals", "console:calendar", "calendar"),
        ],
    ),
    (
        "Sending",
        "",
        [
            Entry("Sending servers", "console:servers", "send"),
            Entry("Password emails", "console:mailbox", "mail"),
            Entry("IP health", "console:ip_health", "shield"),
        ],
    ),
    (
        "Service",
        "",
        [
            Entry("Name and logo", "console:application", "palette"),
            Entry("API", "api_pages:root", "key"),
        ],
    ),
]


def build_menu(user, path):
    menu = []
    for title, icon, entries in ROOT_MENU if user.is_root else COMPANY_MENU:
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
            is_open = title == "Messaging" or any(item["active"] for item in items)
            menu.append({"title": title, "icon": icon, "items": items, "open": is_open})
    return menu


def current(menu):
    """Where the visitor is, for the bar at the top: (group title, item) or None."""
    for group in menu:
        for item in group["items"]:
            if item["active"]:
                return group["title"], item
    return None


def _is_open(path, url):
    if url in _home_urls():
        return path == url
    if url == reverse("campaigns:campaigns") and path == reverse("campaigns:calendar"):
        return False  # it has its own entry
    return path.startswith(url)


def _home_urls():
    """Prefixes of every other page, so they match only themselves."""
    return {reverse("dashboard:home"), reverse("console:home")}
