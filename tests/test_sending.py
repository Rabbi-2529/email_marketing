import email
import email.policy
import re
import socket
from datetime import timedelta
from unittest import mock

import dkim
import dns.exception
import dns.resolver
from aiosmtpd.controller import Controller
from botocore.stub import ANY, Stubber
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.mail import EmailMessage, get_connection
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.billing.services import set_end_date
from apps.billing.usage import used
from apps.contacts.services import block
from apps.core.tenancy import company_context
from apps.sending import dnscheck, domains, mail, providers
from apps.sending.mail import return_path
from apps.sending.models import Domain, Message, Sender, SendingServer, SystemEmail
from apps.sending.tasks import recheck_all_domains
from apps.website import services as website
from tests.helpers import make_company, make_sending, make_server

User = get_user_model()
PARSE = email.policy.default


class Inbox:
    """A real mail server in this process."""

    def __init__(self):
        self.messages = []
        self.answer = None

    async def handle_RCPT(self, server, session, envelope, address, options):
        if self.answer:
            return self.answer
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        self.messages.append(envelope)
        return "250 OK"


def good_dns(domain):
    """A lookup that answers as if the company added every record."""
    values = {(r.host, r.kind): [r.value] for r in dnscheck.records_for(domain)}
    return lambda host, kind: values.get((host, kind), [])


class SendingCase(TestCase):
    def setUp(self):
        self.a = make_company("A", "a", domains=2, emails=5)
        self.owner = User.objects.create_user("o@a.test", "pw", company=self.a, role="owner")
        self.client.force_login(self.owner)

    def as_company(self, company=None):
        context = company_context(company or self.a)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def start_inbox(self):
        inbox = Inbox()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        controller = Controller(inbox, hostname="127.0.0.1", port=port, server_hostname="test")
        controller.start()
        self.addCleanup(controller.stop)
        return inbox, port


class DomainTests(SendingCase):
    def check(self, domain, lookup):
        with mock.patch.object(dnscheck, "lookup", lookup):
            return domains.check_domain(domain)

    def test_adding(self):
        self.as_company()
        url = "/app/sending/domains/add/"
        self.assertContains(self.client.post(url, {"name": "shop.com"}), "not set up on this")
        make_server()
        self.client.post(url, {"name": " https://www.Shop.com/about "})
        domain = Domain.objects.get()
        self.assertEqual(domain.name, "shop.com")
        self.assertContains(
            self.client.get(f"/app/sending/domains/{domain.pk}/"), domain.public_key
        )
        for name, message in (
            ("SHOP.com", "already have"),
            ("gmail.com", "Use your own domain"),
            ("192.168.1.1", "Enter a domain"),
            ("localhost", "Enter a domain"),
            ("bad domain", "Enter a domain"),
        ):
            self.assertContains(self.client.post(url, {"name": name}), message)
        self.client.post(url, {"name": "me@two.com"})
        self.assertContains(self.client.post(url, {"name": "three.com"}), "allows 2 sending")

    def test_ready_only_when_every_record_is_right(self):
        self.as_company()
        make_server(bounce_host="mail.host.test")
        domain = domains.add_domain(self.a, "shop.com")
        records = dnscheck.records_for(domain)
        self.assertEqual([r.key for r in records], ["dkim", "spf", "mx", "dmarc"])
        good = good_dns(domain)
        for left_out in records:
            lookup = lambda h, k, r=left_out: [] if (h, k) == (r.host, r.kind) else good(h, k)  # noqa: E731
            self.check(domain, lookup)
            self.assertFalse(domain.is_ready, left_out.key)
            self.assertEqual(domain.checks[left_out.key]["state"], "missing")
        self.assertTrue(self.check(domain, good).is_ready)

    def test_record_details(self):
        self.as_company()
        make_server(bounce_host="mail.host.test")
        domain = domains.add_domain(self.a, "news.shop.com")
        good = good_dns(domain)
        dkim_host = f"{domain.selector}._domainkey.news.shop.com"

        def state(key, host, kind, values):
            answers = {(host, kind): values}
            lookup = lambda h, k: answers.get((h, k), good(h, k))  # noqa: E731
            return dnscheck.check(domain, lookup)[key]["state"]

        half = len(domain.public_key) // 2
        spaced = f"v=DKIM1;k=rsa;p={domain.public_key[:half]} {domain.public_key[half:]}"
        bounce, dmarc = "bounce.news.shop.com", "_dmarc.news.shop.com"
        for expected, case in (
            ("ok", ("dkim", dkim_host, "TXT", [spaced])),
            ("wrong", ("dkim", dkim_host, "TXT", ["v=DKIM1; p=other"])),
            ("ok", ("spf", bounce, "TXT", ["hi", "v=spf1 a include:spf.host.test -all"])),
            ("wrong", ("spf", bounce, "TXT", ["v=spf1 include:spf.host.test.evil -all"])),
            ("wrong", ("spf", bounce, "TXT", ["v=spf1 include:spf.host.test", "v=spf1 a"])),
            ("ok", ("mx", bounce, "MX", ["20 MAIL.host.test."])),
            ("wrong", ("mx", bounce, "MX", ["10 other.test"])),
            ("ok", ("dmarc", dmarc, "TXT", ["v=DMARC1; p=reject; rua=mailto:x@y.z"])),
            ("wrong", ("dmarc", dmarc, "TXT", ["v=DMARC1"])),
        ):
            with self.subTest(case):
                self.assertEqual(state(*case), expected)
        parent = lambda h, k: (  # noqa: E731
            [] if h == dmarc else ["v=DMARC1;p=none"] if h == "_dmarc.shop.com" else good(h, k)
        )
        self.assertEqual(dnscheck.check(domain, parent)["dmarc"]["state"], "ok")

    def test_spf_without_a_bounce_server(self):
        """Emails then return to the From address, so SPF belongs on the domain itself."""
        self.as_company()
        make_server(spf="ip4:203.0.113.5 include:spf.host.test")
        domain = domains.add_domain(self.a, "shop.com")
        self.assertEqual(return_path(domain), "")
        record = next(r for r in dnscheck.records_for(domain) if r.key == "spf")
        self.assertEqual(record.host, "shop.com")
        self.assertIn("do not add a second", record.why)
        for text, state in (
            ("v=spf1 mx include:spf.host.test ip4:203.0.113.5 -all", "ok"),
            ("v=spf1 mx ip4:203.0.113.5 -all", "wrong"),
        ):
            found = dnscheck.check(domain, lambda h, k, t=text: [t] if h == "shop.com" else [])
            self.assertEqual(found["spf"]["state"], state)

    def test_a_missing_record_gets_three_days(self):
        self.as_company()
        domain = make_sending(self.a)["domain"]

        def down(host, kind):
            raise dnscheck.DnsDown

        self.check(domain, down)
        self.assertIsNone(domain.failing_since)
        self.check(domain, lambda host, kind: [])
        self.assertTrue(domain.is_ready)
        self.assertEqual(domain.state[0], "Needs attention")
        domain.failing_since = timezone.now() - timedelta(days=4)
        self.check(domain, lambda host, kind: [])
        self.assertFalse(domain.is_ready)
        self.assertTrue(self.check(domain, good_dns(domain)).is_ready)

    def test_two_companies_cannot_both_use_a_domain(self):
        b = make_company("B", "b")
        make_server()
        with company_context(self.a):
            mine = domains.add_domain(self.a, "shop.com")
        with company_context(b):
            theirs = domains.add_domain(b, "shop.com")
            # Knowing the name is not enough: only their own key counts.
            self.assertFalse(self.check(theirs, good_dns(mine)).is_claimed)
        with company_context(self.a):
            self.assertTrue(self.check(mine, good_dns(mine)).is_ready)
        with company_context(b):
            self.check(theirs, good_dns(theirs))
            self.assertFalse(theirs.is_ready)
            self.assertIn("Another company", theirs.problem)

    def test_daily_check_covers_every_company(self):
        b = make_company("B", "b")
        one = make_sending(self.a)
        two = make_sending(b, "other.test", one["server"])
        with mock.patch.object(dnscheck, "lookup", lambda host, kind: []):
            recheck_all_domains()
        for company, things in ((self.a, one), (b, two)):
            with company_context(company):
                self.assertIsNotNone(Domain.objects.get(pk=things["domain"].pk).failing_since)

    def test_keys_are_encrypted_in_the_database(self):
        self.as_company()
        things = make_sending(self.a, server=make_server(password="hunter2secret"))
        with connection.cursor() as cursor:
            cursor.execute("select password from sending_sendingserver")
            self.assertNotIn("hunter2", cursor.fetchone()[0])
            cursor.execute("select private_key from sending_domain")
            self.assertNotIn("PRIVATE", cursor.fetchone()[0])
        self.assertIn("PRIVATE", Domain.objects.get(pk=things["domain"].pk).private_key)
        self.assertEqual(SendingServer.objects.get().password, "hunter2secret")


class DeliveryTests(SendingCase):
    def setUp(self):
        super().setUp()
        self.inbox, port = self.start_inbox()
        self.server = make_server(port=port, bounce_host="mail.host.test")
        self.things = make_sending(self.a, server=self.server)
        self.sender = self.things["sender"]
        self.as_company()

    def send(self, to="x@y.test", **values):
        content = mail.Email(to, values.pop("subject", "Hi"), "Text", "<p>Html</p>", **values)
        return mail.send_message(self.a, self.sender, content, kind="test")

    def test_a_real_signed_email_arrives(self):
        Sender.objects.update(name="দোকান", reply_to="care@shop.test")
        url = f"/app/sending/senders/{self.sender.pk}/test/"
        self.assertRedirects(self.client.post(url, {"to": "X@y.test"}), "/app/sending/")
        envelope = self.inbox.messages[0]
        self.assertEqual(envelope.mail_from, "bounces@bounce.shop.test")
        self.assertEqual(envelope.rcpt_tos, ["x@y.test"])
        message = email.message_from_bytes(envelope.content, policy=PARSE)
        self.assertEqual(message["From"].addresses[0].display_name, "দোকান")
        self.assertEqual(message["From"].addresses[0].addr_spec, "hello@shop.test")
        self.assertEqual(message["Reply-To"], "care@shop.test")
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        # Checked the way Gmail would: with the key that is in DNS.
        record = dnscheck.records_for(self.things["domain"])[0]
        dns = lambda name, timeout=5: record.value.encode()  # noqa: E731
        self.assertTrue(dkim.verify(envelope.content, dnsfunc=dns))
        changed = envelope.content.replace(b"can read", b"can't read")
        self.assertFalse(dkim.verify(changed, dnsfunc=dns))
        self.assertEqual(used(self.a, "emails"), 1)

    def test_headers_cannot_be_injected(self):
        self.send(subject="Hi\r\nBcc: victim@y.test", headers={"X-A": "1\nBcc: v@y.test"})
        message = email.message_from_bytes(self.inbox.messages[0].content, policy=PARSE)
        self.assertIsNone(message["Bcc"])

    def test_refusals(self):
        block(["no@y.test"])
        with self.assertRaisesMessage(mail.CannotSend, "blocked list"):
            self.send("NO@y.test")
        Domain.objects.update(verified_at=None)
        self.sender.domain.refresh_from_db()
        with self.assertRaisesMessage(mail.CannotSend, "not ready"):
            self.send()
        set_end_date(self.a, ends_on=timezone.localdate() - timedelta(days=30), is_trial=False)
        with self.assertRaisesMessage(mail.CannotSend, "not active"):
            self.send()
        self.assertEqual((self.inbox.messages, Message.objects.count()), ([], 0))

    def test_monthly_limit_counts_only_what_was_sent(self):
        self.inbox.answer = "550 No such person"
        self.assertEqual(self.send().status, "failed")
        self.assertIn("No such person", Message.objects.first().error)
        self.assertEqual(used(self.a, "emails"), 0)
        self.inbox.answer = None
        for _ in range(5):
            self.send()
        page = self.client.post(f"/app/sending/senders/{self.sender.pk}/test/", {"to": "a@b.test"})
        self.assertContains(page, "allows 5 emails per month. Ask for a bigger package")
        self.assertEqual(len(self.inbox.messages), 5)

    def test_error_kinds(self):
        def kind(answer):
            self.inbox.answer = answer
            with (
                self.assertRaises(providers.SendError) as caught,
                providers.connect(self.server) as send,
            ):
                send(b"Subject: x\r\n\r\nx", "a@b.test", "c@d.test", "")
            return caught.exception.kind

        self.assertEqual(kind("550 no"), "address")
        self.assertEqual(kind("451 busy"), "later")
        self.server.port = 1
        self.assertEqual(kind(None), "busy")

    def test_sender_addresses(self):
        form = {"name": "News", "local": "News.Team", "domain": self.things["domain"].pk}
        page = self.client.get("/app/sending/senders/add/")
        self.assertContains(page, "How to add a sender email")
        self.assertContains(page, 'data-go="', count=7)
        self.client.post("/app/sending/senders/add/", form)
        self.assertTrue(Sender.objects.filter(email="news.team@shop.test").exists())
        page = self.client.post("/app/sending/senders/add/", form)
        self.assertContains(page, "already have this address")
        b = make_company("B", "b")
        theirs = make_sending(b, "other.test", self.server)
        page = self.client.post(
            "/app/sending/senders/add/", {**form, "domain": theirs["domain"].pk}
        )
        self.assertContains(page, "Select a valid choice")
        url = f"/app/sending/senders/{theirs['sender'].pk}/test/"
        self.assertEqual(self.client.post(url, {"to": "a@b.test"}).status_code, 404)
        page = self.client.post("/app/sending/senders/add/", {**form, "local": "a b@c"})
        self.assertContains(page, "Use letters, numbers")


class SesTests(SendingCase):
    def setUp(self):
        super().setUp()
        self.server = make_server(
            kind="ses", region="ap-south-1", access_key="AK", secret_key="secret", spf=""
        )
        self.as_company()
        self.ses = providers.ses_client(self.server)
        self.stub = Stubber(self.ses)
        self.stub.activate()
        patch = mock.patch.object(providers, "ses_client", lambda server: self.ses)
        patch.start()
        self.addCleanup(patch.stop)

    def test_domain_is_registered_with_our_key(self):
        domain = domains.add_domain(self.a, "shop.com")
        values = {r.key: r.value for r in dnscheck.records_for(domain)}
        self.assertEqual(values["spf"], "v=spf1 include:amazonses.com ~all")
        self.assertEqual(values["mx"], "10 feedback-smtp.ap-south-1.amazonses.com")
        key = {"DomainSigningSelector": domain.selector, "DomainSigningPrivateKey": ANY}
        self.stub.add_response(
            "create_email_identity", {}, {"EmailIdentity": "shop.com", "DkimSigningAttributes": key}
        )
        self.stub.add_response("put_email_identity_mail_from_attributes", {})
        self.stub.add_response("get_email_identity", {"VerifiedForSendingStatus": False})
        with mock.patch.object(dnscheck, "lookup", good_dns(domain)):
            domains.check_domain(domain)
            self.assertFalse(domain.is_ready)
            self.assertIn("Amazon is confirming", domain.problem)
            self.stub.add_client_error("create_email_identity", "AlreadyExistsException")
            self.stub.add_response("put_email_identity_dkim_signing_attributes", {})
            self.stub.add_response("put_email_identity_mail_from_attributes", {})
            self.stub.add_response("get_email_identity", {"VerifiedForSendingStatus": True})
            self.assertTrue(domains.check_domain(domain).is_ready)
        self.stub.assert_no_pending_responses()

    def test_sending_and_errors(self):
        sender = make_sending(self.a, server=self.server)["sender"]
        content = mail.Email("x@y.test", "Hi", "Text")
        self.stub.add_response("send_email", {"MessageId": "id-1"})
        message = mail.send_message(self.a, sender, content, kind="test")
        self.assertEqual((message.status, message.provider_id), ("sent", "id-1"))
        for code, kind in (
            ("TooManyRequestsException", "busy"),
            ("BadRequestException", "address"),
            ("AccountSuspendedException", "server"),
            ("MessageRejected", "server"),
        ):
            self.stub.add_client_error("send_email", code, "No")
            with (
                self.assertRaises(providers.SendError) as caught,
                providers.connect(self.server) as send,
            ):
                send(b"x", "a@b.test", "c@d.test", "")
            self.assertEqual(caught.exception.kind, kind)


class ServerTests(SendingCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(User.objects.create_superuser("root@x.test", "pw"))

    def test_add_edit_and_test(self):
        inbox, port = self.start_inbox()
        form = {
            "name": "Mine", "host": "127.0.0.1", "port": port, "security": "none",
            "username": "", "password": "topsecret", "is_active": "on", "is_default": "on",
        }  # fmt: skip
        self.client.post("/console/servers/add/smtp/", form)
        server = SendingServer.objects.get()
        page = self.client.get(f"/console/servers/{server.pk}/")
        self.assertNotContains(page, "topsecret")
        self.assertContains(page, "Type a new one to change it")
        self.client.post(f"/console/servers/{server.pk}/", {**form, "password": "", "name": "New"})
        server.refresh_from_db()
        self.assertEqual((server.name, server.password), ("New", "topsecret"))
        self.client.post(
            f"/console/servers/{server.pk}/test/", {"from_email": "me@x.test", "to": "you@x.test"}
        )
        self.assertEqual(inbox.messages[0].rcpt_tos, ["you@x.test"])

    def test_a_new_default_takes_over(self):
        make_server()
        form = {"name": "SES", "region": "ap-south-1", "access_key": "AK", "is_active": "on"}
        page = self.client.post("/console/servers/add/ses/", form)
        self.assertContains(page, "This field is required")
        form |= {"secret_key": "s", "is_default": "on"}
        self.client.post("/console/servers/add/ses/", form)
        servers = SendingServer.objects.order_by("name").values_list("name", "is_default")
        self.assertEqual(list(servers), [("Main", False), ("SES", True)])

    def test_unsafe_choices_are_refused(self):
        form = {"name": "X", "host": "mail.x.test", "port": 25, "security": "none",
                "is_active": "", "is_default": "on"}  # fmt: skip
        page = self.client.post("/console/servers/add/smtp/", form)
        self.assertContains(page, "others could read the emails")
        self.assertContains(page, "must be in use")
        self.assertEqual(self.client.get("/console/servers/add/x/").status_code, 404)


@override_settings(
    EMAIL_BACKEND="apps.sending.system.Backend",
    SYSTEM_EMAIL_FALLBACK="django.core.mail.backends.console.EmailBackend",
    SYSTEM_EMAIL_NEEDED=True,
)
class SystemEmailTests(SendingCase):
    """Forgotten passwords, invitations and sign-up links, as in production."""

    URL = "/console/mailbox/"

    def setUp(self):
        super().setUp()
        cache.clear()
        self.root = User.objects.create_superuser("root@x.test", "pw")
        self.client.force_login(self.root)
        self.guest = User.objects.create_user("guest@x.test", company=self.a, role="owner")
        self.company = f"/console/companies/{self.a.pk}/"

    def invite(self):
        return self.client.post(f"{self.company}invite/{self.guest.pk}/", follow=True)

    def save(self, port=None, **values):
        if port is None:
            self.inbox, port = self.start_inbox()
        form = {
            "from_email": "help@x.test", "host": "127.0.0.1", "port": port, "security": "none",
            "to": "root@x.test", **values,
        }  # fmt: skip
        return self.client.post(self.URL, form, follow=True)

    def sent_to(self):
        return [m.rcpt_tos[0] for m in self.inbox.messages]

    def test_our_mailbox_is_filled_in_already(self):
        page = self.client.get(self.URL)
        self.assertContains(page, "Not set up yet")
        self.assertContains(page, 'value="mail.iglweb.com"')
        self.assertContains(page, 'value="support@iglweb.com"', count=2)
        page = self.client.get("/console/")
        self.assertContains(page, "cannot be sent yet")
        self.assertContains(page, ">A mailbox for forgotten passwords</a>")

    def test_it_sends_forgotten_passwords_and_nothing_else(self):
        self.assertContains(self.save(), "Working")
        self.assertNotContains(self.client.get("/console/"), "cannot be sent yet")
        self.assertContains(self.invite(), "Invitation emails are off")
        with self.assertRaises(OSError):
            get_connection(purpose="sign_ups").send_messages(
                [EmailMessage("a", "b", to=["c@x.test"])]
            )
        self.guest.set_password("Sundar-bon-77")
        self.guest.save()
        self.client.logout()
        self.client.post("/password/reset/", {"email": "guest@x.test"})
        self.assertEqual(self.sent_to(), ["root@x.test", "guest@x.test"])
        self.assertIn(b"/password/set/", self.inbox.messages[1].content)
        self.assertEqual(self.inbox.messages[1].mail_from, "help@x.test")
        self.assertFalse(SendingServer.objects.exists())  # so no campaign can use it

    def test_an_invited_person_can_ask_for_the_link_too(self):
        self.save()
        self.client.logout()
        self.client.post("/password/reset/", {"email": "Guest@x.test"})
        self.assertEqual(self.sent_to(), ["root@x.test", "guest@x.test"])
        link = re.search(rb"/password/set/\S+", self.inbox.messages[1].content)[0].decode()
        self.assertContains(self.client.get(link, follow=True), "Choose a password")
        self.guest.is_active = False
        self.guest.save()
        self.client.post("/password/reset/", {"email": "guest@x.test"})
        self.client.post("/password/reset/", {"email": "nobody@x.test"})
        self.assertEqual(len(self.inbox.messages), 2)

    def test_the_servers_page_points_to_the_mailbox(self):
        self.assertContains(self.client.get("/console/servers/"), "need their own mailbox")
        self.save()
        self.assertNotContains(self.client.get("/console/servers/"), "need their own mailbox")

    def test_root_can_switch_the_others_on(self):
        self.save(invitations="on", sign_ups="on")
        self.assertContains(self.invite(), "Invitation sent to guest@x.test")
        get_connection(purpose="sign_ups").send_messages([EmailMessage("a", "b", to=["c@x.test"])])
        self.assertEqual(self.sent_to(), ["root@x.test", "guest@x.test", "c@x.test"])

    def test_the_sign_up_page_uses_its_own_switch(self):
        with mock.patch("apps.website.services.send_mail") as send:
            data = {"email": "new@x.test", "company": "Shop", "name": "Rina"}
            data["package"] = mock.Mock(pk=1)
            website.send_link(data)
        self.assertEqual(send.call_args.kwargs["connection"].purpose, "sign_ups")

    def test_what_does_not_work_is_not_saved(self):
        self.assertContains(self.save(port=1), "Not saved")
        self.assertIsNone(SystemEmail.current())
        self.assertContains(self.save(port=1, host="mail.x.test"), "Without encryption")
        page = self.save(port=1, username="help@x.test")
        self.assertContains(page, "This field is required")

    def test_the_password_is_kept_and_never_shown(self):
        self.save(password="topsecret")
        self.assertNotContains(self.client.get(self.URL), "topsecret")
        self.save(from_email="new@x.test")
        row = SystemEmail.objects.get()
        self.assertEqual((row.password, row.from_email), ("topsecret", "new@x.test"))

    def test_a_mailbox_that_stops_working_is_reported(self):
        SystemEmail.objects.create(
            from_email="help@x.test", host="127.0.0.1", port=1, security="none", invitations=True
        )
        self.assertContains(self.invite(), "could not be sent")

    def test_only_root(self):
        self.client.force_login(self.guest)
        self.assertNotEqual(self.client.get(self.URL).status_code, 200)

    def test_root_can_copy_the_link_until_it_is_used(self):
        page = self.client.get(self.company)
        link = re.search(r'data-copy="https?://[^/]+(/password/set/[^"]+)"', page.content.decode())
        self.client.logout()
        self.assertContains(self.client.get(link[1], follow=True), "Choose a password")
        self.guest.set_password("Sundar-bon-77")
        self.guest.save()
        self.client.force_login(self.root)
        self.assertNotContains(self.client.get(self.company), "Copy invitation link")


class DomainPageTests(SendingCase):
    def test_every_record_says_what_to_fill_in(self):
        owner = User.objects.create_user("own@x.test", "pw", company=self.a, role="owner")
        self.client.force_login(owner)
        with company_context(self.a):
            domain = Domain.objects.create(
                name="fields.test", server=make_server(name="Fields", bounce_host="mx.x.test")
            )
            records = dnscheck.records_for(domain)
        page = self.client.get(f"/app/sending/domains/{domain.pk}/")
        self.assertContains(page, "<dt>TTL</dt><dd><code>300</code></dd>", count=len(records))
        self.assertContains(page, "<dt>Priority</dt>", count=1)
        self.assertContains(page, "<code>mx.x.test</code>")  # the priority is not in it twice
        self.assertContains(page, "DNS records have no port")
        self.assertContains(page, "How to add a record in cPanel")
        self.assertContains(page, f'<span data-type="3">{records[0].host}</span>')
        with company_context(self.a):
            Domain.objects.filter(pk=domain.pk).update(verified_at=timezone.now())
        page = self.client.get(f"/app/sending/domains/{domain.pk}/")
        self.assertNotContains(page, "How to add a record in cPanel")


class LookupTests(TestCase):
    """The domain's own servers are asked before those that remember old answers."""

    def look(self, own, usual, addresses=("8.8.8.8",)):
        def values(resolver, host, kind):
            answer = own if resolver.nameservers == ["8.8.8.8"] else usual
            if isinstance(answer, Exception):
                raise answer
            return answer

        with (
            mock.patch.object(dnscheck, "_own_servers", lambda host: list(addresses)),
            mock.patch.object(dnscheck, "_values", values),
            self.settings(DNS_SERVERS=["9.9.9.9"]),
        ):
            return dnscheck.lookup("_dmarc.shop.test", "TXT")

    def test_a_new_record_is_found_at_once(self):
        self.assertEqual(self.look(["new"], dns.resolver.NXDOMAIN()), ["new"])
        self.assertEqual(self.look(["new"], ["old"]), ["new"])

    def test_the_usual_way_is_the_fallback(self):
        self.assertEqual(self.look(dns.exception.Timeout(), ["there"]), ["there"])
        self.assertEqual(self.look(dns.resolver.NXDOMAIN(), dns.resolver.NXDOMAIN()), [])
        self.assertEqual(self.look(["never asked"], ["there"], addresses=()), ["there"])
        with self.assertRaises(dnscheck.DnsDown):
            self.look(dns.exception.Timeout(), dns.exception.Timeout())

    def test_servers_in_our_own_network_are_not_asked(self):
        found = {
            "a.": ["127.0.0.1"], "b.": ["10.0.0.5", "8.8.8.8"], "c.": ["169.254.169.254"],
        }  # fmt: skip

        class Usual:
            def resolve(self, name, kind):
                if kind == "NS":
                    return [mock.Mock(target=target) for target in found]
                return [mock.Mock(address=address) for address in found[name]]

        with (
            mock.patch.object(dnscheck, "_resolver", lambda lifetime: Usual()),
            mock.patch("dns.resolver.zone_for_name", lambda *args, **kwargs: "shop.test."),
        ):
            self.assertEqual(dnscheck._own_servers("shop.test"), ["8.8.8.8"])
