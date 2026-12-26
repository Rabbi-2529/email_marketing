"""POST /events: a shop or app tells us what somebody did."""

from django.db import transaction
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework import serializers
from rest_framework.response import Response

from apps.automations.services import record
from apps.contacts.models import Contact, clean_email
from apps.contacts.services import save_contact

from .base import CompanyEndpoint, once


class EventInput(serializers.Serializer):
    event = serializers.RegexField(
        r"^[a-z0-9_-]{1,40}$",
        help_text="`cart_updated` each time a cart changes, `order_placed` when the order is in, "
        "or your own name.",
    )
    email = serializers.EmailField()
    first_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    details = serializers.DictField(
        child=serializers.CharField(max_length=500, allow_blank=True), required=False,
        help_text="For carts: cart_id, cart_total and cart_items. Emails show them as "
        "{{cart_total}}.",
    )  # fmt: skip

    def validate_details(self, value):
        if len(value) > 20:
            raise serializers.ValidationError("Send 20 details or fewer.")
        return value


class EventShown(serializers.Serializer):
    contact = serializers.IntegerField(help_text="Id of the contact. Made if it was not there.")
    automations = serializers.IntegerField(help_text="How many automations this reached.")


SAMPLE = {
    "event": "cart_updated",
    "email": "nadia@example.com",
    "first_name": "Nadia",
    "details": {"cart_id": "A100", "cart_total": "1,250 Tk", "cart_items": "Red saree, size M"},
}


class Events(CompanyEndpoint):
    scopes = {"POST": "contacts.write"}

    @extend_schema(
        operation_id="Report an event", tags=["Automations"], request=EventInput,
        responses={202: EventShown},
        description="Starts, updates or ends automations. Report only people who agreed to get "
        "your emails.",
        examples=[OpenApiExample("one", request_only=True, value=SAMPLE)],
    )  # fmt: skip
    @once
    def post(self, request):
        data = self.read(EventInput)
        with transaction.atomic():
            email = clean_email(data["email"])
            contact = Contact.objects.filter(email=email).first()
            if contact is None:
                contact = Contact(
                    email=email,
                    first_name=data.get("first_name", ""),
                    last_name=data.get("last_name", ""),
                    source=Contact.Source.API,
                )
                save_contact(self.company, contact)
            touched = record(contact, data["event"], data.get("details", {}))
        return Response({"contact": contact.pk, "automations": touched}, 202)
