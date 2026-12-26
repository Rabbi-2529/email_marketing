"""/messages: order updates and other single emails."""

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiExample, extend_schema, extend_schema_serializer
from rest_framework import serializers
from rest_framework.response import Response

from apps.contacts.models import clean_email
from apps.sending.models import Message, Sender
from apps.templates_lib.details import leaks_unsubscribe
from apps.templates_lib.models import EmailTemplate

from .base import CompanyEndpoint, Own, Refused, once
from .messages import BLOCKED, accept

LONGEST = 500_000


def sender_for(address):
    """The company's From address with this email. Without one: their only one."""
    senders = Sender.objects.select_related("domain__server")
    if address:
        found = senders.filter(email__iexact=address).first()
        if found is None:
            raise serializers.ValidationError(f"{address} is not one of your From addresses.")
        return found
    found = list(senders[:2])
    if len(found) != 1:
        raise serializers.ValidationError("Say which of your From addresses to use.")
    return found[0]


class Details(serializers.DictField):
    """Values for {{details}}: words and numbers only."""

    child = serializers.JSONField()

    def to_internal_value(self, data):
        found = super().to_internal_value(data)
        if len(found) > 100:
            raise serializers.ValidationError("At most 100 details.")
        for name, value in found.items():
            if value is not None and not isinstance(value, str | int | float):
                raise serializers.ValidationError(f"{name} must be a text or a number.")
        return {name: "" if v is None else str(v)[:5000] for name, v in found.items()}


@extend_schema_serializer(component_name="NewMessage")
class NewMessage(serializers.Serializer):
    to = serializers.EmailField(help_text="Who gets it.")
    subject = serializers.CharField(
        max_length=250, required=False, help_text="Needed unless a design has one."
    )
    html = serializers.CharField(max_length=LONGEST, required=False, help_text="The email.")
    text = serializers.CharField(
        max_length=LONGEST, required=False,
        help_text="The plain version. Left out, we make it from the HTML.",
    )  # fmt: skip
    template = Own(
        EmailTemplate, required=False, help_text="Id of one of your designs, in place of html."
    )
    data = Details(
        required=False, help_text="Values for the {{details}} in the subject, html or design."
    )
    reply_to = serializers.EmailField(required=False, help_text="Where answers go.")
    reference = serializers.CharField(
        max_length=100, required=False,
        help_text="Your own number for it. Webhooks give it back to you.",
    )  # fmt: skip

    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = serializers.EmailField(  # a reserved word in Python
            required=False,
            help_text="One of your From addresses. Can be left out if you have only one.",
        )
        return fields

    def validate_to(self, value):
        return clean_email(value)

    def validate(self, data):
        if data.get("template"):
            if data.get("html") or data.get("text"):
                raise serializers.ValidationError("Send a template or html, not both.")
        elif not data.get("subject"):
            raise serializers.ValidationError({"subject": ["Write a subject."]})
        elif not data.get("html") and not data.get("text"):
            raise serializers.ValidationError({"html": ["Send html, text or a template."]})
        for name in ("html", "text"):
            if leaks_unsubscribe(data.get(name, "")):
                problem = 'It must be a link of its own: href="{{unsubscribe_url}}"'
                raise serializers.ValidationError({name: [problem]})
        try:
            data["from"] = sender_for(data.get("from"))
        except serializers.ValidationError as error:
            raise serializers.ValidationError({"from": error.detail}) from None
        return data


class NewMessages(serializers.Serializer):
    messages = NewMessage(
        many=True, allow_empty=False, max_length=500, help_text="Each as in “Send an email”."
    )


class MessageShown(serializers.ModelSerializer):
    id = serializers.CharField(source="uid")

    class Meta:
        model = Message
        fields = ["id", "to", "subject", "status", "error", "reference", "created_at", "sent_at",
                  "bounced_at", "complained_at", "unsubscribed_at"]  # fmt: skip

    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = serializers.CharField(source="from_email")
        return fields


class Taken(serializers.Serializer):
    id = serializers.CharField(allow_null=True)
    to = serializers.CharField()
    status = serializers.CharField(help_text="queued, or refused with an error.")
    error = serializers.CharField(required=False)


class TakenList(serializers.Serializer):
    messages = Taken(many=True, help_text="Each with id, to, status and, if refused, error.")


class Messages(CompanyEndpoint):
    scopes = {"POST": "messages.send", "GET": "messages.send"}

    @extend_schema(
        operation_id="Send an email", tags=["Emails"], request=NewMessage,
        responses={202: MessageShown},
        description="It is sent within seconds. If the mail server is busy we keep trying for a "
        "day. Blocked addresses are refused with the code `blocked`.",
        examples=[OpenApiExample("order", request_only=True, value={
            "to": "nadia@example.com",
            "subject": "Your order {{order}} is on its way",
            "html": "<p>Hello {{first_name|there}}, your parcel arrives {{day}}.</p>",
            "data": {"order": "A-1042", "day": "tomorrow"},
            "reference": "A-1042",
        })],
    )  # fmt: skip
    @once
    def post(self, request):
        [message] = accept(self.company, [self.read(NewMessage)])
        if message is None:
            raise Refused(422, "blocked", BLOCKED)
        return Response(MessageShown(message).data, 202)

    @extend_schema(
        operation_id="List emails", tags=["Emails"], responses=MessageShown(many=True),
        description="Newest first. Filter with `reference` or `to`.",
    )  # fmt: skip
    def get(self, request):
        rows = Message.objects.filter(kind=Message.Kind.API)
        if reference := request.query_params.get("reference"):
            rows = rows.filter(reference=reference)
        if to := request.query_params.get("to"):
            rows = rows.filter(to=clean_email(to))
        return self.page(rows, lambda found: MessageShown(found, many=True).data, True)


class MessageBatch(CompanyEndpoint):
    scopes = {"POST": "messages.send"}

    @extend_schema(
        operation_id="Send many emails", tags=["Emails"], request=NewMessages,
        responses={202: TakenList},
        description="Up to 500 emails, each with its own details. The answer has one line for "
        "each, in the same order. Blocked addresses are refused, the others still go.",
        examples=[OpenApiExample("two", request_only=True, value={"messages": [
            {"to": "nadia@example.com", "template": 12, "data": {"points": 120}},
            {"to": "karim@example.com", "template": 12, "data": {"points": 45}},
        ]})],
    )  # fmt: skip
    @once
    def post(self, request):
        items = self.read(NewMessages)["messages"]
        answers = [
            {"id": row.uid, "to": item["to"], "status": "queued"} if row
            else {"id": None, "to": item["to"], "status": "refused", "error": BLOCKED}
            for item, row in zip(items, accept(self.company, items), strict=True)
        ]  # fmt: skip
        return Response({"messages": answers}, 202)


class OneMessage(CompanyEndpoint):
    scopes = {"GET": "messages.send"}

    @extend_schema(operation_id="See one email", tags=["Emails"], responses=MessageShown,
                   description="`status` is queued, sending, sent, failed or unsure. Unsure means "
                   "the connection broke at the last moment: it may have arrived, so it is not "
                   "sent again.")  # fmt: skip
    def get(self, request, uid):
        row = get_object_or_404(Message, uid=uid, kind=Message.Kind.API)
        return Response(MessageShown(row).data)
