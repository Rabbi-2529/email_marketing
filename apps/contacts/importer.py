"""The import itself. Works through the file in batches.

Each batch and the count of finished rows are saved in one transaction. If the server
stops halfway, running the job again carries on after the last finished batch, and nobody
is added or counted twice. Two workers on the same job cannot do the same batch either.
"""

import logging
from contextlib import contextmanager
from datetime import timedelta
from itertools import islice

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from apps.billing.access import access_for, forget_access
from apps.billing.usage import room
from apps.companies.models import Company
from apps.core.jobs import company_job

from .models import (
    Contact,
    ImportJob,
    ImportList,
    ImportProblem,
    ListMember,
    Suppression,
    Tag,
    TagMember,
    clean_email,
)
from .reader import FileProblem, rows
from .services import active_fields, join
from .values import as_text, parse_value

logger = logging.getLogger(__name__)

BATCH = 1000
STANDARD = {"email": 254, "first_name": 100, "last_name": 100, "phone": 30}
Status = ImportJob.Status


class AnotherWorker(Exception):
    pass


@company_job
def run_import(company, job_id):
    job = ImportJob.objects.filter(pk=job_id).first()
    if job is None or not job.is_busy:
        return
    try:
        with job.file.open("rb") as file:
            _work(company, job, file)
    except AnotherWorker:
        return
    except (FileProblem, FileNotFoundError) as error:
        text = str(error) if isinstance(error, FileProblem) else "The uploaded file is missing."
        ImportJob.objects.filter(pk=job.pk).update(status=Status.FAILED, error=text)
    except Exception:
        logger.exception("Import %s failed", job.pk)
        ImportJob.objects.filter(pk=job.pk).update(
            status=Status.FAILED,
            error="Something went wrong on our side. Try again: it carries on where it stopped.",
        )


def _work(company, job, file):
    reader = rows(file, job.kind)
    next(reader, None)  # the heading
    done = job.rows_done
    # Emails already handled, so a repeat is spotted anywhere in the file.
    column = job.mapping.index("email")
    seen = {clean_email(as_text(row[column])) for row in islice(reader, done) if column < len(row)}
    fields = {f"data.{f.key}": f for f in active_fields()}
    while batch := list(islice(reader, BATCH)):
        seen |= _save_batch(company, job, done, batch, fields, seen)
        done += len(batch)
    ImportJob.objects.filter(pk=job.pk).update(
        status=Status.DONE, rows_total=done, rows_done=done, error=""
    )
    job.file.delete(save=False)
    ImportJob.objects.filter(pk=job.pk).update(file="")


@transaction.atomic
def _save_batch(company, job, done, batch, fields, seen):
    # The company first, in the same order as everywhere else, so nothing can deadlock.
    Company.objects.select_for_update().get(pk=company.pk)
    fresh = ImportJob.objects.select_for_update().get(pk=job.pk)
    if fresh.rows_done != done or not fresh.is_busy:
        raise AnotherWorker
    company.refresh_from_db()
    forget_access(company)
    if not access_for(company).can_write:
        raise FileProblem("The company's package is not active.")

    problems = []

    def problem(number, value, text, skipped=True):
        problems.append(
            ImportProblem(
                job=job, row=number, value=str(value)[:254], text=text[:200], skipped=skipped
            )
        )

    people, empty = {}, 0
    for number, cells in enumerate(batch, start=done + 2):  # row 1 is the heading
        if not cells:
            empty += 1
            continue
        person = _read_row(job.mapping, fields, cells, number, problem)
        if person is None:
            continue
        email = person.pop("email")
        if email in people or email in seen:
            problem(number, email, "This email is in the file twice. The first one was used.")
            continue
        people[email] = (number, person)

    existing = {c.email: c for c in Contact.objects.filter(email__in=people)}
    new = [email for email in people if email not in existing]
    handled = set(people)
    left = room(company, "contacts")
    if left is not None and len(new) > left:
        for email in new[left:]:
            problem(people.pop(email)[0], email, "Your package's contact limit is reached.")
        new = new[:left]

    Contact.objects.bulk_create(
        [Contact(email=e, source=Contact.Source.IMPORT, **people[e][1]) for e in new]
    )
    changed = []
    if job.update_existing:
        for email, contact in existing.items():
            if _fill(contact, people[email][1]):
                changed.append(contact)
        Contact.objects.bulk_update(
            changed, ["first_name", "last_name", "phone", "data"], batch_size=200
        )

    ids = list(Contact.objects.filter(email__in=people).values_list("pk", flat=True))
    join(
        ListMember, ids, ImportList.objects.filter(job=job).values_list("group_id", flat=True), True
    )
    if job.tag_name:
        tag, _ = Tag.objects.get_or_create(name=job.tag_name)
        join(TagMember, ids, [tag.pk], is_import=True)

    blocked = Suppression.objects.filter(email__in=people).values_list("email", "reason")
    for email, reason in blocked:
        label = Suppression.Reason(reason).label.lower()
        text = f"Saved, but will not be emailed ({label})."
        problem(people[email][0], email, text, skipped=False)
    ImportProblem.objects.bulk_create(problems)

    fresh.status = Status.RUNNING
    fresh.rows_done = done + len(batch)
    fresh.added += len(new)
    fresh.updated += len(changed)
    fresh.unchanged += len(people) - len(new) - len(changed)
    fresh.skipped += sum(p.skipped for p in problems)
    fresh.save()
    return handled


def _read_row(mapping, fields, cells, number, problem):
    person, data = {}, {}
    for target, cell in zip(mapping, cells, strict=False):
        if target in STANDARD:
            text = as_text(cell)
            if target != "email":
                text = text[: STANDARD[target]]
            person[target] = text
        elif target in fields:
            field = fields[target]
            try:
                value = parse_value(field.kind, cell)
            except ValueError as error:
                text = f"{field.label} {error}, so it was left empty."
                problem(number, as_text(cell), text, skipped=False)
                continue
            if value is not None:
                data[field.key] = value
    email = clean_email(person.get("email"))
    try:
        validate_email(email)
        if len(email) > STANDARD["email"]:
            raise ValidationError("long")
    except ValidationError:
        problem(number, email, "The email address is missing." if not email else "Not an email.")
        return None
    return {**person, "email": email, "data": data}


def _fill(contact, person):
    """Copy new details over. An empty cell never wipes what is already known."""
    before = (contact.first_name, contact.last_name, contact.phone, contact.data)
    for name in ("first_name", "last_name", "phone"):
        if person.get(name):
            setattr(contact, name, person[name])
    contact.data = {**contact.data, **person["data"]}
    return before != (contact.first_name, contact.last_name, contact.phone, contact.data)


# --- Before the import: looking at the file ---------------------------------

GUESSES = {
    "email": {"email", "e-mail", "email address", "mail", "ইমেইল"},
    "first_name": {"first name", "firstname", "name", "full name", "given name", "নাম"},
    "last_name": {"last name", "lastname", "surname", "family name"},
    "phone": {"phone", "mobile", "phone number", "mobile number", "cell", "ফোন", "মোবাইল"},
}


def inspect(job):
    """Headings with sample values, a guess for each column, and the number of rows."""
    with job.file.open("rb") as file:
        reader = rows(file, job.kind)
        heading = next(reader, None)
        if not heading:
            raise FileProblem("The first row must hold the column names.")
        samples = list(islice(reader, 3))
        total = len(samples) + sum(1 for _ in reader)
    if not total:
        raise FileProblem("The file has column names but no rows below them.")
    guesses = {alias: name for name, aliases in GUESSES.items() for alias in aliases}
    for field in active_fields():
        guesses[field.label.lower()] = guesses[field.key.lower()] = f"data.{field.key}"
    columns, used = [], set()
    for index, cell in enumerate(heading):
        title = as_text(cell)
        guess = guesses.get(title.lower().replace("_", " "), guesses.get(title.lower(), ""))
        if guess in used:
            guess = ""
        used.add(guess)
        columns.append(
            {
                "title": title or f"Column {index + 1}",
                "samples": [as_text(row[index])[:60] for row in samples if index < len(row)],
                "guess": guess,
            }
        )
    return columns, total


def clean_mapping(mapping):
    """Returns the mapping, or raises FileProblem."""
    allowed = {"", *STANDARD, *(f"data.{f.key}" for f in active_fields())}
    if not all(target in allowed for target in mapping):
        raise FileProblem("One of the chosen fields no longer exists.")
    chosen = [target for target in mapping if target]
    if "email" not in chosen:
        raise FileProblem("Choose which column holds the email address.")
    if len(chosen) != len(set(chosen)):
        raise FileProblem("Two columns go to the same field. Choose one of them.")
    return list(mapping)


def start(job):
    """Hand the job to a worker once the database has it."""
    transaction.on_commit(lambda: run_import.delay(job.company_id, job.pk))


@contextmanager
def keep_file_only_if_saved(job):
    """The database forgets a job that went wrong. The disk would not."""
    try:
        yield
    except Exception:
        if job.file and job.file._committed:
            job.file.delete(save=False)
        raise


def drop_drafts(keep=None):
    """Files uploaded but never imported: those of yesterday, and all but the newest `keep`."""
    drafts = ImportJob.objects.filter(status=ImportJob.Status.DRAFT)
    old = drafts.filter(created_at__lt=timezone.now() - timedelta(days=1))
    for job in {*old, *(drafts[keep:] if keep is not None else ())}:
        job.file.delete(save=False)
        job.delete()
