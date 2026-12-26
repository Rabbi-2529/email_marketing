"""Segment rules: checking what the browser sent, and turning it into a query.

A rule is {"field": ..., "op": ..., "value": ...}. Custom fields are named "data.<key>".
Rules are checked when saved and again when used, since a list or field may have been
removed in between.
"""

from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from .models import Contact, ContactList, CustomField, ListMember, Tag, TagMember
from .services import active_fields
from .values import parse_value

MAX_RULES = 20

OPS = {
    "text": {
        "is": "is",
        "is_not": "is not",
        "contains": "contains",
        "not_contains": "does not contain",
        "starts": "starts with",
        "empty": "is empty",
        "filled": "is filled in",
    },
    "number": {
        "is": "is",
        "above": "is more than",
        "below": "is less than",
        "empty": "is empty",
        "filled": "is filled in",
    },
    "date": {
        "is": "is",
        "before": "is before",
        "after": "is after",
        "last_days": "is in the last (days)",
        "empty": "is empty",
        "filled": "is filled in",
    },
    "added": {
        "before": "is before",
        "after": "is after",
        "last_days": "is in the last (days)",
    },
    "group": {"in": "includes", "not_in": "does not include"},
}
NO_VALUE = {"empty", "filled"}
NEGATIVE = {"is_not": "is", "not_contains": "contains", "not_in": "in", "empty": "filled"}

BUILT_IN = {
    "email": ("Email", "text"),
    "first_name": ("First name", "text"),
    "last_name": ("Last name", "text"),
    "phone": ("Phone", "text"),
    "created_at": ("Added on", "added"),
    "list": ("Group", "group"),
    "tag": ("Tag", "group"),
}


class RuleError(ValueError):
    """The message is written for the person building the segment."""


def fields():
    """Every field a rule may use: {name: (label, kind)}."""
    custom = {f"data.{f.key}": (f.label, str(f.kind)) for f in active_fields()}
    return {**BUILT_IN, **custom}


def clean_rules(rules):
    if not isinstance(rules, list) or not rules:
        raise RuleError("Add at least one rule.")
    if len(rules) > MAX_RULES:
        raise RuleError(f"Use {MAX_RULES} rules or fewer.")
    known = fields()
    return [_clean(rule, known) for rule in rules]


def _clean(rule, known):
    if not isinstance(rule, dict) or rule.get("field") not in known:
        raise RuleError("A rule uses a field that no longer exists. Choose another.")
    name, op = rule["field"], rule.get("op")
    label, kind = known[name]
    if op not in OPS[kind]:
        raise RuleError(f"{label}: choose how to compare.")
    if op in NO_VALUE:
        return {"field": name, "op": op, "value": ""}
    value = rule.get("value")
    if value is None or isinstance(value, dict | list) or str(value).strip() == "":
        raise RuleError(f"{label}: fill in a value.")
    value = str(value).strip()
    if kind == "group":
        model = ContactList if name == "list" else Tag
        if not value.isdecimal() or not model.objects.filter(pk=value[:18]).exists():
            raise RuleError(f"{label}: this one no longer exists. Choose another.")
        value = int(value)
    elif op == "last_days":
        if not value.isdecimal() or not 1 <= int(value[:6]) <= 3650:
            raise RuleError(f"{label}: enter a number of days from 1 to 3650.")
        value = int(value)
    elif kind != "text":
        try:
            value = parse_value(CustomField.Kind.DATE if kind == "added" else kind, value)
        except ValueError as error:
            raise RuleError(f"{label}: {value[:40]} {error}.") from None
    else:
        value = value[:200]
    return {"field": name, "op": op, "value": value}


def people(rules, match_all=True):
    """The contacts matching the rules. Raises RuleError if a rule no longer works."""
    combined = Q()
    for rule in clean_rules(rules):
        op = rule["op"]
        if op in NEGATIVE:
            # Asked as "not one of those who do", so people with no value count too.
            positive = _condition({**rule, "op": NEGATIVE[op]})
            part = ~Q(pk__in=Contact.objects.filter(positive).values("pk"))
        else:
            part = _condition(rule)
        combined = combined & part if match_all else combined | part
    return Contact.objects.filter(combined)


def _condition(rule):
    name, op, value = rule["field"], rule["op"], rule["value"]
    if name in ("list", "tag"):
        model = ListMember if name == "list" else TagMember
        return Q(pk__in=model.objects.filter(group_id=value).values("contact_id"))
    if name == "created_at":
        return _added(op, value)
    path = name.replace("data.", "data__", 1)
    if op == "filled":
        # Empty custom values are never stored, so having the key means having a value.
        return Q(data__has_key=name[5:]) if name.startswith("data.") else ~Q(**{path: ""})
    if op == "last_days":
        today = timezone.localdate()
        first = today - timedelta(days=value - 1)
        return Q(**{f"{path}__gte": first.isoformat(), f"{path}__lte": today.isoformat()})
    lookup = {
        "is": "" if not isinstance(value, str) else "__iexact",
        "contains": "__icontains",
        "starts": "__istartswith",
        "above": "__gt",
        "after": "__gt",
        "below": "__lt",
        "before": "__lt",
    }[op]
    return Q(**{f"{path}{lookup}": value})


def _added(op, value):
    """Days are counted in local time, not UTC."""

    def midnight(day):
        return timezone.make_aware(datetime.combine(day, time.min))

    if op == "last_days":
        return Q(created_at__gte=midnight(timezone.localdate() - timedelta(days=value - 1)))
    day = date.fromisoformat(value)
    if op == "before":
        return Q(created_at__lt=midnight(day))
    return Q(created_at__gte=midnight(day + timedelta(days=1)))
