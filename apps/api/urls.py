"""/api/v1/. Every address here needs a key: see base.py."""

from django.urls import path

from apps.console import api as root

from . import account, audience, campaigns, events, sending
from .base import api

app_name = "api"


def end(route, view, name):
    return path(route, api(view), name=name)


urlpatterns = [
    end("messages", sending.Messages, "messages"),
    end("messages/batch", sending.MessageBatch, "message_batch"),
    end("messages/<slug:uid>", sending.OneMessage, "message"),
    end("contacts", audience.Contacts, "contacts"),
    end("contacts/import", audience.Imports, "imports"),
    end("contacts/import/<int:pk>", audience.OneImport, "import"),
    end("contacts/<int:pk>", audience.OneContact, "contact"),
    end("lists", audience.Lists, "lists"),
    end("lists/<int:pk>", audience.OneList, "list"),
    end("tags", audience.Tags, "tags"),
    end("tags/<int:pk>", audience.OneTag, "tag"),
    end("segments", audience.Segments, "segments"),
    end("segments/<int:pk>", audience.OneSegment, "segment"),
    end("templates", campaigns.Templates, "templates"),
    end("templates/<int:pk>", campaigns.OneTemplate, "template"),
    end("templates/<int:pk>/render", campaigns.Render, "render"),
    end("campaigns", campaigns.Campaigns, "campaigns"),
    end("campaigns/<int:pk>", campaigns.OneCampaign, "campaign"),
    end("campaigns/<int:pk>/send", campaigns.SendCampaign, "campaign_send"),
    end("campaigns/<int:pk>/action", campaigns.SteerCampaign, "campaign_action"),
    end("campaigns/<int:pk>/stats", campaigns.CampaignStats, "campaign_stats"),
    end("events", events.Events, "events"),
    end("usage", account.Usage, "usage"),
    end("senders", account.Senders, "senders"),
    end("webhooks", account.Webhooks, "webhooks"),
    end("webhooks/<int:pk>", account.OneWebhook, "webhook"),
    end("root/packages", root.Packages, "root_packages"),
    end("root/companies", root.Companies, "root_companies"),
    end("root/companies/<int:pk>", root.OneCompany, "root_company"),
    end("root/companies/<int:pk>/package", root.CompanyPackage, "root_company_package"),
    end("root/companies/<int:pk>/suspend", root.SuspendCompany, "root_company_suspend"),
]
