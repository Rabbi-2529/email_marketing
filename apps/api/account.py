"""/usage, /senders and /webhooks."""

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework import serializers
from rest_framework.response import Response

from apps.billing.access import access_for
from apps.billing.usage import usage_table
from apps.sending.models import Sender
from apps.webhooks.forms import MOST, WebhookForm
from apps.webhooks.models import Webhook

from .base import CompanyEndpoint, Refused, once

SCOPE = "webhooks.manage"


class LimitShown(serializers.Serializer):
    name = serializers.CharField(source="key")
    limit = serializers.IntegerField(allow_null=True, help_text="null means no limit.")
    used = serializers.IntegerField(allow_null=True)


class UsageShown(serializers.Serializer):
    package = serializers.CharField(allow_null=True)
    state = serializers.CharField()
    ends_on = serializers.DateField(allow_null=True)
    limits = LimitShown(many=True)


class Usage(CompanyEndpoint):
    @extend_schema(operation_id="See your package", tags=["Account"], responses=UsageShown,
                   description="What is used of it. Emails count per calendar month.")  # fmt: skip
    def get(self, request):
        access = access_for(self.company)
        plan = access.subscription
        values = {
            "package": plan.package.name if plan else None,
            "state": access.state,
            "ends_on": plan.ends_on if plan else None,
            "limits": usage_table(self.company),
        }
        return Response(UsageShown(values).data)


class SenderShown(serializers.Serializer):
    email = serializers.CharField()
    name = serializers.CharField()
    is_ready = serializers.BooleanField(source="domain.is_ready")


class Senders(CompanyEndpoint):
    @extend_schema(operation_id="List From addresses", tags=["Account"],
                   responses=SenderShown(many=True))  # fmt: skip
    def get(self, request):
        rows = Sender.objects.select_related("domain__server")
        return self.page(rows, lambda found: SenderShown(found, many=True).data)


# --- Webhooks ---------------------------------------------------------------


class WebhookInput(serializers.Serializer):
    url = serializers.CharField(max_length=500, help_text="Starts with https://.")
    events = serializers.ListField(
        child=serializers.ChoiceField(Webhook.Kind.choices), allow_empty=False, max_length=20
    )
    is_active = serializers.BooleanField(required=False)


class WebhookShown(serializers.ModelSerializer):
    class Meta:
        model = Webhook
        fields = ["id", "url", "events", "is_active", "problem", "created_at"]


class NewWebhookShown(WebhookShown):
    class Meta(WebhookShown.Meta):
        fields = [*WebhookShown.Meta.fields, "secret"]


SAMPLE = {"url": "https://shop.example.com/email-events", "events": ["delivered", "bounced"]}


class Webhooks(CompanyEndpoint):
    scopes = {"GET": SCOPE, "POST": SCOPE}

    @extend_schema(operation_id="List webhooks", tags=["Webhooks"],
                   responses=WebhookShown(many=True))  # fmt: skip
    def get(self, request):
        return self.page(Webhook.objects.all(), lambda found: WebhookShown(found, many=True).data)

    @extend_schema(
        operation_id="Add a webhook", tags=["Webhooks"], request=WebhookInput,
        responses={201: NewWebhookShown},
        description="The answer has the `secret` for checking signatures. It is not shown again.",
        examples=[OpenApiExample("one", request_only=True, value=SAMPLE)],
    )  # fmt: skip
    @once
    def post(self, request):
        if Webhook.objects.count() >= MOST:
            raise Refused(409, "not_possible", f"You can have {MOST} webhooks.")
        return Response(NewWebhookShown(self.save(Webhook())).data, 201)

    def save(self, hook, partial=False):
        data = self.read(WebhookInput, partial=partial)
        old = {"url": hook.url, "events": hook.events, "is_active": hook.is_active}
        form = WebhookForm(old | data, instance=hook)
        if not form.is_valid():
            raise serializers.ValidationError(form.errors)
        return form.save()


class OneWebhook(Webhooks):
    scopes = {"GET": SCOPE, "PATCH": SCOPE, "DELETE": SCOPE}
    http_method_names = ["get", "patch", "delete", "options"]

    @extend_schema(operation_id="See a webhook", tags=["Webhooks"], responses=WebhookShown)
    def get(self, request, pk):
        return Response(WebhookShown(get_object_or_404(Webhook, pk=pk)).data)

    @extend_schema(
        operation_id="Change a webhook", tags=["Webhooks"], responses=WebhookShown,
        request=WebhookInput(partial=True),
        examples=[OpenApiExample("one", request_only=True, value={"is_active": True})],
    )  # fmt: skip
    def patch(self, request, pk):
        return Response(WebhookShown(self.save(get_object_or_404(Webhook, pk=pk), True)).data)

    @extend_schema(operation_id="Delete a webhook", tags=["Webhooks"], responses={204: None})
    def delete(self, request, pk):
        get_object_or_404(Webhook, pk=pk).delete()
        return Response(status=204)
