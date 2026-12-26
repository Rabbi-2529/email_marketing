from django.shortcuts import render
from django.views.decorators.http import require_GET

from apps.branding.services import get_branding
from apps.core.sheets import download, workbook

from .build import HEADS, campaign_rows, cells, company_report, excel_cells
from .figures import PRESETS, Period
from .pdf import Paper

SHOWN = 25


@require_GET
def report(request):
    period = Period.of(request.GET)
    rows = campaign_rows(period, SHOWN + 1)
    context = {
        "report": company_report(period),
        "period": period,
        "presets": PRESETS,
        "heads": HEADS,
        "campaigns": [(campaign, cells(tally)) for campaign, tally in rows[:SHOWN]],
        "more": len(rows) > SHOWN,
    }
    context["numbers"] = [(label, cells(tally)) for label, _, tally in context["report"].steps]
    return render(request, "reports/report.html", context)


@require_GET
def excel(request):
    period = Period.of(request.GET)
    found = company_report(period)
    days = (
        [first, *excel_cells(tally), new]
        for (_, first, tally), new in zip(found.steps, found.new_contacts, strict=True)
    )
    campaigns = (
        [campaign.name, campaign.started_at, *excel_cells(tally)]
        for campaign, tally in campaign_rows(period)
    )
    return workbook(
        f"report-{period.first}-{period.last}.xlsx",
        [
            ("Over time", ["From", *HEADS, "New contacts"], days),
            ("Campaigns", ["Campaign", "Started", *HEADS], campaigns),
        ],
    )


@require_GET
def pdf(request):
    period = Period.of(request.GET)
    found = company_report(period)
    look = get_branding(request.company)
    paper = Paper(look, look.display_name or request.company.name, "Email report", period.text)
    paper.tiles(found.tiles)
    for chart in found.charts:
        paper.chart(chart)
    rows = [[c.name, *cells(tally)] for c, tally in campaign_rows(period, 200)]
    if rows:
        paper.section("Campaigns", 40)
        paper.table(["Campaign", *HEADS], rows, [54, 18, 18, 18, 18, 25, 29])
    return download(paper.done(), "application/pdf", f"report-{period.first}-{period.last}.pdf")
