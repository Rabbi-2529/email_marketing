from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.billing import services
from apps.billing.access import LimitReached, State, access_for, forget_access, state_of
from apps.billing.models import LimitOverride, Package, Payment, Subscription, SubscriptionEvent
from apps.billing.usage import require_room
from apps.companies.models import Company
from apps.console.queries import companies_with_state, ending_soon
from apps.core.tenancy import company_context
from tests.helpers import make_company, make_package

User = get_user_model()


def days(number):
    return timezone.localdate() + timedelta(days=number)


class MonthTests(SimpleTestCase):
    def test_add_months(self):
        for start, months, expected in (
            (date(2026, 1, 31), 1, date(2026, 2, 28)),
            (date(2028, 1, 31), 1, date(2028, 2, 29)),
            (date(2026, 12, 26), 1, date(2027, 1, 26)),
            (date(2026, 11, 30), 14, date(2028, 1, 30)),
        ):
            self.assertEqual(services.add_months(start, months), expected)


class StateTests(TestCase):
    def test_python_and_database_agree(self):
        """The list filter and the lock on a company must never disagree."""
        package = make_package()
        cases = [
            (True, False, None, State.ACTIVE),
            (True, False, 0, State.ACTIVE),
            (True, False, -1, State.GRACE),
            (True, False, -7, State.GRACE),
            (True, False, -8, State.EXPIRED),
            (True, True, None, State.TRIAL),
            (True, True, 0, State.TRIAL),
            (True, True, -1, State.EXPIRED),
            (False, False, 5, State.SUSPENDED),
            (False, True, -20, State.SUSPENDED),
        ]
        expected = {}
        for number, (active, trial, end, state) in enumerate(cases):
            company = Company.objects.create(name=f"{number}", slug=f"c{number}")
            services.give_package(
                company, package, is_trial=trial, ends_on=None if end is None else days(end)
            )
            Company.objects.filter(pk=company.pk).update(is_active=active)
            expected[company.pk] = state
        nobody = Company.objects.create(name="none", slug="none")
        expected[nobody.pk] = State.NONE

        self.assertEqual(dict(companies_with_state().values_list("pk", "state")), expected)
        for company in Company.objects.all():
            with company_context(company):
                subscription = Subscription.objects.first()
            self.assertEqual(
                state_of(company.is_active, subscription, timezone.localdate()),
                expected[company.pk],
            )

    def test_ending_soon(self):
        package = make_package()
        for name, end in (("soon", 3), ("late", 40), ("due", -2), ("over", -30)):
            company = Company.objects.create(name=name, slug=name)
            services.give_package(company, package, is_trial=False, ends_on=days(end))
        self.assertEqual([c.name for c in ending_soon()], ["due", "soon"])


class ServiceTests(TestCase):
    def setUp(self):
        self.package = make_package("Basic", contacts=10, users=2, price=500)
        self.company = Company.objects.create(name="A", slug="a")

    def give(self, end, trial=False):
        services.give_package(self.company, self.package, is_trial=trial, ends_on=end)

    def pay(self, **values):
        values = {"amount": 500, "method": "cash", "paid_on": days(0), "months": 1, **values}
        return services.record_payment(self.company, **values)

    def test_payment_periods(self):
        for name, end, trial, start in (
            ("early", 5, False, 6),
            ("last day", 0, False, 1),
            ("in grace", -3, False, -2),
            ("after expiry", -30, False, 0),
            ("during trial", 5, True, 0),
        ):
            with self.subTest(name):
                self.give(days(end), trial)
                payment = self.pay()
                self.assertEqual(payment.covers_from, days(start))
                end_date = services.add_months(days(start), 1) - timedelta(days=1)
                access = access_for(self.company)
                self.assertEqual(access.subscription.ends_on, end_date)
                self.assertEqual(access.state, State.ACTIVE)

    def test_editing_a_package_waits_for_renewal(self):
        self.give(days(5))
        Package.objects.filter(pk=self.package.pk).update(contacts=99)
        forget_access(self.company)
        self.assertEqual(access_for(self.company).limit("contacts"), 10)
        self.pay()
        self.assertEqual(access_for(self.company).limit("contacts"), 99)

    def test_change_package_keeps_the_date(self):
        self.give(days(5))
        services.change_package(self.company, make_package("Big", contacts=500))
        access = access_for(self.company)
        self.assertEqual(access.limit("contacts"), 500)
        self.assertEqual(access.subscription.ends_on, days(5))

    def test_retired_package_cannot_be_given(self):
        self.package.status = "retired"
        self.package.save()
        with self.assertRaises(services.BillingError):
            self.give(None)

    def test_overrides_win_and_survive_renewal(self):
        self.give(days(5))
        services.set_overrides(self.company, {"contacts": None, "users": 7, "api": 1})
        self.pay()
        access = access_for(self.company)
        self.assertEqual((access.limit("contacts"), access.limit("users")), (None, 7))
        self.assertTrue(access.has("api"))
        services.set_overrides(self.company, {})
        self.assertEqual(access_for(self.company).limit("users"), 2)

    def test_same_transaction_cannot_be_used_twice(self):
        self.give(days(5))
        first = self.pay(method="bkash", reference="TX1")
        end = access_for(self.company).subscription.ends_on
        other = make_company("B", "b")
        services.set_end_date(other, ends_on=days(1), is_trial=False)
        for company in (self.company, other):
            with self.assertRaisesMessage(services.BillingError, "already recorded"):
                services.record_payment(
                    company, amount=1, method="bkash", reference=" TX1 ", paid_on=days(0), months=1
                )
        self.assertEqual(access_for(self.company).subscription.ends_on, end)
        services.void_payment(self.company, first, reason="typo")
        self.pay(method="bkash", reference="TX1")
        with self.assertRaises(services.BillingError):
            services.void_payment(self.company, first, reason="again")

    def test_errors_leave_no_company_behind(self):
        from apps.core.tenancy import get_current_company

        with self.assertRaises(services.BillingError):
            self.pay()
        self.assertIsNone(get_current_company())

    def test_every_change_is_written_down(self):
        self.give(days(5))
        self.pay()
        services.set_suspended(self.company, True, reason="spam")
        with company_context(self.company):
            texts = [e.text for e in SubscriptionEvent.objects.all()]
        self.assertEqual(len(texts), 3)
        self.assertEqual(texts[0], "Suspended: spam")

    def test_require_room(self):
        self.give(None)
        User.objects.create_user("1@a.test", "x", company=self.company, role="owner")
        require_room(self.company, "users")
        User.objects.create_user("2@a.test", "x", company=self.company, role="viewer")
        with self.assertRaises(LimitReached):
            require_room(self.company, "users")
        services.set_overrides(self.company, {"users": None})
        require_room(self.company, "users", 1000)


class ConsoleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser("root@x.test", "pw")
        cls.package = make_package("Basic", contacts=10, users=2, price=500)

    def setUp(self):
        self.client.force_login(self.root)

    def test_root_creates_package_and_company_and_owner_signs_in(self):
        """The Phase 3 goal, from start to finish."""
        form = {"name": "Gold", "price": "900", "months": 1, "status": "public", "position": 1,
                "emails": "20000", "users": "3", "api": "on"}  # fmt: skip
        self.assertRedirects(self.client.post("/console/packages/add/", form), "/console/packages/")
        gold = Package.objects.get(name="Gold")
        self.assertEqual((gold.emails, gold.contacts, gold.api), (20000, None, True))

        form = {"name": "আড়ং", "owner_name": "Nadia", "owner_email": "N@shop.test",
                "package": gold.pk, "is_trial": "on", "ends_on": days(13)}  # fmt: skip
        response = self.client.post("/console/companies/add/", form)
        company = Company.objects.get(name="আড়ং")
        self.assertRedirects(response, f"/console/companies/{company.pk}/")
        self.assertEqual(access_for(company).state, State.TRIAL)

        link = mail.outbox[0].body.split("http://testserver")[1].split()[0]
        self.client.logout()
        page = self.client.get(link, follow=True)
        password = {"new_password1": "a-long-test-pass", "new_password2": "a-long-test-pass"}
        self.client.post(page.request["PATH_INFO"], password)
        self.client.post("/login/", {"username": "n@shop.test", "password": "a-long-test-pass"})
        page = self.client.get("/app/")
        self.assertContains(page, "আড়ং")
        self.assertContains(page, "14 days left")
        self.assertContains(self.client.get("/app/package/"), "Gold")

    def test_root_sets_the_owners_password(self):
        form = {"name": "Shop", "owner_name": "Nadia", "owner_email": "n@shop.test",
                "package": self.package.pk, "ends_on": days(13)}  # fmt: skip
        page = self.client.post("/console/companies/add/", {**form, "password": "12345678"})
        self.assertContains(page, "too common")
        self.assertNotContains(page, "12345678")
        self.assertFalse(Company.objects.exists())
        form["password"] = "Sundar-bon-77"
        page = self.client.post("/console/companies/add/", form, follow=True)
        self.assertContains(page, "n@shop.test can sign in with the password you set")
        self.assertNotContains(page, "Sundar-bon-77")
        self.assertEqual(mail.outbox, [])
        self.client.logout()
        self.assertTrue(self.client.login(username="n@shop.test", password="Sundar-bon-77"))

    def test_root_changes_a_password_when_editing(self):
        company, other = make_company("A", "a"), make_company("B", "b")
        owner = User.objects.create_user("o@a.test", "old-Pass-123", company=company, role="owner")
        staff = User.objects.create_user("s@a.test", company=company, role="viewer")
        stranger = User.objects.create_user("o@b.test", "old-Pass-123", company=other, role="owner")
        url = f"/console/companies/{company.pk}/edit/"
        page = self.client.get(url)
        self.assertContains(page, f'<option value="{owner.pk}" selected>')
        self.assertNotContains(page, "o@b.test")
        theirs = self.client_class()
        theirs.force_login(owner)

        self.client.post(url, {"name": "New name", "person": owner.pk, "password": ""})
        company.refresh_from_db()
        self.assertEqual(company.name, "New name")
        self.assertEqual(theirs.get("/app/").status_code, 200)

        form = {"name": "New name", "password": "Sundar-bon-77"}
        page = self.client.post(url, {**form, "person": owner.pk}, follow=True)
        self.assertContains(page, "o@a.test can sign in with the password you set")
        self.assertContains(page, "Password set for o@a.test")
        self.assertNotContains(page, "Sundar-bon-77")
        self.assertEqual(theirs.get("/app/").status_code, 302)  # signed out
        self.client.post(url, {**form, "person": staff.pk})
        for person in (owner, staff):
            person.refresh_from_db()
            self.assertTrue(person.check_password("Sundar-bon-77"))

        for wrong in (stranger.pk, self.root.pk, ""):
            page = self.client.post(url, {**form, "person": wrong})
            self.assertEqual(page.status_code, 200)
        page = self.client.post(url, {**form, "person": owner.pk, "password": "short"})
        self.assertContains(page, "too short")
        for person in (stranger, self.root):
            before = person.password
            person.refresh_from_db()
            self.assertEqual(person.password, before)
        theirs.force_login(owner)
        self.assertNotEqual(theirs.get(url).status_code, 200)

    def test_failed_company_form_creates_nothing(self):
        form = {"name": "X", "owner_name": "N", "owner_email": "root@x.test",
                "package": self.package.pk, "ends_on": days(-1)}  # fmt: skip
        page = self.client.post("/console/companies/add/", form)
        self.assertContains(page, "already has an account")
        self.assertContains(page, "today or a later date")
        self.assertFalse(Company.objects.exists())

    def test_payment_and_limit_forms(self):
        company = make_company("A", "a", contacts=10)
        base = f"/console/companies/{company.pk}"
        services.set_end_date(company, ends_on=days(2), is_trial=False)
        form = {"amount": "500", "months": "1", "method": "bkash", "reference": "T1",
                "paid_on": days(0)}  # fmt: skip
        self.assertRedirects(self.client.post(f"{base}/payment/", form), f"{base}/")
        self.assertContains(self.client.post(f"{base}/payment/", form), "already recorded")
        self.assertContains(
            self.client.post(f"{base}/payment/", {**form, "reference": "T2", "paid_on": days(1)}),
            "in the future",
        )
        self.assertContains(self.client.post(f"{base}/limits/", {"contacts": "many"}), "Enter a")
        self.client.post(f"{base}/limits/", {"contacts": "1,500", "users": "Unlimited", "api": "1"})
        with company_context(company):
            stored = dict(LimitOverride.objects.values_list("key", "value"))
        self.assertEqual(stored, {"contacts": 1500, "users": None, "api": 1})
        payment = Payment.all_objects.get()
        self.client.post(f"/console/payments/{payment.pk}/void/", {"reason": "wrong"})
        payment.refresh_from_db()
        self.assertEqual(payment.void_reason, "wrong")

    def test_lists_filter(self):
        company = make_company("Alpha", "a")
        make_company("Beta", "b")
        services.set_suspended(company, True)
        url = "/console/companies/"
        data = self.client.get(url, {"draw": 1, "state": "suspended"}).json()["data"]
        self.assertEqual(len(data), 1)
        self.assertIn("Alpha", data[0][0])
        for order in range(5):
            query = {"draw": 1, "order[0][column]": order, "order[0][dir]": "desc"}
            self.assertEqual(self.client.get(url, query).json()["recordsTotal"], 2)
        query = {"draw": 1, "from": "junk", "to": "2026-01-01", "search[value]": "x"}
        self.assertEqual(self.client.get("/console/payments/", query).json()["data"], [])

    def test_company_without_package_is_guided_to_one(self):
        company = Company.objects.create(name="A", slug="a")
        base = f"/console/companies/{company.pk}"
        self.assertContains(self.client.get(f"{base}/"), "Give a package")
        for page in ("change", "dates", "payment", "limits"):
            self.assertRedirects(self.client.get(f"{base}/{page}/"), f"{base}/package/")

    def test_calendar_feed(self):
        company = make_company("Alpha", "a")
        services.set_end_date(company, ends_on=days(3), is_trial=False)
        query = {"start": f"{days(0)}T00:00:00+06:00", "end": f"{days(30)}T00:00:00+06:00"}
        event = self.client.get("/console/calendar/", query).json()[0]
        self.assertEqual((event["title"], event["start"]), ("Alpha", days(3).isoformat()))
        for bad in ({"start": "x", "end": "y"}, {"start": "2026-01-01", "end": "2027-01-01"}):
            self.assertEqual(self.client.get("/console/calendar/", bad).status_code, 400)


class EnforcementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("A", "a", users=2)
        cls.owner = User.objects.create_user("o@a.test", "pw", company=cls.company, role="owner")

    def setUp(self):
        self.client.force_login(self.owner)

    def invite(self, email):
        form = {"full_name": "X", "email": email, "role": "viewer"}
        return self.client.post("/app/team/add/", form)

    def test_team_limit(self):
        self.assertEqual(self.invite("1@a.test").status_code, 302)
        self.assertContains(self.invite("2@a.test"), "Your package allows 2 team members")
        self.assertFalse(User.objects.filter(email="2@a.test").exists())
        # Switching someone off makes room, and switching back on is checked too.
        one = User.objects.get(email="1@a.test")
        url = f"/app/team/{one.pk}/"
        self.client.post(url, {"full_name": "X", "role": "viewer"})
        self.assertEqual(self.invite("2@a.test").status_code, 302)
        again = {"full_name": "X", "role": "viewer", "is_active": "on"}
        self.assertContains(self.client.post(url, again), "Your package allows")
        one.refresh_from_db()
        self.assertFalse(one.is_active)

    def test_expired_company_is_read_only(self):
        services.set_end_date(self.company, ends_on=days(-30), is_trial=False)
        self.assertContains(self.client.get("/app/team/"), "Your package has ended")
        self.assertContains(self.invite("1@a.test"), "Nothing was changed", status_code=403)
        self.assertFalse(User.objects.filter(email="1@a.test").exists())
        # Their own profile and signing out still work.
        profile = {"full_name": "New", "theme": "dark"}
        self.assertEqual(self.client.post("/profile/", profile).status_code, 302)

    @override_settings(GRACE_DAYS=7)
    def test_grace_period_still_works(self):
        services.set_end_date(self.company, ends_on=days(-2), is_trial=False)
        self.assertContains(self.client.get("/app/"), "read-only in 6 days")
        self.assertEqual(self.invite("1@a.test").status_code, 302)
