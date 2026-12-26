"""Who a campaign goes to."""

from django.db.models import Q

from apps.contacts.models import Contact, ContactList, ListMember, Segment
from apps.contacts.segments import RuleError, people

GROUPS = {"lists": ContactList, "segments": Segment, "not_lists": ContactList,
          "not_segments": Segment}  # fmt: skip


class AudienceError(ValueError):
    """The message is written for the person making the campaign."""


def _found(model, ids):
    """The chosen lists or segments. One that is gone stops everything: leaving it out could
    email people who were meant to be left out."""
    rows = list(model.objects.filter(pk__in=ids))
    if len(rows) != len(set(ids)):
        raise AudienceError("A chosen group or segment was removed. Choose the people again.")
    return rows


def _in(lists, segments):
    match = Q(pk__in=[])
    if lists:
        members = ListMember.objects.filter(group__in=_found(ContactList, lists))
        match |= Q(pk__in=members.values("contact_id"))
    for segment in _found(Segment, segments):
        try:
            match |= Q(pk__in=people(segment.rules, segment.match_all).values("pk"))
        except RuleError as error:
            raise AudienceError(f"Segment {segment}: {error}") from None
    return match


def audience_of(campaign):
    """Everyone to email, without blocked addresses."""
    chosen = {name: campaign.audience.get(name, []) for name in GROUPS}
    contacts = Contact.objects.all()
    if not campaign.everyone:
        if not chosen["lists"] and not chosen["segments"]:
            raise AudienceError("Choose who gets this email.")
        contacts = contacts.filter(_in(chosen["lists"], chosen["segments"]))
    if chosen["not_lists"] or chosen["not_segments"]:
        contacts = contacts.exclude(_in(chosen["not_lists"], chosen["not_segments"]))
    return contacts.sendable()


def names(campaign):
    """What was chosen, to show: {"to": [...], "without": [...]}."""

    def of(*groups):
        return [
            row.name
            for name in groups
            for row in GROUPS[name].objects.filter(pk__in=campaign.audience.get(name, []))
        ]

    return {
        "to": ["The addresses you gave"]
        if campaign.is_direct
        else ["People in the automation, as they get to this email"]
        if campaign.is_auto
        else ["Everyone"]
        if campaign.everyone
        else of("lists", "segments"),  # fmt: skip
        "without": of("not_lists", "not_segments"),
    }
