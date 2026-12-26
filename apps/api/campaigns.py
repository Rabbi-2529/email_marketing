"""/templates and /campaigns."""

from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework import serializers
from rest_framework.response import Response

from apps.campaigns import services
from apps.campaigns.forms import CampaignForm
from apps.campaigns.models import Campaign
from apps.contacts.models import ContactList, Segment
from apps.templates_lib.details import sample_values
from apps.templates_lib.models import EmailTemplate
from apps.templates_lib.services import Draft

from .base import CompanyEndpoint, Own, once, own_list
from .sending import Details, sender_for

READ, WRITE, SEND = "campaigns.read", "campaigns.write", "campaigns.send"


# --- Designs ----------------------------------------------------------------


class TemplateShown(serializers.ModelSerializer):
    class Meta:
        model = EmailTemplate
        fields = ["id", "name", "kind", "subject", "preheader", "created_at", "updated_at"]


class RenderInput(serializers.Serializer):
    data = Details(required=False, help_text="Values for the {{details}}.")


class Rendered(serializers.Serializer):
    subject = serializers.CharField()
    html = serializers.CharField()
    text = serializers.CharField()
    problems = serializers.ListField(
        child=serializers.CharField(), help_text="What to finish before it can be sent."
    )


class Templates(CompanyEndpoint):
    scopes = {"GET": "templates.read"}

    @extend_schema(operation_id="List designs", tags=["Designs"],
                   responses=TemplateShown(many=True))  # fmt: skip
    def get(self, request):
        rows = EmailTemplate.objects.filter(is_quick=False)
        return self.page(rows, lambda found: TemplateShown(found, many=True).data)


class OneTemplate(CompanyEndpoint):
    scopes = {"GET": "templates.read"}

    @extend_schema(operation_id="See a design", tags=["Designs"], responses=TemplateShown)
    def get(self, request, pk):
        return Response(TemplateShown(get_object_or_404(EmailTemplate, pk=pk)).data)


class Render(CompanyEndpoint):
    scopes = {"POST": "templates.read"}

    @extend_schema(
        operation_id="Fill in a design", tags=["Designs"], request=RenderInput,
        responses=Rendered,
        description="The finished email, without sending it. Details you leave out get invented "
        "values.",
        examples=[OpenApiExample("one", request_only=True,
                                 value={"data": {"first_name": "Nadia"}})],
    )  # fmt: skip
    def post(self, request, pk):
        design = get_object_or_404(EmailTemplate, pk=pk)
        draft = Draft(self.company, design.design, design.subject, design.preheader)
        values = sample_values(self.company) | self.read(RenderInput).get("data", {})
        subject, html, text = draft.compile().fill(values)
        problems = [problem["text"] for problem in draft.problems]
        return Response({"subject": subject, "html": html, "text": text, "problems": problems})


# --- Campaigns --------------------------------------------------------------


class CampaignInput(serializers.Serializer):
    name = serializers.CharField(max_length=100, help_text="Only you see this.")
    template = Own(EmailTemplate, help_text="Id of a design.")
    everyone = serializers.BooleanField(default=False, help_text="Send to all your contacts.")
    lists = own_list(ContactList, help_text="People in any of these lists get it.")
    segments = own_list(Segment, help_text="And people in any of these segments.")
    not_lists = own_list(ContactList, help_text="But not people in these lists.")
    not_segments = own_list(Segment, help_text="And not people in these segments.")
    per_hour = serializers.IntegerField(
        min_value=10, max_value=10**9, required=False, allow_null=True, help_text="Send slowly."
    )
    track = serializers.BooleanField(default=True, help_text="Count opens and clicks.")

    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = serializers.EmailField(
            required=False,
            help_text="One of your From addresses. Can be left out if you have only one.",
        )
        return fields


class CampaignShown(serializers.ModelSerializer):
    template = serializers.IntegerField(source="email_id", allow_null=True)
    audience = serializers.DictField()

    class Meta:
        model = Campaign
        fields = ["id", "name", "status", "note", "template", "everyone", "audience",
                  "per_hour", "track", "total", "send_at", "started_at", "finished_at",
                  "created_at"]  # fmt: skip

    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = serializers.CharField(source="sender.email", default=None)
        return fields


SAMPLE = {"name": "Eid offer", "template": 12, "lists": [3]}


class Campaigns(CompanyEndpoint):
    scopes = {"GET": READ, "POST": WRITE}

    @extend_schema(operation_id="List campaigns", tags=["Campaigns"],
                   responses=CampaignShown(many=True), description="Newest first.")  # fmt: skip
    def get(self, request):
        rows = Campaign.objects.filter(is_auto=False).select_related("sender")
        return self.page(rows, lambda found: CampaignShown(found, many=True).data, True)

    @extend_schema(
        operation_id="Make a campaign", tags=["Campaigns"], request=CampaignInput,
        responses={201: CampaignShown},
        description="It is a draft. Nothing leaves before you send it.",
        examples=[OpenApiExample("one", request_only=True, value=SAMPLE)],
    )  # fmt: skip
    @once
    def post(self, request):
        return Response(CampaignShown(self.save(Campaign())).data, 201)

    def save(self, campaign):
        """Through the same form as the panel, so the same rules hold."""
        data = self.read(CampaignInput)
        try:
            sender = sender_for(data.get("from"))
        except serializers.ValidationError as error:
            raise serializers.ValidationError({"from": error.detail}) from None
        groups = ("lists", "segments", "not_lists", "not_segments")
        form = CampaignForm(
            {
                "name": data["name"],
                "email": data["template"].pk,
                "sender": sender.pk,
                "who": "everyone" if data["everyone"] else "some",
                "per_hour": data.get("per_hour"),
                "track": data["track"],
                **{name: [row.pk for row in data.get(name, [])] for name in groups},
            },
            instance=campaign,
        )
        if not form.is_valid():
            raise serializers.ValidationError(form.errors)
        return form.save()


class OneCampaign(Campaigns):
    scopes = {"GET": READ, "PUT": WRITE, "DELETE": WRITE}
    http_method_names = ["get", "put", "delete", "options"]

    @extend_schema(operation_id="See a campaign", tags=["Campaigns"], responses=CampaignShown)
    def get(self, request, pk):
        return Response(CampaignShown(get_object_or_404(Campaign, is_auto=False, pk=pk)).data)

    def draft(self, pk):
        campaign = get_object_or_404(Campaign, is_auto=False, pk=pk)
        if campaign.status != Campaign.Status.DRAFT:
            raise services.CampaignError("Only a draft can be changed or deleted.")
        return campaign

    @extend_schema(
        operation_id="Change a draft", tags=["Campaigns"], request=CampaignInput,
        responses=CampaignShown, description="Send all of its fields again.",
        examples=[OpenApiExample("one", request_only=True, value=SAMPLE)],
    )  # fmt: skip
    def put(self, request, pk):
        campaign = self.draft(pk)
        if campaign.is_direct:
            raise services.CampaignError("This was made on the Send Email page. Change it there.")
        return Response(CampaignShown(self.save(campaign)).data)

    @extend_schema(operation_id="Delete a draft", tags=["Campaigns"], responses={204: None})
    def delete(self, request, pk):
        self.draft(pk).delete()
        return Response(status=204)


class SendInput(serializers.Serializer):
    send_at = serializers.DateTimeField(
        required=False, help_text="Leave out to send now. With a time zone, such as +06:00."
    )


class SendCampaign(CompanyEndpoint):
    scopes = {"POST": SEND}

    @extend_schema(
        operation_id="Send or schedule a campaign", tags=["Campaigns"], request=SendInput,
        responses={202: CampaignShown},
        description="Goes through the same checks as in the panel. If something is missing, the "
        "answer says what.",
        examples=[OpenApiExample("later", request_only=True,
                                 value={"send_at": "2027-03-20T10:00:00+06:00"})],
    )  # fmt: skip
    @once
    def post(self, request, pk):
        campaign = get_object_or_404(Campaign, is_auto=False, pk=pk)
        send_at = self.read(SendInput).get("send_at")
        if send_at and timezone.is_naive(send_at):
            send_at = timezone.make_aware(send_at)
        services.approve(self.company, campaign, None, send_at)
        campaign.refresh_from_db()
        return Response(CampaignShown(campaign).data, 202)


class SteerInput(serializers.Serializer):
    action = serializers.ChoiceField(
        ["pause", "resume", "stop", "unschedule"],
        help_text="Stop is for good. Unschedule makes it a draft again.",
    )


class SteerCampaign(CompanyEndpoint):
    scopes = {"POST": SEND}

    @extend_schema(
        operation_id="Pause, resume or stop", tags=["Campaigns"], request=SteerInput,
        responses=CampaignShown,
        examples=[OpenApiExample("one", request_only=True, value={"action": "pause"})],
    )  # fmt: skip
    def post(self, request, pk):
        campaign = get_object_or_404(Campaign, is_auto=False, pk=pk)
        action = self.read(SteerInput)["action"]
        if action in ("resume", "stop"):
            getattr(services, action)(self.company, campaign)
        else:
            getattr(services, action)(campaign)
        campaign.refresh_from_db()
        return Response(CampaignShown(campaign).data)


class LinkShown(serializers.Serializer):
    url = serializers.CharField()
    people = serializers.IntegerField()


class Stats(serializers.Serializer):
    status = serializers.CharField()
    total = serializers.IntegerField()
    waiting = serializers.IntegerField()
    sent = serializers.IntegerField()
    failed = serializers.IntegerField()
    skipped = serializers.IntegerField()
    unsure = serializers.IntegerField()
    opened = serializers.IntegerField()
    clicked = serializers.IntegerField()
    bounced = serializers.IntegerField()
    complained = serializers.IntegerField()
    unsubscribed = serializers.IntegerField()
    links = LinkShown(many=True)


class CampaignStats(CompanyEndpoint):
    scopes = {"GET": READ}

    @extend_schema(operation_id="See the results", tags=["Campaigns"], responses=Stats,
                   description="Numbers of people. Opens are an estimate, since some mail apps "
                   "hide them.")  # fmt: skip
    def get(self, request, pk):
        campaign = get_object_or_404(Campaign, is_auto=False, pk=pk)
        counts, found = services.counts(campaign), services.report(campaign)
        values = {**counts, **found, "status": campaign.status, "waiting": counts["left"]}
        return Response(Stats(values).data)
