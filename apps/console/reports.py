"""Root's report: every company together, and who does well or badly."""

from django.db.models import Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import render
from django.views.decorators.http import require_GET

from apps.billing.models import Payment
from apps.campaigns.models import Recipient
from apps.companies.models import Company
from apps.core.sheets import workbook
from apps.core.templatetags.ui import money
from apps.reports import charts, figures
from apps.reports.build import HEADS, cells, excel_cells, report_on
from apps.reports.figures import PRESETS, Period
from apps.sending.models import Hold


def companies(period):
    """[(company, Tally)], most emails first."""
    found = figures.by_group(Recipient.all_objects.all(), period, "company_id")
    names = Company.objects.in_bulk([pk for pk, _ in found])
    return [(names[pk], tally) for pk, tally in found]


def income(period, label="%b %Y"):
    """Payments per month, because that is how packages are paid."""
    rows = Payment.all_objects.filter(
        voided_at=None, paid_on__gte=period.first, paid_on__lte=period.last
    )
    months = dict(
        rows.annotate(month=TruncMonth("paid_on"))
        .order_by()
        .values_list("month")
        .annotate(total=Sum("amount"))
    )
    points, month = [], period.first.replace(day=1)
    while month <= period.last:
        points.append((month.strftime(label), months.get(month, 0)))
        month = month.replace(year=month.year + month.month // 12, month=month.month % 12 + 1)
    return charts.columns("Money received", [(m, float(v)) for m, v in points], show=money)


@require_GET
def reports(request):
    period = Period.of(request.GET)
    found = report_on(Recipient.all_objects.all(), period)
    context = {
        "report": found,
        "charts": [*found.charts, income(period)],
        "period": period,
        "presets": PRESETS,
        "heads": HEADS,
        "companies": [(company, cells(tally)) for company, tally in companies(period)[:100]],
        "holds": Hold.all_objects.filter(lifted_at=None).select_related("company"),
    }
    return render(request, "console/reports.html", context)


@require_GET
def reports_excel(request):
    period = Period.of(request.GET)
    steps = report_on(Recipient.all_objects.all(), period).steps
    return workbook(
        f"platform-{period.first}-{period.last}.xlsx",
        [
            ("Companies", ["Company", *HEADS],
             ([company.name, *excel_cells(tally)] for company, tally in companies(period))),
            ("Over time", ["From", *HEADS],
             ([first, *excel_cells(tally)] for _, first, tally in steps)),
        ],
    )  # fmt: skip
