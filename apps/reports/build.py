"""Puts one report together. The page, the Excel file and the PDF all start from this."""

from dataclasses import dataclass

from apps.campaigns.models import Campaign, Event, Recipient
from apps.contacts.models import Contact

from . import charts, figures
from .figures import LABELS

GOOD_NEWS = ("clicked", "opened")
REACTIONS = (*GOOD_NEWS, "bounced", "unsubscribed", "complained")
HEADS = ["Sent", *(LABELS[name] for name in REACTIONS)]


def people(number):
    return f"{number:,} {'person' if number == 1 else 'people'}"


@dataclass
class Report:
    period: figures.Period
    now: figures.Tally
    before: figures.Tally
    steps: list
    charts: list

    @property
    def tiles(self):
        """[(label, value, small text)]. Clicks lead, because opens are only an estimate."""
        rows = [
            ("Emails sent", f"{self.now['sent']:,}", f"{self.before['sent']:,} the period before")
        ]
        for name in REACTIONS:
            old = f", {self.before.shares[name]} before" if self.before["arrived"] else ""
            rows.append((LABELS[name], self.now.shares[name], f"{people(self.now[name])}{old}"))
        return rows


def report_on(rows, period):
    now = figures.tally(rows, period)
    steps = figures.by_day(rows, period)
    made = [
        charts.columns("Emails sent", [(label, t["sent"]) for label, _, t in steps]),
        *(
            charts.columns(
                f"{LABELS[name]}, share of the emails sent",
                [(label, t.share(name)) for label, _, t in steps],
                percent=True,
            )
            for name in GOOD_NEWS
        ),
    ]
    return Report(period, now, figures.tally(rows, period.before), steps, made)


def company_report(period):
    """Call inside the company."""
    report = report_on(Recipient.objects.all(), period)
    growth = figures.new_per_day(Contact.objects.all(), period)
    report.charts.append(charts.columns("New contacts", [(label, n) for label, _, n in growth]))
    report.new_contacts = [n for _, _, n in growth]
    report.hours = figures.click_hours(Event.objects.all(), period)
    return report


def campaign_rows(period, limit=None):
    """[(campaign, Tally)], newest first."""
    found = dict(figures.by_group(Recipient.objects.all(), period, "campaign_id"))
    campaigns = Campaign.objects.filter(pk__in=found).order_by("-started_at", "-pk")
    return [(c, found[c.pk]) for c in (campaigns[:limit] if limit else campaigns)]


def cells(tally):
    """The table columns of HEADS."""
    return [f"{tally['sent']:,}", *(tally.shares[name] for name in REACTIONS)]


def excel_cells(tally):
    """Whole numbers, so they can be added up in Excel."""
    return [tally["sent"], *(tally[name] for name in REACTIONS)]
