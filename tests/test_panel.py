import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import get_resolver, reverse
from django.utils import timezone

from apps.accounts.models import LoginActivity
from apps.accounts.permissions import Role
from apps.api.models import ApiKey
from apps.automations.services import make as make_automation
from apps.billing.checkouts import open_checkout
from apps.billing.models import Package
from apps.billing.services import record_payment, set_end_date
from apps.branding.models import Branding
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.contacts.models import Contact, ContactList, ImportJob, Segment, Suppression, Tag
from apps.contacts.services import add_field
from apps.core.tenancy import company_context
from apps.templates_lib.blocks import new_block
from apps.templates_lib.models import EmailTemplate
from apps.webhooks.models import Webhook
from tests.helpers import make_company, make_sending

User = get_user_model()
PASSWORD = "a-long-test-pass"


def named_views(patterns=None, namespace=""):
    for pattern in patterns or get_resolver().url_patterns:
        if hasattr(pattern, "url_patterns"):
            yield from named_views(pattern.url_patterns, pattern.namespace or namespace)
        elif pattern.name:
            yield f"{namespace}:{pattern.name}", pattern


class PanelCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = make_company("Alpha Shop", "a")
        cls.b = make_company("Beta Shop", "b")
        cls.root = User.objects.create_superuser("root@x.test", PASSWORD)
        cls.users = {
            role: User.objects.create_user(f"{role}@a.test", PASSWORD, company=cls.a, role=role)
            for role in Role
        }
        cls.owner = cls.users[Role.OWNER]
        cls.other = User.objects.create_user("o@b.test", PASSWORD, company=cls.b, role="owner")

    def sign_in(self, email, password=PASSWORD, **extra):
        return self.client.post(
            reverse("accounts:login"), {"username": email, "password": password}, **extra
        )


class AccessTests(PanelCase):
    def test_every_page_declares_its_access(self):
        missing = [name for name, p in named_views() if not hasattr(p.callback, "access")]
        self.assertEqual(missing, [])

    def args_for(self, name, route):
        """Real records for pages that need one, so an allowed page truly opens."""
        if "<" not in route:
            return []
        viewer = self.users[Role.VIEWER].pk
        if name == "console:void_payment":
            return [self.payment.pk]
        if name == "console:answer_checkout":
            return [self.checkout.pk]
        if name in ("billing:pay", "billing:result"):
            return [self.payment.package_id if name == "billing:pay" else self.checkout.number]
        if name == "console:package_edit":
            return [self.payment.package_id]
        if name == "console:invite_again":
            return [self.a.pk, viewer]
        if name.startswith("contacts:"):
            kind = name.removeprefix("contacts:").split("_")[0]
            return [self.contact_things[kind].pk]
        if name.startswith("emails:"):
            own = {"emails:starter": "offer", "emails:countdown": "x"}
            return [own.get(name, self.email.pk)]
        if name.startswith("automations:step_") and name != "automations:step_add":
            return [self.step]
        if name.startswith("automations:"):
            more = ["wait"] if name.endswith("step_add") else []
            return [self.automation.pk, *more]
        if name.startswith("campaigns:"):
            return [self.campaign.pk]
        if name.startswith("sending:"):
            return [self.sending_things[name.removeprefix("sending:").split("_")[0]].pk]
        if name.startswith("api_pages:"):
            return [self.api_things[name.removeprefix("api_pages:").split("_")[0]].pk]
        if name.startswith("console:server"):
            return ["smtp"] if name.endswith("add") else [self.sending_things["server"].pk]
        return [self.a.pk if name.startswith("console:") else viewer]

    def test_every_page_enforces_its_access(self):
        """Open every page as every kind of user."""
        set_end_date(self.a, ends_on=timezone.localdate(), is_trial=False)
        self.payment = record_payment(
            self.a, amount=1, method="cash", paid_on=timezone.localdate(), months=1
        )
        package = self.payment.package
        Package.objects.filter(pk=package.pk).update(price=100, status="public")
        with company_context(self.a):
            self.checkout = open_checkout(self.a, package, self.owner, "bkash", status="check")
            job = ImportJob.objects.create(kind="csv", file_name="x", status="done")
            group = ContactList.objects.create(name="L")
            self.contact_things = {
                "contact": Contact.objects.create(email="c@x.test"),
                "list": group,
                "tag": Tag.objects.create(name="T"),
                "field": add_field("City", "text"),
                "segment": Segment.objects.create(
                    name="S", rules=[{"field": "list", "op": "in", "value": group.pk}]
                ),
                "unblock": Suppression.objects.create(email="b@x.test"),
                "import": job,
            }
            design = {"blocks": [new_block("text")]}
            self.email = EmailTemplate.objects.create(name="E", kind="offer", design=design)
            self.sending_things = make_sending(self.a)
            key, hook = (
                ApiKey.objects.create(name="K"),
                Webhook.objects.create(url="https://x.test"),
            )
            self.api_things = {"key": key, "hook": hook, "root": key}
            self.campaign = Campaign.objects.create(name="C", email=self.email)
            self.automation = make_automation(self.a, "welcome", self.owner)
            self.step = self.automation.steps.first().pk
        people = {"visitor": None, "root": self.root, **self.users}
        checked = 0
        for name, pattern in named_views():
            access = pattern.callback.access
            if access in ("public", "api"):  # test_api.py opens those
                continue
            url = reverse(name, args=self.args_for(name, str(pattern.pattern)))
            for label, user in people.items():
                self.client.logout()
                if user:
                    self.client.force_login(user)
                if user is None:
                    allowed = False
                elif access == "signed_in":
                    allowed = True
                elif access == "root":
                    allowed = user.is_root
                else:
                    code = access.removeprefix("company:")
                    allowed = not user.is_root and (code == "any" or user.can(code))
                with self.subTest(page=name, user=label):
                    response = self.client.get(url)
                    if allowed:
                        self.assertIn(response.status_code, (200, 302, 400, 405))
                        self.assertNotIn("/login/", response.get("Location", ""))
                    elif user is None:
                        self.assertIn("/login/?next=", response["Location"])
                    else:
                        self.assertEqual(response.status_code, 403)
                    checked += 1
        self.assertGreater(checked, 40)

    def test_menu_lists_only_pages_that_open(self):
        for user in (self.root, *self.users.values()):
            self.client.force_login(user)
            html = self.client.get(reverse("core:start"), follow=True).content.decode()
            links = re.findall(r'class="nav-link[^"]*" href="([^"]+)"', html)
            self.assertTrue(links)
            for link in links:
                self.assertEqual(self.client.get(link).status_code, 200, (user, link))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/app/"), reverse("accounts:team"))
        self.client.force_login(self.users[Role.EDITOR])
        self.assertNotContains(self.client.get("/app/"), reverse("accounts:team"))

    def test_dashboard_offers_only_links_that_open(self):
        for role, user in self.users.items():
            self.client.force_login(user)
            html = self.client.get("/app/").content.decode()
            main = html[html.index('id="content"') :]
            for link in set(re.findall(r'href="(/[^"]*)"', main)):
                self.assertEqual(self.client.get(link).status_code, 200, (role, link))

    def test_dashboard_of_a_new_and_of_a_busy_company(self):
        self.client.force_login(self.owner)
        page = self.client.get("/app/")
        self.assertContains(page, 'class="setup"')
        self.assertContains(page, "<dd>–</dd>", count=2)
        with company_context(self.b):
            Contact.objects.create(email="theirs@b.test")
        with company_context(self.a):
            Contact.objects.create(email="one@a.test")
            Contact.objects.create(email="two@a.test")
            Suppression.objects.create(email="two@a.test", reason="manual")
            Campaign.objects.create(name="First", status="sent", started_at=timezone.now())
            Campaign.objects.create(name="Next")
        page = self.client.get("/app/")
        self.assertNotContains(page, 'class="setup"')
        self.assertContains(page, "First")
        self.assertEqual((page.context["contacts"], page.context["can_email"]), (2, 1))
        tiles = self.client.get("/app/contacts/").context["tiles"]
        self.assertEqual([count for *_, count in tiles], [2, 1, 1])
        tiles = self.client.get("/app/campaigns/").context["tiles"]
        self.assertEqual(
            [(str(v), n) for v, _, _, n in tiles], [("", 2), ("draft", 1), ("sent", 1)]
        )

    def test_inactive_company_is_shut_out(self):
        self.client.force_login(self.owner)
        Company.objects.filter(pk=self.a.pk).update(is_active=False)
        response = self.client.get("/app/team/")
        self.assertContains(response, "not active", status_code=403)
        self.client.logout()
        self.assertContains(self.sign_in(self.owner.email), "not active")

    def test_every_css_class_used_exists(self):
        root = settings.BASE_DIR
        css = "".join(f.read_text(encoding="utf8") for f in (root / "static/css").glob("*.css"))
        css += Branding().css
        known = set(re.findall(r"\.([a-zA-Z][\w-]*)", css))
        used = set()
        for f in (root / "templates").rglob("*.html"):
            for value in re.findall(r'class="([^"]*)"', f.read_text(encoding="utf8")):
                used |= set(re.sub(r"\{[%{].*?[%}]\}", " ", value).split())
        used = {name for name in used if not name.endswith("-")}
        self.assertEqual(used - known, set())


class LoginTests(PanelCase):
    def test_people_land_on_their_own_panel(self):
        self.sign_in("ROOT@x.test")
        self.assertRedirects(self.client.get("/start/"), "/console/")
        self.client.logout()
        self.sign_in(self.owner.email)
        self.assertRedirects(self.client.get("/start/"), "/app/")

    def test_attempts_are_recorded(self):
        self.sign_in(self.owner.email, "wrong")
        self.sign_in("nobody@x.test", "wrong")
        self.sign_in(self.owner.email)
        self.assertEqual(
            list(LoginActivity.objects.order_by("pk").values_list("email", "company", "success")),
            [
                (self.owner.email, self.a.pk, False),
                ("nobody@x.test", None, False),
                (self.owner.email, self.a.pk, True),
            ],
        )

    @override_settings(LOGIN_MAX_FAILS_PER_EMAIL=3)
    def test_repeated_failures_are_blocked_for_that_address_only(self):
        for _ in range(3):
            self.sign_in(self.owner.email, "wrong")
        self.assertContains(self.sign_in(self.owner.email), "Too many failed tries")
        self.assertEqual(LoginActivity.objects.count(), 3)
        self.assertEqual(self.sign_in(self.owner.email, REMOTE_ADDR="10.0.0.9").status_code, 302)

    @override_settings(LOGIN_MAX_FAILS_PER_EMAIL=3)
    def test_a_success_clears_earlier_failures(self):
        for password in ("wrong", "wrong", PASSWORD, "wrong"):
            self.sign_in(self.owner.email, password)
            self.client.logout()
        self.assertEqual(self.sign_in(self.owner.email).status_code, 302)

    @override_settings(LOGIN_MAX_FAILS_PER_IP=3)
    def test_one_address_cannot_try_many_emails(self):
        for n in range(3):
            self.sign_in(f"{n}@x.test", "wrong")
        self.assertContains(self.sign_in(self.owner.email), "Too many failed tries")

    def test_password_reset(self):
        self.client.post("/password/reset/", {"email": self.owner.email})
        link = re.search(r"http://testserver(\S+)", mail.outbox[0].body).group(1)
        page = self.client.get(link, follow=True)
        new = {"new_password1": "another-long-one", "new_password2": "another-long-one"}
        self.assertRedirects(self.client.post(page.request["PATH_INFO"], new), "/login/")
        self.assertEqual(self.sign_in(self.owner.email, "another-long-one").status_code, 302)
        self.assertContains(self.client.get(link, follow=True), "expired")


class TeamTests(PanelCase):
    def setUp(self):
        self.client.force_login(self.owner)

    def table(self, url="/app/team/", **params):
        return self.client.get(url, {"draw": 1, "length": 50, **params}).json()

    def test_list_shows_only_colleagues(self):
        data = self.table()
        self.assertEqual(data["recordsTotal"], 4)
        self.assertNotIn("o@b.test", str(data))
        self.assertEqual(self.table(**{"search[value]": "o@b.test"})["data"], [])
        self.assertEqual(self.table(**{"search[value]": "viewer@"})["recordsFiltered"], 1)

    def test_table_survives_bad_input_and_sorts(self):
        bad = {"start": "x", "length": "-5", "order[0][column]": "99"}
        self.assertEqual(len(self.table(**bad)["data"]), 1)
        rows = self.table(**{"order[0][column]": "1", "order[0][dir]": "desc"})["data"]
        self.assertEqual([r[1] for r in rows], ["Viewer", "Owner", "Manager", "Editor"])

    def test_names_are_escaped(self):
        User.objects.filter(pk=self.users["viewer"].pk).update(full_name="<script>x</script>")
        self.assertNotIn("<script>", str(self.table()))

    def test_activity_shows_only_own_company(self):
        for email in (self.other.email, self.owner.email, "nobody@x.test"):
            self.client.logout()
            self.sign_in(email)
        self.client.force_login(self.owner)
        data = self.table("/app/activity/")
        self.assertEqual([r[1] for r in data["data"]], [self.owner.email])

    def test_invited_person_can_join(self):
        form = {"full_name": "New Person", "email": "New@a.test", "role": "editor"}
        self.assertRedirects(self.client.post("/app/team/add/", form), "/app/team/")
        user = User.objects.get(email="new@a.test")
        self.assertEqual((user.company, user.role, user.is_invited), (self.a, "editor", True))
        self.assertEqual(mail.outbox[0].to, ["new@a.test"])
        link = re.search(r"http://testserver(\S+)", mail.outbox[0].body).group(1)
        self.client.logout()
        page = self.client.get(link, follow=True)
        new = {"new_password1": PASSWORD, "new_password2": PASSWORD}
        self.client.post(page.request["PATH_INFO"], new)
        self.assertEqual(self.sign_in("new@a.test").status_code, 302)

    def test_failed_invitation_email_keeps_the_person(self):
        form = {"full_name": "New", "email": "new@a.test", "role": "editor"}
        with (
            self.settings(EMAIL_BACKEND="tests.test_panel.BrokenBackend"),
            self.assertLogs("apps.accounts.views", "ERROR"),
        ):
            response = self.client.post("/app/team/add/", form, follow=True)
        self.assertContains(response, "could not be sent")
        self.assertTrue(User.objects.filter(email="new@a.test").exists())

    def test_email_must_be_free(self):
        form = {"full_name": "X", "email": "O@b.test", "role": "editor"}
        self.assertContains(self.client.post("/app/team/add/", form), "already has an account")

    def test_change_role_and_switch_off(self):
        member = self.users["editor"]
        url = reverse("accounts:member_edit", args=[member.pk])
        self.client.post(url, {"full_name": "E", "role": "viewer"})
        member.refresh_from_db()
        self.assertEqual((member.role, member.is_active), ("viewer", False))
        self.client.logout()
        self.assertContains(self.sign_in(member.email), "do not match")

    def test_cannot_touch_self_or_other_companies(self):
        form = {"full_name": "X", "role": "viewer"}
        for user, status in ((self.owner, 302), (self.other, 404), (self.root, 404)):
            url = reverse("accounts:member_edit", args=[user.pk])
            self.assertEqual(self.client.post(url, form).status_code, status)
        self.owner.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual((self.owner.role, self.other.role), ("owner", "owner"))

    def test_extra_fields_are_ignored(self):
        member = self.users["viewer"]
        self.client.post(
            reverse("accounts:member_edit", args=[member.pk]),
            {
                "full_name": "V",
                "role": "viewer",
                "is_active": "on",
                "is_root": "on",
                "company": self.b.pk,
                "email": "z@z.test",
            },
        )
        member.refresh_from_db()
        self.assertEqual(
            (member.is_root, member.company, member.email), (False, self.a, "viewer@a.test")
        )


class BrokenBackend:
    def __init__(self, *args, **kwargs):
        pass

    def send_messages(self, messages):
        raise ConnectionRefusedError
