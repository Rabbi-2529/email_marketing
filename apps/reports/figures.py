"""The numbers behind every report.

Everything is about the emails *sent in the period*: if 100 went out on Monday and 9 of those
people clicked on Friday, Monday shows 9%. So a share never compares one week's clicks with
another week's emails, and the tiles, charts, tables and exports always agree.

The functions take the rows to count, so root's report can hand in every company's.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db.models import Count, Q
from django.db.models.functions import Coalesce, ExtractHour, ExtractIsoWeekDay, TruncDate
from django.utils import timezone

from apps.campaigns.models import Recipient
from apps.core.dates import parse_day

PRESETS = {7: "7 days", 30: "30 days", 90: "90 days", 365: "12 months"}
LONGEST = 731
DID = ("opened", "clicked", "bounced", "complained", "unsubscribed")
LABELS = {
    "sent": "Sent",
    "opened": "Opened",
    "clicked": "Clicked",
    "bounced": "Bounced",
    "unsubscribed": "Unsubscribed",
    "complained": "Marked as spam",
}


@dataclass(frozen=True)
class Period:
    first: date
    last: date

    @classmethod
    def of(cls, params, default=30):
        """From the address: ?days=30, or ?from=2026-01-01&to=2026-01-31."""
        today = timezone.localdate()
        first, last = parse_day(params.get("from")), parse_day(params.get("to"))
        if first and last:
            last = min(last, today)
            first = min(first, last)
            return cls(max(first, last - timedelta(days=LONGEST - 1)), last)
        days = params.get("days", "")
        days = int(days) if days.isdecimal() and int(days[:4]) in PRESETS else default
        return cls(today - timedelta(days=days - 1), today)

    @property
    def days(self):
        return (self.last - self.first).days + 1

    @property
    def preset(self):
        return self.days if self.last == timezone.localdate() and self.days in PRESETS else None

    @property
    def before(self):
        return Period(self.first - timedelta(days=self.days), self.first - timedelta(days=1))

    @property
    def query(self):
        return f"from={self.first}&to={self.last}"

    @property
    def text(self):
        return f"{self.first:%d %b %Y} to {self.last:%d %b %Y}"

    def during(self, field):
        """A filter for moments inside the period, in local time."""
        start, end = (
            timezone.make_aware(datetime.combine(day, time.min))
            for day in (self.first, self.last + timedelta(days=1))
        )
        return Q(**{f"{field}__gte": start, f"{field}__lt": end})

    def steps(self):
        """[(first day, last day, label)]: days, weeks or months, whichever stays readable."""
        found, day = [], self.first
        while day <= self.last:
            if self.days <= 31:
                end, label = day, f"{day.day} {day:%b}"
            elif self.days <= 120:
                end, label = day + timedelta(days=6 - day.weekday()), f"{day.day} {day:%b}"
            else:
                end = (day.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
                label = f"{day:%b %Y}"
            end = min(end, self.last)
            found.append((day, end, label))
            day = end + timedelta(days=1)
        return found


def share(number, base):
    return 100 * number / base if base else 0


class Tally(dict):
    """Counts of one group of emails."""

    def __init__(self, values=()):
        super().__init__(dict.fromkeys(("sent", "arrived", *DID), 0))
        self.update(values)

    def add(self, other):
        for key in self:
            self[key] += other.get(key, 0)

    def share(self, name):
        # Refused at the door never counted as sent, but it did bounce.
        base = self["arrived"] + self["bounced"] if name == "bounced" else self["arrived"]
        return share(self[name], base)

    @property
    def shares(self):
        return {name: f"{self.share(name):.1f}%" for name in DID}


def _counts():
    sent = Q(status=Recipient.Status.SENT)
    return {
        "sent": Count("pk", filter=sent),
        "arrived": Count("pk", filter=sent & Q(bounced_at=None)),
        **{name: Count("pk", filter=Q(**{f"{name}_at__isnull": False})) for name in DID},
    }


def emails_in(rows, period):
    """The emails of a period. One refused at the door has no time of sending, only of refusal."""
    refused = Q(sent_at=None) & period.during("bounced_at")
    return rows.filter(period.during("sent_at") | refused)


def tally(rows, period):
    return Tally(emails_in(rows, period).aggregate(**_counts()))


def by_day(rows, period):
    """[(label, first day, Tally)] for each step of the period."""
    zone = timezone.get_current_timezone()
    rows = emails_in(rows, period).annotate(
        day=TruncDate(Coalesce("sent_at", "bounced_at"), tzinfo=zone)
    )
    days = {row.pop("day"): row for row in rows.order_by().values("day").annotate(**_counts())}
    found = []
    for first, last, label in period.steps():
        total = Tally()
        for day, counts in days.items():
            if first <= day <= last:
                total.add(counts)
        found.append((label, first, total))
    return found


def new_per_day(rows, period):
    """[(label, first day, number)] of things made."""
    zone = timezone.get_current_timezone()
    days = dict(
        rows.filter(period.during("created_at"))
        .annotate(day=TruncDate("created_at", tzinfo=zone))
        .order_by()
        .values_list("day")
        .annotate(n=Count("pk"))
    )
    found = []
    for first, last, label in period.steps():
        found.append((label, first, sum(n for day, n in days.items() if first <= day <= last)))
    return found


def by_group(rows, period, field):
    """[(id, Tally)] per campaign or company, most emails first."""
    found = emails_in(rows, period).order_by().values(field).annotate(**_counts())
    return [(row.pop(field), Tally(row)) for row in found.order_by("-sent", field)]


WEEK = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def click_hours(events, period):
    """[(day, [(hour, clicks, strength 0-100)])]: when people clicked, for picking a good hour."""
    zone = timezone.get_current_timezone()
    rows = (
        events.filter(period.during("created_at"), kind="click", is_machine=False)
        .annotate(
            day=ExtractIsoWeekDay("created_at", tzinfo=zone),
            hour=ExtractHour("created_at", tzinfo=zone),
        )
        .order_by()
        .values_list("day", "hour")
        .annotate(n=Count("pk"))
    )
    found = {(day, hour): n for day, hour, n in rows}
    most = max(found.values(), default=0)
    if not most:
        return []
    return [
        (
            name,
            [(h, n := found.get((d, h), 0), round(100 * n / most)) for h in range(24)],
        )
        for d, name in enumerate(WEEK, 1)
    ]
