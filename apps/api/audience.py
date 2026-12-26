"""/contacts, /lists, /tags, /segments and imports."""

import csv
from io import StringIO

from django.core.files.base import ContentFile
from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework import serializers
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.contacts import importer, segments
from apps.contacts.forms import CONSENT
from apps.contacts.models import (
    Contact,
    ContactList,
    ImportJob,
    ImportList,
    ListMember,
    Segment,
    Tag,
    TagMember,
    clean_email,
)
from apps.contacts.reader import check_file
from apps.contacts.services import active_fields, join, save_contact
from apps.contacts.values import parse_value

from .base import CompanyEndpoint, once, own_list

READ, WRITE = "contacts.read", "contacts.write"
STANDARD = ("email", "first_name", "last_name", "phone")


# --- Contacts ---------------------------------------------------------------


class ContactInput(serializers.Serializer):
    email = serializers.EmailField()
    first_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    phone = serializers.CharField(max_length=30, required=False, allow_blank=True)
    data = serializers.DictField(
        required=False, help_text="Your own fields, by key. Send null to empty one."
    )
    lists = own_list(ContactList, help_text="Ids of lists.")
    tags = serializers.ListField(
        child=serializers.CharField(max_length=80), required=False, max_length=50,
        help_text="Names of tags. New names are made.",
    )  # fmt: skip

    def validate_email(self, value):
        return clean_email(value)

    def validate_data(self, value):
        known = {field.key: field for field in active_fields()}
        found, problems = {}, {}
        for key, raw in value.items():
            if key not in known:
                problems[key] = ["You have no field with this key."]
                continue
            try:
                found[key] = parse_value(known[key].kind, raw)
            except ValueError as error:
                problems[key] = [f"This {error}."]
        if problems:
            raise serializers.ValidationError(problems)
        return found


class ContactShown(serializers.Serializer):
    id = serializers.IntegerField()
    email = serializers.EmailField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    phone = serializers.CharField()
    data = serializers.DictField()
    blocked = serializers.CharField(
        allow_null=True,
        help_text="null if you may email them, else unsubscribed, bounced, complained or manual.",
    )
    lists = serializers.ListField(child=serializers.IntegerField())
    tags = serializers.ListField(child=serializers.CharField())
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


def show_contacts(rows):
    ids = [row.pk for row in rows]
    lists, tags = {}, {}
    for contact, group in ListMember.objects.filter(contact__in=ids).values_list(
        "contact_id", "group_id"
    ):
        lists.setdefault(contact, []).append(group)
    for contact, name in TagMember.objects.filter(contact__in=ids).values_list(
        "contact_id", "group__name"
    ):
        tags.setdefault(contact, []).append(name)
    for row in rows:
        row.lists, row.tags = sorted(lists.get(row.pk, [])), sorted(tags.get(row.pk, []))
    return ContactShown(rows, many=True).data


def show_contact(pk):
    return show_contacts([Contact.objects.with_blocked().get(pk=pk)])[0]


def tags_named(names):
    found = []
    for name in dict.fromkeys(name.strip() for name in names if name.strip()):
        found.append(Tag.objects.filter(name__iexact=name).first() or Tag.objects.create(name=name))
    return found


@transaction.atomic
def save(company, contact, data, replace):
    """`replace`: the lists and tags become exactly these. Otherwise they are added."""
    for name in STANDARD:
        if name in data:
            setattr(contact, name, data[name])
    contact.data = {
        key: value
        for key, value in {**contact.data, **data.get("data", {})}.items()
        if value is not None
    }
    lists = data.get("lists")
    tags = tags_named(data["tags"]) if "tags" in data else None
    if replace:
        return save_contact(company, contact, lists=lists, tags=tags)
    save_contact(company, contact)
    join(ListMember, [contact.pk], [group.pk for group in lists or []])
    join(TagMember, [contact.pk], [tag.pk for tag in tags or []])
    return contact


class Contacts(CompanyEndpoint):
    scopes = {"GET": READ, "POST": WRITE}

    @extend_schema(
        operation_id="List contacts", tags=["Contacts"], responses=ContactShown(many=True),
        description="Filter with `email`, `list`, `tag` or `segment` (ids).",
    )  # fmt: skip
    def get(self, request):
        rows = Contact.objects.all()
        if email := request.query_params.get("email"):
            rows = rows.filter(email=clean_email(email))
        if pk := self.number("list", 0, 10**18):
            rows = rows.filter(pk__in=ListMember.objects.filter(group=pk).values("contact_id"))
        if pk := self.number("tag", 0, 10**18):
            rows = rows.filter(pk__in=TagMember.objects.filter(group=pk).values("contact_id"))
        if pk := self.number("segment", 0, 10**18):
            chosen = get_object_or_404(Segment, pk=pk)
            try:
                rows = rows.filter(
                    pk__in=segments.people(chosen.rules, chosen.match_all).values("pk")
                )
            except segments.RuleError as error:
                raise serializers.ValidationError({"segment": [str(error)]}) from None
        return self.page(rows.with_blocked(), show_contacts)

    @extend_schema(
        operation_id="Save a contact", tags=["Contacts"], request=ContactInput,
        responses={201: ContactShown, 200: ContactShown},
        description="Adds the person, or changes them if you already have this email. Fields you "
        "leave out stay as they are. Lists and tags are added to those they have.",
        examples=[OpenApiExample("one", request_only=True, value={
            "email": "nadia@example.com", "first_name": "Nadia", "tags": ["VIP"],
        })],
    )  # fmt: skip
    @once
    def post(self, request):
        data = self.read(ContactInput)
        contact = Contact.objects.filter(email=data["email"]).first()
        is_new = contact is None
        contact = save(
            self.company, contact or Contact(source=Contact.Source.API), data, replace=False
        )
        return Response(show_contact(contact.pk), 201 if is_new else 200)


class OneContact(CompanyEndpoint):
    scopes = {"GET": READ, "PATCH": WRITE, "DELETE": WRITE}

    @extend_schema(operation_id="See a contact", tags=["Contacts"], responses=ContactShown)
    def get(self, request, pk):
        get_object_or_404(Contact, pk=pk)
        return Response(show_contact(pk))

    @extend_schema(
        operation_id="Change a contact", tags=["Contacts"], request=ContactInput(partial=True),
        responses=ContactShown,
        description="Lists and tags become exactly those you send. Leave them out to keep them.",
        examples=[OpenApiExample("one", request_only=True, value={"phone": "01700000000"})],
    )  # fmt: skip
    def patch(self, request, pk):
        contact = get_object_or_404(Contact, pk=pk)
        data = self.read(ContactInput, partial=True)
        email = data.get("email")
        if email and Contact.objects.filter(email=email).exclude(pk=pk).exists():
            raise serializers.ValidationError({"email": ["Another contact has this email."]})
        save(self.company, contact, data, replace=True)
        return Response(show_contact(pk))

    @extend_schema(
        operation_id="Delete a contact", tags=["Contacts"], responses={204: None},
        description="If they unsubscribed, we remember that even after this.",
    )  # fmt: skip
    def delete(self, request, pk):
        get_object_or_404(Contact, pk=pk).delete()
        return Response(status=204)


# --- Imports ----------------------------------------------------------------


class ImportInput(serializers.Serializer):
    consent = serializers.BooleanField(help_text=f"Must be true. You confirm: {CONSENT}")
    contacts = serializers.ListField(
        child=serializers.DictField(), required=False, max_length=10_000,
        help_text="Up to 10,000, each with email, first_name, last_name, phone or your own keys.",
    )  # fmt: skip
    file = serializers.FileField(
        required=False, help_text="Or a CSV or Excel file, sent as multipart/form-data."
    )
    lists = own_list(ContactList, help_text="Ids of lists to put them in.")
    tag = serializers.CharField(max_length=80, required=False)
    update_existing = serializers.BooleanField(default=True)

    def validate_consent(self, value):
        if not value:
            raise serializers.ValidationError("You can only import people who agreed.")
        return value

    def validate(self, data):
        if bool(data.get("contacts")) == bool(data.get("file")):
            raise serializers.ValidationError("Send either contacts or a file.")
        return data


class ImportShown(serializers.ModelSerializer):
    class Meta:
        model = ImportJob
        fields = ["id", "status", "rows_total", "rows_done", "added", "updated", "unchanged",
                  "skipped", "error"]  # fmt: skip


class Imports(CompanyEndpoint):
    scopes = {"POST": WRITE}
    parser_classes = [JSONParser, MultiPartParser]

    @extend_schema(
        operation_id="Import many contacts", tags=["Contacts"], request=ImportInput,
        responses={202: ImportShown},
        description="Runs in the background. Ask for its progress with the id you get.",
        examples=[OpenApiExample("some", request_only=True, value={
            "consent": True,
            "contacts": [{"email": "nadia@example.com", "first_name": "Nadia"},
                         {"email": "karim@example.com", "first_name": "Karim"}],
            "tag": "Web shop",
        })],
    )  # fmt: skip
    @once
    def post(self, request):
        data = self.read(ImportInput)
        job = ImportJob(
            consent=CONSENT, tag_name=data.get("tag", ""), update_existing=data["update_existing"]
        )
        if file := data.get("file"):
            job.kind, job.file_name = check_file(file), file.name[:200]
        else:
            job.kind, job.file_name = "csv", "API"
            file, mapping = self.as_file(data["contacts"])
        with importer.keep_file_only_if_saved(job), transaction.atomic():
            job.file = file
            job.save()
            columns, job.rows_total = importer.inspect(job)
            if data.get("file"):
                mapping = importer.clean_mapping([column["guess"] for column in columns])
            job.mapping, job.status = mapping, ImportJob.Status.WAITING
            job.save()
            ImportList.objects.bulk_create(
                ImportList(job=job, group=group) for group in set(data.get("lists", []))
            )
            importer.start(job)
        return Response(ImportShown(job).data, 202)

    @staticmethod
    def as_file(contacts):
        """The importer reads files, so that is what the list becomes."""
        targets = {name: name for name in STANDARD}
        targets |= {field.key: f"data.{field.key}" for field in active_fields()}
        used = list(dict.fromkeys(key for row in contacts for key in row))
        if unknown := [key for key in used if key not in targets]:
            raise serializers.ValidationError({"contacts": [f"You have no field “{unknown[0]}”."]})
        if "email" not in used:
            raise serializers.ValidationError({"contacts": ["Every contact needs an email."]})
        out = StringIO()
        writer = csv.writer(out)
        writer.writerow(used)
        for row in contacts:
            writer.writerow("" if row.get(key) is None else row[key] for key in used)
        file = ContentFile(out.getvalue().encode("utf-8-sig"), "contacts.csv")
        return file, [targets[key] for key in used]


class OneImport(CompanyEndpoint):
    scopes = {"GET": WRITE}

    @extend_schema(operation_id="See an import", tags=["Contacts"], responses=ImportShown)
    def get(self, request, pk):
        return Response(ImportShown(get_object_or_404(ImportJob, pk=pk)).data)


# --- Lists, tags and segments -----------------------------------------------


class GroupInput(serializers.Serializer):
    name = serializers.CharField(max_length=80)


class ListInput(GroupInput):
    description = serializers.CharField(max_length=200, required=False, allow_blank=True)


class SegmentInput(GroupInput):
    match_all = serializers.BooleanField(
        required=False, help_text="true: all rules must match. false: any of them."
    )
    rules = serializers.ListField(
        child=serializers.DictField(),
        help_text='For example {"field": "first_name", "op": "filled", "value": ""}. Make one in '
        "the panel and read it here to see how rules look.",
    )

    def validate_rules(self, value):
        try:
            return segments.clean_rules(value)
        except segments.RuleError as error:
            raise serializers.ValidationError(str(error)) from None


class GroupShown(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    created_at = serializers.DateTimeField()


class ListShown(GroupShown):
    description = serializers.CharField()


class SegmentShown(GroupShown):
    match_all = serializers.BooleanField()
    rules = serializers.ListField(child=serializers.DictField())


class Groups(CompanyEndpoint):
    scopes = {"GET": READ, "POST": WRITE}
    model = shown = given = None

    def get(self, request):
        return self.page(self.model.objects.all(), lambda rows: self.shown(rows, many=True).data)

    @once
    def post(self, request):
        data = self.read(self.given)
        self.check_name(data["name"])
        return Response(self.shown(self.model.objects.create(**data)).data, 201)

    def check_name(self, name, pk=None):
        if self.model.objects.filter(name__iexact=name).exclude(pk=pk).exists():
            raise serializers.ValidationError({"name": ["You already have one with this name."]})


class OneGroup(Groups):
    scopes = {"GET": READ, "PATCH": WRITE, "DELETE": WRITE}
    http_method_names = ["get", "patch", "delete", "options"]

    def get(self, request, pk):
        return Response(self.shown(get_object_or_404(self.model, pk=pk)).data)

    def patch(self, request, pk):
        group = get_object_or_404(self.model, pk=pk)
        data = self.read(self.given, partial=True)
        if "name" in data:
            self.check_name(data["name"], pk)
        for name, value in data.items():
            setattr(group, name, value)
        group.save()
        return Response(self.shown(group).data)

    def delete(self, request, pk):
        get_object_or_404(self.model, pk=pk).delete()
        return Response(status=204)


def group_endpoints(word, model_, shown_, given_, example):
    """The two addresses of lists, of tags and of segments."""
    tag = f"{word.capitalize()}s"
    common = {"model": model_, "shown": shown_, "given": given_}

    def described(view, **methods):
        for name, options in methods.items():
            function = getattr(view, name)

            def own(self, *args, _call=function, **kwargs):
                return _call(self, *args, **kwargs)

            setattr(view, name, extend_schema(tags=[tag], **options)(own))
        return view

    sample = [OpenApiExample("one", request_only=True, value=example)]
    many = described(
        type(f"{tag}Endpoint", (Groups,), common),
        get={"operation_id": f"List {word}s", "responses": shown_(many=True)},
        post={"operation_id": f"Add a {word}", "request": given_, "responses": {201: shown_},
              "examples": sample},
    )  # fmt: skip
    one = described(
        type(f"One{tag}Endpoint", (OneGroup,), common),
        get={"operation_id": f"See a {word}", "responses": shown_},
        patch={"operation_id": f"Change a {word}", "request": given_(partial=True),
               "responses": shown_, "examples": sample},
        delete={"operation_id": f"Delete a {word}", "responses": {204: None},
                "description": "The contacts stay."},
    )  # fmt: skip
    return many, one


Lists, OneList = group_endpoints("list", ContactList, ListShown, ListInput, {"name": "Newsletter"})
Tags, OneTag = group_endpoints("tag", Tag, GroupShown, GroupInput, {"name": "VIP"})
Segments, OneSegment = group_endpoints(
    "segment", Segment, SegmentShown, SegmentInput,
    {"name": "With a phone", "rules": [{"field": "phone", "op": "filled", "value": ""}]},
)  # fmt: skip
