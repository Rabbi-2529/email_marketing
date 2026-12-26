import csv
import json
from datetime import timedelta

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.views.decorators.http import require_GET, require_POST

from apps.billing.access import LimitReached
from apps.core.cells import badge, day, edit_button, link
from apps.core.tables import Column, TableView

from . import forms, importer, segments
from .models import (
    Contact,
    ContactList,
    CustomField,
    ImportJob,
    ImportList,
    ListMember,
    Segment,
    Suppression,
    Tag,
    TagMember,
)
from .reader import FileProblem, check_file
from .services import active_fields, add_field, block, contact_ids, join, save_contact
from .values import show_value


def blocked_badge(reason):
    if not reason:
        return badge("Can be emailed", "ok")
    tone = "bad" if reason == Suppression.Reason.COMPLAINED else "warn"
    return badge(Suppression.Reason(reason).label, tone)


# --- Contacts ---------------------------------------------------------------


def filtered(params):
    """Contacts chosen by the filters above the table. Also used by the export."""
    contacts = Contact.objects.all()
    segment = params.get("segment", "")
    if segment.isdecimal():
        chosen = Segment.objects.filter(pk=segment[:18]).first()
        try:
            contacts = segments.people(chosen.rules, chosen.match_all) if chosen else contacts
        except segments.RuleError:
            contacts = contacts.none()
    for name, model in (("list", ListMember), ("tag", TagMember)):
        if params.get(name, "").isdecimal():
            members = model.objects.filter(group_id=params[name][:18])
            contacts = contacts.filter(pk__in=members.values("contact_id"))
    status = params.get("status")
    if status == "ok":
        contacts = contacts.sendable()
    elif status == "blocked":
        contacts = contacts.filter(email__in=Suppression.objects.values("email"))
    return contacts


class ContactsView(TableView):
    template_name = "contacts/contacts.html"
    columns = (
        Column("", select_all=True),
        Column("Contact", ("email",), ("email", "first_name", "last_name", "phone")),
        Column("Lists and tags"),
        Column("Status"),
        Column("Added", ("created_at",)),
    )

    def get_context(self):
        return {
            "lists": ContactList.objects.all(),
            "tags": Tag.objects.all(),
            "segments": Segment.objects.all(),
        }

    def get_queryset(self):
        return filtered(self.request.GET)

    def get_page(self, queryset):
        return queryset.with_blocked().prefetch_related("memberships__group", "taggings__group")

    def row(self, contact):
        groups = [(m.group.name, "plain") for m in contact.memberships.all()]
        groups += [(t.group.name, "info") for t in contact.taggings.all()]
        more = len(groups) - 4
        return [
            format_html(
                '<input type="checkbox" value="{}" data-pick aria-label="Choose {}">',
                contact.pk,
                contact.email,
            ),
            format_html(
                '{}<span class="sub">{}</span>',
                link(contact.email, reverse("contacts:contact_edit", args=[contact.pk])),
                " · ".join(part for part in (contact.full_name, contact.phone) if part),
            ),
            format_html(
                "{}{}",
                format_html_join(" ", "{}", ((badge(*group),) for group in groups[:4])),
                f" and {more} more" if more > 0 else "",
            ),
            blocked_badge(contact.blocked),
            day(timezone.localtime(contact.created_at)),
        ]


def contact_form(request, pk=None):
    contact = get_object_or_404(Contact.objects.with_blocked(), pk=pk) if pk else Contact()
    form = forms.ContactForm(request.POST or None, instance=contact)
    if request.method == "POST" and form.is_valid():
        try:
            save_contact(
                request.company,
                form.save(commit=False),
                lists=form.cleaned_data["lists"],
                tags=form.cleaned_data["tags"],
            )
        except LimitReached as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"{contact} saved.")
            return redirect("contacts:contacts")
    suppression = Suppression.objects.filter(email=contact.email).first() if pk else None
    return render(
        request,
        "contacts/contact_form.html",
        {"form": form, "contact": contact if pk else None, "suppression": suppression},
    )


@require_POST
def contact_delete(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    contact.delete()
    messages.success(request, f"{contact.email} deleted.")
    return redirect("contacts:contacts")


@require_POST
@transaction.atomic
def contacts_bulk(request):
    """One action on the ticked rows."""
    ids = contact_ids(request.POST.getlist("ids"))
    action, _, group = request.POST.get("action", "").partition(":")
    count = f"{len(ids)} contact{'' if len(ids) == 1 else 's'}"
    if not ids:
        messages.error(request, "Tick at least one contact first.")
    elif action in ("list", "tag"):
        model, member = (ContactList, ListMember) if action == "list" else (Tag, TagMember)
        chosen = get_object_or_404(model, pk=group if group.isdecimal() else 0)
        join(member, ids, [chosen.pk])
        messages.success(request, f"{count} added to {chosen}.")
    elif action == "block":
        block(Contact.objects.filter(pk__in=ids).values_list("email", flat=True))
        messages.success(request, f"{count} will not be emailed any more.")
    elif action == "delete":
        Contact.objects.filter(pk__in=ids).delete()
        messages.success(request, f"{count} deleted.")
    else:
        messages.error(request, "Choose what to do.")
    return redirect("contacts:contacts")


def safe_cell(value):
    """Excel runs a cell that starts with = as a formula, so mark those as text."""
    text = str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def csv_response(name):
    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    return response, csv.writer(response)


@require_GET
def contacts_export(request):
    fields = list(active_fields())
    response, writer = csv_response("contacts")
    writer.writerow(
        ["Email", "First name", "Last name", "Phone", *(safe_cell(f) for f in fields), "Status"]
    )
    labels = dict(Suppression.Reason.choices)
    for contact in filtered(request.GET).with_blocked().order_by("pk").iterator(chunk_size=2000):
        details = [show_value(f.kind, contact.data.get(f.key)) for f in fields]
        cells = [contact.email, contact.first_name, contact.last_name, contact.phone, *details]
        writer.writerow([*map(safe_cell, cells), labels.get(contact.blocked, "Can be emailed")])
    return response


# --- Lists and tags ---------------------------------------------------------


class GroupsView(TableView):
    """Lists and tags look and work the same."""

    template_name = "contacts/groups.html"
    default_order = ("name", "pk")
    columns = (
        Column("Name", ("name",), ("name",)),
        Column("Contacts", ("count",)),
        Column("Made on", ("created_at",)),
        Column(""),
    )
    kind = "list"

    def get_context(self):
        return {"kind": self.kind}

    def get_queryset(self):
        model = ContactList if self.kind == "list" else Tag
        return model.objects.annotate(count=Count("members"))

    def row(self, group):
        return [
            format_html(
                '{}<span class="sub">{}</span>',
                link(group.name, f"{reverse('contacts:contacts')}?{self.kind}={group.pk}"),
                getattr(group, "description", ""),
            ),
            f"{group.count:,}",
            day(timezone.localtime(group.created_at)),
            edit_button(reverse(f"contacts:{self.kind}_edit", args=[group.pk])),
        ]


GROUPS = {"list": (ContactList, forms.ListForm), "tag": (Tag, forms.TagForm)}


def group_form(request, kind, pk=None):
    model, form_class = GROUPS[kind]
    group = get_object_or_404(model, pk=pk) if pk else None
    form = form_class(request.POST or None, instance=group)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{form.instance} saved.")
        return redirect(f"contacts:{kind}s")
    return render(request, "contacts/group_form.html", {"form": form, "group": group, "kind": kind})


@require_POST
def group_delete(request, kind, pk):
    group = get_object_or_404(GROUPS[kind][0], pk=pk)
    group.delete()
    messages.success(request, f"{group.name} deleted. The contacts are still here.")
    return redirect(f"contacts:{kind}s")


# --- Own fields -------------------------------------------------------------


def fields(request):
    return render(request, "contacts/fields.html", {"fields": active_fields()})


def field_form(request, pk=None):
    field = get_object_or_404(active_fields(), pk=pk) if pk else None
    form = forms.FieldForm(request.POST or None, instance=field)
    if request.method == "POST" and form.is_valid():
        if field:
            form.save()
        else:
            add_field(form.cleaned_data["label"], form.cleaned_data["kind"])
        messages.success(request, f"{form.cleaned_data['label']} saved.")
        return redirect("contacts:fields")
    return render(request, "contacts/field_form.html", {"form": form, "field": field})


@require_POST
def field_remove(request, pk):
    field = get_object_or_404(active_fields(), pk=pk)
    CustomField.objects.filter(pk=field.pk).update(is_removed=True)
    messages.success(request, f"{field} removed.")
    return redirect("contacts:fields")


# --- Segments ---------------------------------------------------------------


class SegmentsView(TableView):
    template_name = "contacts/segments.html"
    default_order = ("name", "pk")
    columns = (
        Column("Name", ("name",), ("name",)),
        Column("Contacts now"),
        Column("Rules"),
        Column(""),
    )

    def get_queryset(self):
        return Segment.objects.all()

    def row(self, segment):
        try:
            count = f"{segments.people(segment.rules, segment.match_all).count():,}"
        except segments.RuleError:
            count = badge("Needs fixing", "bad")
        return [
            link(segment.name, f"{reverse('contacts:contacts')}?segment={segment.pk}"),
            count,
            f"{len(segment.rules)}, {'all' if segment.match_all else 'any'} must match",
            edit_button(reverse("contacts:segment_edit", args=[segment.pk])),
        ]


def segment_form(request, pk=None):
    segment = get_object_or_404(Segment, pk=pk) if pk else None
    form = forms.SegmentForm(request.POST or None, instance=segment)
    if request.method == "POST" and form.is_valid():
        try:
            form.instance.rules = segments.clean_rules(form.cleaned_data["rules"])
        except segments.RuleError as error:
            form.add_error(None, str(error))
        else:
            form.save()
            messages.success(request, f"{form.instance} saved.")
            return redirect("contacts:segments")
    rules = segment.rules if segment else []
    if request.method == "POST":
        try:
            rules = json.loads(request.POST.get("rules", ""))
        except ValueError:
            rules = []
    setup = {
        "fields": [
            {"name": name, "label": label, "kind": kind}
            for name, (label, kind) in segments.fields().items()
        ],
        "ops": segments.OPS,
        "noValue": sorted(segments.NO_VALUE),
        "groups": {
            "list": [[g.pk, g.name] for g in ContactList.objects.all()],
            "tag": [[g.pk, g.name] for g in Tag.objects.all()],
        },
        "rules": rules,
    }
    return render(
        request, "contacts/segment_form.html", {"form": form, "segment": segment, "setup": setup}
    )


@require_GET
def segment_count(request):
    """How many match, while the rules are still being chosen."""
    try:
        rules = json.loads(request.GET.get("rules", ""))
        found = segments.people(rules, request.GET.get("match") != "any")
        return JsonResponse({"count": found.count(), "sendable": found.sendable().count()})
    except ValueError as error:  # bad JSON, or a RuleError, which is one too
        text = str(error) if isinstance(error, segments.RuleError) else "Bad rules."
        return JsonResponse({"error": text}, status=400)


@require_POST
def segment_delete(request, pk):
    segment = get_object_or_404(Segment, pk=pk)
    segment.delete()
    messages.success(request, f"{segment.name} deleted. The contacts are still here.")
    return redirect("contacts:segments")


# --- Blocked addresses ------------------------------------------------------


class BlockedView(TableView):
    template_name = "contacts/blocked.html"
    columns = (
        Column("Address", ("email",), ("email", "note")),
        Column("Reason", ("reason",)),
        Column("Note"),
        Column("Since", ("created_at",)),
        Column(""),
    )

    def get_context(self):
        return {"reasons": Suppression.Reason.choices}

    def get_queryset(self):
        blocked = Suppression.objects.all()
        reason = self.filter("reason")
        return blocked.filter(reason=reason) if reason else blocked

    def row(self, entry):
        url = reverse("contacts:unblock", args=[entry.pk])
        return [
            entry.email,
            blocked_badge(entry.reason),
            entry.note,
            day(timezone.localtime(entry.created_at)),
            format_html('<a class="btn btn-small" href="{}">Unblock</a>', url)
            if entry.reason in Suppression.REMOVABLE
            else "",
        ]


def block_form(request):
    form = forms.BlockForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        block(form.cleaned_data["emails"], note=form.cleaned_data["note"])
        messages.success(request, "Blocked. These addresses will not be emailed.")
        return redirect("contacts:blocked")
    return render(request, "contacts/block_form.html", {"form": form})


def unblock(request, pk):
    entry = get_object_or_404(Suppression, pk=pk, reason__in=Suppression.REMOVABLE)
    if request.method == "POST":
        entry.delete()
        messages.success(request, f"{entry.email} can be emailed again.")
        return redirect("contacts:blocked")
    return render(request, "contacts/unblock.html", {"entry": entry})


# --- Import -----------------------------------------------------------------


def imports(request):
    jobs = ImportJob.objects.exclude(status=ImportJob.Status.DRAFT).select_related("by")[:50]
    return render(request, "contacts/imports.html", {"jobs": jobs})


def _drop_old_drafts():
    """Files uploaded but never imported hold personal data, so do not keep them."""
    old = timezone.now() - timedelta(days=1)
    for job in ImportJob.objects.filter(status=ImportJob.Status.DRAFT, created_at__lt=old):
        job.file.delete(save=False)
        job.delete()


def import_upload(request):
    form = forms.ImportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        job = form.save(commit=False)
        try:
            job.kind = check_file(upload)
            _drop_old_drafts()
            with transaction.atomic():
                job.file = upload
                job.file_name = upload.name[:200]
                job.by = request.user
                job.consent = forms.CONSENT
                job.save()
                lists = list(form.cleaned_data["lists"])
                name = form.cleaned_data["new_list"].strip()
                if name:
                    same = ContactList.objects.filter(name__iexact=name).first()
                    lists.append(same or ContactList.objects.create(name=name))
                ImportList.objects.bulk_create(
                    [ImportList(job=job, group=group) for group in set(lists)]
                )
        except FileProblem as error:
            form.add_error("file", str(error))
        else:
            return redirect("contacts:import_map", job.pk)
    return render(request, "contacts/import_upload.html", {"form": form})


def import_map(request, pk):
    """Choose what each column holds, then start."""
    job = get_object_or_404(ImportJob, pk=pk)
    if job.status != ImportJob.Status.DRAFT:
        return redirect("contacts:import", pk)
    error = ""
    try:
        columns, total = importer.inspect(job)
    except FileProblem as problem:
        messages.error(request, str(problem))
        return redirect("contacts:import_upload")
    if request.method == "POST":
        chosen = [request.POST.get(f"column_{i}", "") for i in range(len(columns))]
        for column, target in zip(columns, chosen, strict=True):
            column["guess"] = target
        try:
            mapping = importer.clean_mapping(chosen)
        except FileProblem as problem:
            error = str(problem)
        else:
            with transaction.atomic():
                # Only the first of two clicks starts it.
                started = ImportJob.objects.filter(pk=pk, status=ImportJob.Status.DRAFT).update(
                    mapping=mapping, rows_total=total, status=ImportJob.Status.WAITING
                )
                if started:
                    importer.start(job)
            return redirect("contacts:import", pk)
    targets = [
        ("email", "Email"),
        ("first_name", "First name"),
        ("last_name", "Last name"),
        ("phone", "Phone"),
        *((f"data.{f.key}", f.label) for f in active_fields()),
    ]
    return render(
        request,
        "contacts/import_map.html",
        {"job": job, "columns": columns, "total": total, "targets": targets, "error": error},
    )


STUCK_AFTER = timedelta(minutes=2)


def import_detail(request, pk):
    job = get_object_or_404(ImportJob, pk=pk)
    if job.status == ImportJob.Status.DRAFT:
        return redirect("contacts:import_map", pk)
    stuck = job.is_busy and timezone.now() - job.updated_at > STUCK_AFTER
    if "progress" in request.GET:
        return JsonResponse(
            {"busy": job.is_busy, "percent": job.percent, "done": job.rows_done, "stuck": stuck}
        )
    return render(
        request,
        "contacts/import_detail.html",
        {
            "job": job,
            "stuck": stuck,
            "problems": job.problems.all()[:20],
            "problem_count": job.problems.count(),
        },
    )


@require_POST
def import_retry(request, pk):
    """Carry on after a failure, or when no worker picked it up."""
    job = get_object_or_404(ImportJob, pk=pk)
    if job.file and job.status in (
        ImportJob.Status.FAILED,
        ImportJob.Status.WAITING,
        ImportJob.Status.RUNNING,
    ):
        with transaction.atomic():
            ImportJob.objects.filter(pk=pk).update(
                status=ImportJob.Status.WAITING, error="", updated_at=timezone.now()
            )
            importer.start(job)
    return redirect("contacts:import", pk)


@require_GET
def import_problems(request, pk):
    job = get_object_or_404(ImportJob, pk=pk)
    response, writer = csv_response(f"import-{job.pk}-problems")
    writer.writerow(["Row", "Value", "Problem", "Imported"])
    for problem in job.problems.iterator(chunk_size=2000):
        imported = "No" if problem.skipped else "Yes"
        writer.writerow([problem.row, safe_cell(problem.value), problem.text, imported])
    return response
