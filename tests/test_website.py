import io
import json
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import polib
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.billing import checkouts, tasks
from apps.billing.access import State, access_for, forget_access
from apps.billing.models import Checkout, Package, Payment, PaymentSetup, Subscription
from apps.billing.services import credit_left, give_package, quote, record_payment
from apps.branding.models import Branding
from apps.companies.models import Company
from apps.core.tenancy import company_context

ROOT = Path(settings.BASE_DIR)


def package(name="Starter", price=1000, **values):
    values = {"emails": 15000, "contacts": 5000, "status": "public"} | values
    return Package.objects.create(name=name, price=price, months=1, **values)


class SignupTests(TestCase):
    def setUp(self):
        cache.clear()
        self.starter = package()
        self.form = {
            "company": "Rongdhonu", "name": "Mita Sen", "email": "Mita@Rong.test",
            "package": self.starter.pk, "agree": "on",
        }  # fmt: skip

    def link(self):
        return re.search(r"https?://[^/]+(/signup/\S+)", mail.outbox[-1].body)[1]

    def test_a_visitor_opens_an_account(self):
        self.assertContains(self.client.get("/"), "Starter")
        self.client.post("/signup/", self.form)
        self.assertFalse(Company.objects.exists())  # nothing until the link is used
        self.assertEqual(mail.outbox[0].to, ["mita@rong.test"])
        link = self.link()
        self.assertContains(self.client.post(link, {"password": "12345678"}), "too common")
        response = self.client.post(link, {"password": "Sundar-bon-77"}, follow=True)
        self.assertContains(response, "Hello, Mita Sen")
        user = User.objects.get(email="mita@rong.test")
        self.assertEqual((user.role, user.company.name), ("owner", "Rongdhonu"))
        access = access_for(user.company)
        self.assertEqual(access.state, State.TRIAL)
        self.assertEqual(access.limit("emails"), settings.TRIAL_EMAILS)
        self.assertEqual(
            access.subscription.ends_on,
            timezone.localdate() + timedelta(days=settings.TRIAL_DAYS - 1),
        )
        again = Client().post(link, {"password": "Sundar-bon-77"})
        self.assertRedirects(again, reverse("accounts:login"))
        self.assertEqual(Company.objects.count(), 1)

    def test_a_free_package_never_ends(self):
        self.client.post("/signup/", {**self.form, "package": package("Free", 0, emails=100).pk})
        self.client.post(self.link(), {"password": "Sundar-bon-77"})
        access = access_for(Company.objects.get())
        self.assertEqual((access.state, access.limit("emails")), (State.ACTIVE, 100))
        self.assertIsNone(access.subscription.ends_on)

    def test_links_cannot_be_made_up_or_kept(self):
        self.client.post("/signup/", self.form)
        link = self.link()
        self.assertContains(self.client.get(link[:-3] + "x/"), "does not work any more")
        with mock.patch("django.core.signing.time.time", return_value=10**10):
            self.assertContains(self.client.get(link), "does not work any more")

    def test_nobody_learns_who_has_an_account(self):
        self.client.post("/signup/", self.form)
        self.client.post(self.link(), {"password": "Sundar-bon-77"})
        other = Client()
        known = other.post("/signup/", self.form)
        unknown = other.post("/signup/", {**self.form, "email": "new@rong.test"})
        shown = [
            re.sub(r'value="\w{64}"', "", page.content.decode()).replace(email, "")
            for page, email in ((known, "mita@rong.test"), (unknown, "new@rong.test"))
        ]
        self.assertEqual(*shown)
        self.assertIn("have one already", mail.outbox[-2].body)

    def test_the_email_carries_nothing_a_stranger_typed(self):
        for name in ("Win: https://evil.test", "Hello\nYour account is locked", "www.evil.test"):
            self.client.post("/signup/", {**self.form, "name": name})
            self.client.post("/signup/", {**self.form, "company": name})
        self.assertEqual(len(mail.outbox), 0)
        self.client.post("/signup/", self.form)
        self.assertNotIn("Mita Sen", mail.outbox[0].body)

    def test_an_unused_invitation_keeps_nobody_out(self):
        other = Company.objects.create(name="Other", slug="other")
        User.objects.create_user("boss@o.test", "x", company=other, role="owner")
        User.objects.create_user("mita@rong.test", company=other, role="viewer")
        self.client.post("/signup/", self.form)
        self.client.post(self.link(), {"password": "Sundar-bon-77"})
        self.assertEqual(User.objects.get(email="mita@rong.test").company.name, "Rongdhonu")

    def test_an_owner_root_made_gets_the_link_to_their_own_company(self):
        other = Company.objects.create(name="Other", slug="other")
        User.objects.create_user("mita@rong.test", company=other, role="owner")
        self.client.post("/signup/", self.form)
        link = re.search(r"https?://[^/]+(/password/set/\S+)", mail.outbox[-1].body)[1]
        self.assertContains(self.client.get(link, follow=True), "Choose a password")

    def test_floods_and_robots_are_held_back(self):
        self.client.post("/signup/", {**self.form, "website": "spam"})
        self.assertEqual(len(mail.outbox), 0)
        for _ in range(4):
            response = self.client.post("/signup/", self.form)
        self.assertContains(response, "Too many tries")
        self.assertEqual(len(mail.outbox), 2)  # the robot counted too

    def test_it_can_be_closed(self):
        Package.objects.update(status="hidden")
        self.assertContains(self.client.get("/signup/"), "opened by us")
        Package.objects.update(status="public")
        with override_settings(SIGNUP_OPEN=False):
            self.assertContains(self.client.post("/signup/", self.form), "opened by us")
            self.assertNotContains(self.client.get("/"), "Start free")
        self.assertEqual(len(mail.outbox), 0)

    def test_examples_never_show_a_real_company(self):
        company = Company.objects.create(name="A", slug="a")
        with company_context(company):
            Branding.objects.create(company=company, display_name="Private name", logo="own.png")
        self.client.force_login(
            User.objects.create_user("o@a.test", "x", company=company, role="owner")
        )
        for path in ("/examples/offer/", "/", "/rules/"):
            response = self.client.get(path)
            self.assertNotContains(response, "own.png")
            self.assertNotContains(response, "Private name")

    def test_examples_and_rules_open(self):
        from apps.website.views import EXAMPLES

        for kind in EXAMPLES:
            response = self.client.get(f"/examples/{kind}/")
            self.assertContains(response, "<table")
            self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(self.client.get("/examples/nothing/").status_code, 404)
        self.assertContains(self.client.get("/rules/"), "Sending rules")


class FakeGateway:
    """Answers like SSLCommerz, and remembers what it was asked."""

    def __init__(self):
        self.asked, self.payments, self.is_down = [], [], False

    def __call__(self, request, timeout):
        if self.is_down:
            raise OSError
        url = urlsplit(request.full_url)
        data = parse_qs(request.data.decode() if request.data else url.query)
        data = {k: v[0] for k, v in data.items()}
        self.asked.append((url.netloc, url.path, data))
        if url.path.endswith("api.php"):
            page = {"status": "SUCCESS", "GatewayPageURL": "https://pay.test/page"}
        else:
            found = [p for p in self.payments if p["tran_id"] == data["tran_id"]]
            page = {"APIConnect": "DONE", "element": found}
        return io.BytesIO(json.dumps(page).encode())

    def paid(self, number, **values):
        self.payments.append(
            {"tran_id": number, "status": "VALID", "amount": "1000.00", "currency_type": "BDT",
             "risk_level": "0", "card_type": "BKASH-BKash"} | values
        )  # fmt: skip


class PaymentTests(TestCase):
    def setUp(self):
        self.starter, self.business = package(), package("Business", 3000, emails=50000)
        self.company = Company.objects.create(name="A", slug="a")
        self.today = timezone.localdate()
        give_package(self.company, self.starter, is_trial=True, ends_on=self.today)
        self.owner = User.objects.create_user("o@a.test", "x", company=self.company, role="owner")
        self.root = User.objects.create_superuser("root@x.test", "x")
        PaymentSetup.objects.create(store_id="shop", store_password="secret", manual="bKash 017")
        self.gateway = FakeGateway()
        patch = mock.patch("apps.billing.gateway.urlopen", self.gateway)
        patch.start()
        self.addCleanup(patch.stop)
        self.client.force_login(self.owner)

    def order(self, package=None, **values):
        url = reverse("billing:pay", args=[(package or self.starter).pk])
        self.client.post(url, {"way": "online", "phone": "01712-345678", **values})
        with company_context(self.company):
            return Checkout.objects.first()

    def access(self):
        forget_access(self.company)
        return access_for(self.company)

    def payments(self):
        with company_context(self.company):
            return Payment.objects.count()

    def test_pay_online(self):
        checkout = self.order()
        host, path, data = self.gateway.asked[0]
        self.assertEqual((host, path), ("sandbox.sslcommerz.com", "/gwprocess/v4/api.php"))
        self.assertEqual((data["total_amount"], data["currency"]), ("1000.00", "BDT"))
        self.assertEqual(data["tran_id"], checkout.number)
        self.gateway.paid(checkout.number)
        # The gateway sends the browser back from its own site, so without our login.
        back = Client(enforce_csrf_checks=True).post(urlsplit(data["success_url"]).path)
        self.assertRedirects(
            back, reverse("billing:result", args=[checkout.number]), fetch_redirect_response=False
        )
        self.assertContains(self.client.get(back["Location"], follow=True), "Payment received")
        access = self.access()
        self.assertEqual(access.state, State.ACTIVE)
        self.assertGreater(access.subscription.ends_on, self.today + timedelta(days=27))
        # Its server tells us as well, more than once. That changes nothing.
        for _ in range(2):
            answer = Client(enforce_csrf_checks=True).post(urlsplit(data["ipn_url"]).path)
            self.assertEqual(answer.content, b"paid")
        self.assertEqual(self.payments(), 1)

    def test_what_the_browser_says_is_not_believed(self):
        checkout = self.order()
        lie = {"status": "VALID", "val_id": "1", "tran_id": checkout.number, "amount": "1000.00"}
        for name in ("back", "notice"):
            Client().post(reverse(f"billing:{name}", args=[checkout.number]), lie)
        self.gateway.paid("EM1-someoneelse")
        self.gateway.paid(checkout.number, status="FAILED")
        Client().post(reverse("billing:notice", args=[checkout.number]), lie)
        self.assertEqual(self.payments(), 0)
        self.assertEqual(self.access().state, State.TRIAL)
        for wrong in ("EM999-abc", "EMx-1", "hello", "EM²-1"):
            self.assertEqual(Client().post(f"/pay/{wrong}/notice/").status_code, 404)

    def test_a_wrong_amount_waits_for_root(self):
        for values in ({"amount": "10.00"}, {"currency_type": "USD"}, {"risk_level": "1"}):
            checkout = self.order()
            self.gateway.paid(checkout.number, **values)
            Client().post(reverse("billing:notice", args=[checkout.number]))
            with company_context(self.company):
                checkout.refresh_from_db()
            self.assertEqual(checkout.status, "check")
        self.assertEqual(self.payments(), 0)

    def test_a_lost_answer_is_asked_again(self):
        checkout = self.order()
        self.gateway.is_down = True
        path = reverse("billing:notice", args=[checkout.number])
        self.assertEqual(Client().post(path).status_code, 503)
        self.gateway.is_down = False
        self.gateway.paid(checkout.number)
        old = self.order()
        with company_context(self.company):
            Checkout.objects.update(created_at=timezone.now() - timedelta(days=2))
        tasks.wake_checkouts()
        with company_context(self.company):
            checkout.refresh_from_db()
            old.refresh_from_db()
        self.assertEqual((checkout.status, old.status), ("paid", "closed"))

    def test_moving_up_keeps_what_was_paid(self):
        with company_context(self.company):
            Subscription.objects.update(is_trial=False)
        checkout = self.order()
        self.gateway.paid(checkout.number)
        checkouts.ask_gateway(self.company, checkout.number)
        until = quote(self.company, self.business)[1]
        month = checkouts.ask_gateway(self.company, checkout.number).payment
        self.assertGreater(until, self.today + timedelta(days=36))  # a third of the price is left
        self.assertLess(until, self.today + timedelta(days=43))
        up = self.order(self.business)
        self.gateway.paid(up.number, amount="3000.00")
        checkouts.ask_gateway(self.company, up.number)
        access = self.access()
        self.assertEqual(access.subscription.package, self.business)
        self.assertEqual((access.limit("emails"), access.subscription.ends_on), (50000, until))
        self.assertEqual(month.amount, Decimal(1000))

    def test_credit_is_used_once(self):
        """Going back and forth between packages must not make days out of nothing."""
        year = package("Yearly", 1200)
        Package.objects.filter(pk=year.pk).update(months=12)
        year.refresh_from_db()
        paid = 0
        for number, chosen in enumerate((year, self.starter, self.business) * 3):
            record_payment(
                self.company, package=chosen, amount=chosen.price, method="cash",
                paid_on=self.today, months=chosen.months, reference=str(number),
            )  # fmt: skip
            paid += chosen.price
        with company_context(self.company):
            left = credit_left()
        self.assertLessEqual(left, paid)
        self.assertGreater(left, paid * Decimal("0.7"))  # only each first day is gone

    def test_pay_by_hand(self):
        pay = reverse("billing:pay", args=[self.starter.pk])
        self.assertContains(self.client.get(pay), "bKash 017")
        self.assertContains(self.client.post(pay, {"way": "manual"}), "Choose how you paid.")
        self.client.post(pay, {"way": "manual", "method": "bkash", "reference": "TX123"})
        self.assertEqual(self.payments(), 0)
        self.assertContains(self.client.get(reverse("billing:home")), "We are checking")
        with company_context(self.company):
            checkout = Checkout.objects.get()
        answer = reverse("console:answer_checkout", args=[checkout.pk])
        self.assertEqual(self.client.post(answer, {"answer": "yes"}).status_code, 403)
        self.client.force_login(self.root)
        self.assertContains(self.client.get(reverse("console:payments")), "TX123")
        self.assertContains(self.client.get(reverse("console:home")), "for you to confirm")
        self.client.post(answer, {"answer": "yes"})
        self.assertEqual(self.payments(), 1)
        self.assertEqual(self.client.post(answer, {"answer": "yes"}).status_code, 404)

    def test_the_same_transaction_number_does_not_count_twice(self):
        for _ in range(2):
            with company_context(self.company):
                made = checkouts.open_checkout(
                    self.company, self.starter, self.owner, "bkash", reference="TX1", status="check"
                )
            self.client.force_login(self.root)
            self.client.post(reverse("console:answer_checkout", args=[made.pk]), {"answer": "yes"})
        self.assertEqual(self.payments(), 1)

    def test_an_ended_package_can_still_be_paid(self):
        with company_context(self.company):
            Subscription.objects.update(ends_on=self.today - timedelta(days=90))
        self.assertEqual(self.access().state, State.EXPIRED)
        self.assertContains(self.client.get("/app/"), "Pay now")
        checkout = self.order()
        self.gateway.paid(checkout.number)
        Client().post(reverse("billing:notice", args=[checkout.number]))
        self.assertEqual(self.access().state, State.ACTIVE)

    def test_the_gateway_is_down(self):
        self.gateway.is_down = True
        url = reverse("billing:pay", args=[self.starter.pk])
        response = self.client.post(url, {"way": "online", "phone": "01712345678"})
        self.assertContains(response, "cannot be reached")

    def test_another_company_sees_nothing(self):
        checkout = self.order()
        other = Company.objects.create(name="B", slug="b")
        give_package(other, self.starter, is_trial=True, ends_on=None)
        self.client.force_login(
            User.objects.create_user("o@b.test", "x", company=other, role="owner")
        )
        url = reverse("billing:result", args=[checkout.number])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_root_sets_it_up(self):
        self.client.force_login(self.root)
        url = reverse("console:payment_setup")
        self.assertNotContains(self.client.get(url), "secret")
        self.client.post(url, {"store_id": "live", "manual": ""})
        setup = PaymentSetup.objects.get()
        self.assertEqual((setup.store_id, setup.store_password), ("live", "secret"))
        self.assertFalse(setup.is_test or setup.manual)


class LanguageTests(TestCase):
    def test_switch(self):
        package()
        self.assertContains(self.client.get("/"), "Start free")
        self.client.post("/language/", {"language": "bn", "next": "/"})
        response = self.client.get("/")
        self.assertContains(response, 'lang="bn"')
        self.assertContains(response, "ফ্রি শুরু করুন")
        self.assertNotContains(response, "Start free")
        self.assertContains(self.client.get("/login/"), "সাইন ইন")

    def test_the_panel_and_its_answers(self):
        company = Company.objects.create(name="A", slug="a")
        give_package(company, package(), is_trial=False, ends_on=None)
        self.client.force_login(
            User.objects.create_user("o@a.test", "x", company=company, role="owner")
        )
        self.client.post("/language/", {"language": "bn"})
        page = self.client.get(reverse("campaigns:compose"))
        self.assertContains(page, "ইমেইল পাঠান")
        self.assertContains(page, 'id="words"')
        answer = self.client.post(
            reverse("campaigns:compose"), {"way": "typed"}, headers={"X-Requested-With": "fetch"}
        ).json()
        self.assertEqual(answer["errors"]["content"], "ইমেইল লিখুন, অথবা টেমপ্লেট ব্যবহার করুন।")


class CatalogueTests(SimpleTestCase):
    folder = ROOT / "locale/bn/LC_MESSAGES"

    def test_every_marked_text_has_its_bangla(self):
        known = {entry.msgid for entry in polib.pofile(str(self.folder / "django.po"))}
        single = re.compile(r"""{% translate (?:"([^"]*)"|'([^']*)')""")
        block = re.compile(r"{% blocktranslate[^%]*%}(.*?){% endblocktranslate %}", re.S)
        missing = set()
        for path in (ROOT / "templates").rglob("*.*"):
            text = path.read_text(encoding="utf8")
            found = {a or b for a, b in single.findall(text)}
            found |= {re.sub(r"{{ (\w+) }}", r"%(\1)s", one) for one in block.findall(text)}
            missing |= found - known
        from apps.core.context_processors import SCRIPT_WORDS

        self.assertEqual(missing | (set(SCRIPT_WORDS) - known), set())

    def test_the_built_file_is_up_to_date(self):
        built = polib.mofile(str(self.folder / "django.mo"))
        texts = polib.pofile(str(self.folder / "django.po"))
        self.assertEqual({e.msgid: e.msgstr for e in built}, {e.msgid: e.msgstr for e in texts})
