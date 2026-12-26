from django.db import transaction
from django.utils.text import slugify

from apps.billing.usage import require_room

from .models import Contact, CustomField, ListMember, Suppression, TagMember, clean_email

RESERVED_KEYS = {"email", "first_name", "last_name", "phone", "company", "unsubscribe_url"}


def active_fields():
    return CustomField.objects.filter(is_removed=False)


def add_field(label, kind):
    base = slugify(label).replace("-", "_")[:50] or "field"
    taken = RESERVED_KEYS | set(CustomField.objects.values_list("key", flat=True))
    key, number = base, 1
    while key in taken:
        number += 1
        key = f"{base}_{number}"
    return CustomField.objects.create(label=label, kind=kind, key=key)


@transaction.atomic
def save_contact(company, contact, *, lists=None, tags=None):
    """Save one contact, and set its lists and tags when given."""
    if contact.pk is None:
        require_room(company, "contacts")
    contact.save()
    for model, groups in ((ListMember, lists), (TagMember, tags)):
        if groups is None:
            continue
        current = model.objects.filter(contact=contact)
        current.exclude(group__in=groups).delete()
        join(model, [contact.pk], [group.pk for group in groups])
    return contact


def join(model, contact_ids, group_ids, is_import=False):
    """Put contacts in lists or tags. Those already there are left alone."""
    model.objects.bulk_create(
        [
            model(contact_id=c, group_id=g, is_import=is_import)
            for g in group_ids
            for c in contact_ids
        ],
        ignore_conflicts=True,
        batch_size=2000,
    )


def block(emails, reason=Suppression.Reason.MANUAL, note=""):
    """Stop emailing these addresses. An address keeps its first reason."""
    Suppression.objects.bulk_create(
        [Suppression(email=e, reason=reason, note=note) for e in {clean_email(e) for e in emails}],
        ignore_conflicts=True,
    )


def contact_ids(ids):
    """Only ids that belong to this company, from a list the browser sent."""
    numbers = [int(i) for i in ids if str(i).isdecimal() and len(str(i)) < 19][:500]
    return list(Contact.objects.filter(pk__in=numbers).values_list("pk", flat=True))
