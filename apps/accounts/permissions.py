"""What each company role may do. Later phases use the codes already listed here."""

from django.db import models


class Role(models.TextChoices):
    OWNER = "owner", "Owner"
    MANAGER = "manager", "Manager"
    EDITOR = "editor", "Editor"
    VIEWER = "viewer", "Viewer"


ROLE_HELP = {
    Role.OWNER: "Everything, including team, branding, billing and API keys.",
    Role.MANAGER: "Contacts, templates, campaigns, automations and reports.",
    Role.EDITOR: "Templates and draft campaigns. Cannot send.",
    Role.VIEWER: "Reports only.",
}

_VIEWER = {"reports.view"}
_EDITOR = _VIEWER | {"templates.edit", "campaigns.edit"}
_MANAGER = _EDITOR | {"contacts.edit", "campaigns.send", "automations.edit"}
_OWNER = _MANAGER | {
    "team.manage",
    "activity.view",
    "branding.manage",
    "domains.manage",
    "billing.manage",
    "api.manage",
}

ROLE_PERMISSIONS = {
    Role.OWNER: frozenset(_OWNER),
    Role.MANAGER: frozenset(_MANAGER),
    Role.EDITOR: frozenset(_EDITOR),
    Role.VIEWER: frozenset(_VIEWER),
}
ALL_PERMISSIONS = frozenset(_OWNER)
