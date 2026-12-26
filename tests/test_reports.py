import random
from collections import Counter
from datetime import date, datetime, timedelta
from io import BytesIO

from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook

from apps.accounts.models import User
from apps.billing.services import record_payment, set_end_date
from apps.campaigns.models import Campaign, Event, Recipient
from apps.contacts.models import Contact
from apps.core.tenancy import company_context
from apps.reports import charts, figures
from apps.reports.build import campaign_rows, company_report
from apps.reports.figures import DID, Period
from tests.helpers import make_company


def fill(company, number, seed, days=40):
    """Invented emails with invented reactions. Returns the plain rows for counting by hand."""
    dice = random.Random(seed)
    now = timezone.now()
    rows = []
    with company_context(company):
        campaigns = [
            Campaign.objects.create(name=f"C{n}", status="sent", started_at=now, track=True)
            for n in range(3)
        ]
        for n in range(number):
            moment = now - timedelta(minutes=dice.randrange(days * 24 * 60))
            row = Recipient(
                campaign=dice.choice(campaigns), email=f"{n}@x.test", status="sent", sent_at=moment
            )
            fate = dice.random()
            if fate < 0.05:  # refused at the door
                row.status, row.sent_at, row.bounced_at = "failed", None, moment
            elif fate < 0.1:
                row.status, row.sent_at = "skipped", None
            elif fate < 0.15:
                row.bounced_at = moment + timedelta(days=1)
            else:
                for name, chance in (("opened", 0.5), ("clicked", 0.2), ("complained", 0.02),
                                     ("unsubscribed", 0.03)):  # fmt: skip
                    if dice.random() < chance:
                        setattr(row, f"{name}_at", moment + timedelta(days=3))
            rows.append(row)
        Recipient.objects.bulk_create(rows)
    return rows


def by_hand(rows, period):
    found = Counter()
    for row in rows:
        moment = row.sent_at or row.bounced_at
        if not moment or not period.first <= timezone.localtime(moment).date() <= period.last:
            continue
        found["sent"] += row.status == "sent"
        found["arrived"] += row.status == "sent" and row.bounced_at is None
        for name in DID:
            found[name] += getattr(row, f"{name}_at") is not None
    return {key: found[key] for key in ("sent", "arrived", *DID)}


class FigureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a, cls.b = make_company("A", "a"), make_company("B", "b")
        cls.rows, cls.others = fill(cls.a, 600, 1), fill(cls.b, 200, 2)

    def periods(self):
        today = timezone.localdate()
        yield Period.of({})
        yield Period.of({"days": "7"})
        yield Period.of({"days": "365"})
        yield Period(today - timedelta(days=100), today - timedelta(days=2))
        yield Period(today, today)

    def test_everything_agrees_with_the_raw_rows(self):
        for period in self.periods():
            with self.subTest(period=period.text), company_context(self.a):
                truth = by_hand(self.rows, period)
                report = company_report(period)
                self.assertEqual(report.now, truth)
                self.assertEqual(report.before, by_hand(self.rows, period.before))
                for (_, first, found), (start, end, _) in zip(
                    report.steps, period.steps(), strict=True
                ):
                    self.assertEqual(first, start)
                    self.assertEqual(found, by_hand(self.rows, Period(start, end)))
                campaigns = campaign_rows(period)
                for campaign, found in campaigns:
                    own = [r for r in self.rows if r.campaign_id == campaign.pk]
                    self.assertEqual(found, by_hand(own, period))
                self.assertEqual(sum(t["sent"] for _, t in campaigns), truth["sent"])

    def test_root_sees_all_companies_together(self):
        root = User.objects.create_superuser("r@r.test", "pw")
        self.client.force_login(root)
        set_end_date(self.a, ends_on=timezone.localdate(), is_trial=False)
        record_payment(self.a, amount=1500, method="cash", paid_on=timezone.localdate(), months=1)
        page = self.client.get("/console/reports/?days=90")
        both = by_hand(self.rows + self.others, Period.of({"days": "90"}))
        self.assertEqual(page.context["report"].now, both)
        self.assertEqual(len(page.context["companies"]), 2)
        self.assertContains(page, "Money received")
        book = load_workbook(BytesIO(self.client.get("/console/reports/excel/?days=90").content))
        rows = list(book["Companies"].values)
        self.assertEqual([r[0] for r in rows[1:]], ["A", "B"])
        self.assertEqual(sum(r[1] for r in rows[1:]), both["sent"])
        self.assertEqual(sum(r[1] for r in list(book["Over time"].values)[1:]), both["sent"])

    def test_midnight_is_local(self):
        with company_context(self.b):
            Recipient.objects.all().delete()
            campaign = Campaign.objects.first()
            zone = timezone.get_current_timezone()
            for n, moment in enumerate((datetime(2026, 3, 1, 0, 0), datetime(2026, 3, 1, 23, 59),
                                        datetime(2026, 3, 2, 0, 0))):  # fmt: skip
                Recipient.objects.create(campaign=campaign, email=f"m{n}@x.test", status="sent",
                                         sent_at=moment.replace(tzinfo=zone))  # fmt: skip
            steps = figures.by_day(
                Recipient.objects.all(), Period(date(2026, 3, 1), date(2026, 3, 2))
            )
            self.assertEqual([t["sent"] for _, _, t in steps], [2, 1])


class PeriodTests(TestCase):
    def test_steps_cover_every_day_once(self):
        for days in (1, 31, 32, 120, 121, 366, 731):
            last = date(2026, 3, 1)
            period = Period(last - timedelta(days=days - 1), last)
            steps = period.steps()
            self.assertEqual((steps[0][0], steps[-1][1]), (period.first, period.last))
            for one, two in zip(steps, steps[1:], strict=False):
                self.assertEqual(one[1] + timedelta(days=1), two[0])
            self.assertLessEqual(len(steps), 31)

    def test_bad_addresses_fall_back(self):
        today = timezone.localdate()
        for params in (
            {"days": "9999999999999"},
            {"days": "x"},
            {"from": "no", "to": "2026-01-01"},
        ):
            self.assertEqual(Period.of(params).days, 30, params)
        self.assertEqual(Period.of({"from": "1900-01-01", "to": "2900-01-01"}).last, today)
        self.assertEqual(Period.of({"from": "1900-01-01", "to": "2900-01-01"}).days, 731)
        self.assertEqual(Period.of({"from": "2026-05-05", "to": "2026-01-01"}).days, 1)

    def test_chart_scale(self):
        self.assertEqual([charts.round_up(n) for n in (0, 0.3, 1, 1.1, 7, 11, 2001)],
                         [1, 0.5, 1, 2, 10, 20, 5000])  # fmt: skip
        chart = charts.columns("Share", [("a", 100), ("b", 0)], percent=True)
        self.assertEqual((chart.ticks[-1], chart.bars[0].height), ((100, "100%"), 100))
        self.assertTrue(charts.columns("x", [("a", 0)]).is_empty)


class PageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = make_company("আড়ং Craft", "a")
        cls.rows = fill(cls.a, 120, 3)
        cls.viewer = User.objects.create_user("v@a.test", "pw", company=cls.a, role="viewer")
        cls.manager = User.objects.create_user("m@a.test", "pw", company=cls.a, role="manager")
        with company_context(cls.a):
            cls.campaign = Campaign.objects.first()
            Campaign.objects.filter(pk=cls.campaign.pk).update(
                name="=1+1 ঈদ মোবারক", links=["https://shop.test/x"]
            )
            person = cls.campaign.recipients.filter(status="sent").first()
            Event.objects.create(campaign=cls.campaign, recipient=person, kind="click", link=1)
            Event.objects.create(campaign=cls.campaign, recipient=person, kind="click", link=2,
                                 is_machine=True)  # fmt: skip
            Contact.objects.create(email="c@x.test")

    def setUp(self):
        self.client.force_login(self.viewer)

    def test_report_and_dashboard(self):
        page = self.client.get("/app/reports/")
        truth = by_hand(self.rows, Period.of({}))
        self.assertContains(page, f"<strong>{truth['sent']}</strong>")
        self.assertContains(page, "When people click")
        hours = [n for _, day in page.context["report"].hours for _, n, _ in day]
        self.assertEqual((sum(hours), len(hours)), (1, 168))
        self.assertContains(self.client.get("/app/"), f"<strong>{truth['sent']}</strong>")
        self.assertContains(
            self.client.get("/app/reports/?from=2020-01-01&to=2020-01-31"), "No emails went out"
        )

    def test_excel(self):
        answer = self.client.get("/app/reports/excel/?days=90")
        self.assertIn("attachment", answer["Content-Disposition"])
        book = load_workbook(BytesIO(answer.content))
        truth = by_hand(self.rows, Period.of({"days": "90"}))
        for name, column in (("Over time", 1), ("Campaigns", 2)):
            rows = list(book[name].values)[1:]
            self.assertEqual(sum(r[column] for r in rows), truth["sent"])
            self.assertEqual(sum(r[column + 1] for r in rows), truth["clicked"])
        cell = next(row[0] for row in book["Campaigns"].iter_rows(min_row=2)
                    if "ঈদ" in row[0].value)  # fmt: skip
        self.assertEqual(cell.data_type, "s", "a name is never run as a formula")

    def test_pdf(self):
        for url in ("/app/reports/pdf/", "/app/reports/pdf/?from=2020-01-01&to=2020-01-31",
                    f"/app/campaigns/{self.campaign.pk}/pdf/"):  # fmt: skip
            answer = self.client.get(url)
            self.assertEqual(answer["Content-Type"], "application/pdf")
            self.assertTrue(answer.content.startswith(b"%PDF-"))
            self.assertGreater(len(answer.content), 1500)

    def test_pdf_without_any_font(self):
        from unittest import mock

        with mock.patch("apps.reports.pdf.FONTS", ()):
            self.assertEqual(self.client.get("/app/reports/pdf/").status_code, 200)

    def test_people_need_permission(self):
        url = f"/app/campaigns/{self.campaign.pk}/people/excel/"
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.manager)
        rows = list(load_workbook(BytesIO(self.client.get(url).content)).active.values)
        self.assertEqual(len(rows) - 1, sum(r.campaign_id == self.campaign.pk for r in self.rows))
