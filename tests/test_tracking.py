import base64
import json
import re
from datetime import timedelta
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from django.core.cache import cache
from django.utils import timezone

from apps.accounts.models import User
from apps.campaigns import amazon, events, returns, services
from apps.campaigns.links import code_for
from apps.campaigns.models import Campaign, Event, Recipient
from apps.campaigns.tasks import read_returned_emails
from apps.contacts.models import Contact, Suppression
from apps.core.tenancy import bypass_company
from apps.sending.models import Hold, SendingServer
from apps.sending.providers import _ses_labels
from apps.templates_lib.blocks import new_block
from tests.helpers import make_company
from tests.test_campaigns import CampaignCase

PHONE = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"

BOUNCE = """From: MAILER-DAEMON@mx.test
To: bounces@host.test
Subject: Undelivered Mail Returned to Sender
Auto-Submitted: auto-replied
MIME-Version: 1.0
Content-Type: multipart/report; report-type=delivery-status; boundary="b"

--b
Content-Type: text/plain

I'm sorry to have to inform you that your message could not be delivered.

--b
Content-Type: message/delivery-status

Reporting-MTA: dns; mx.test
Arrival-Date: Sat, 26 Dec 2026 10:00:00 +0600

Final-Recipient: rfc822; someone@x.test
Action: {action}
Status: {status}
Diagnostic-Code: smtp; {reason}

--b
Content-Type: text/rfc822-headers

From: Shop <hello@shop.test>
Message-ID: <r.{code}@shop.test>
Subject: Hi

--b--
"""

SPAM = """From: complaints@inbox.test
To: bounces@host.test
Subject: FW: Hi
MIME-Version: 1.0
Content-Type: multipart/report; report-type=feedback-report; boundary="b"

--b
Content-Type: text/plain

This is an email abuse report.

--b
Content-Type: message/feedback-report

Feedback-Type: {kind}
User-Agent: Inbox/1
Version: 1

--b
Content-Type: message/rfc822

From: Shop <hello@shop.test>
Message-ID: <r.{code}@shop.test>
Subject: Hi

Hello
--b--
"""


def bounce(code, status="5.1.1", reason="550 5.1.1 User unknown", action="failed"):
    text = BOUNCE.format(code=code, status=status, reason=reason, action=action)
    return text.replace("\n", "\r\n").encode()


class TrackingCase(CampaignCase):
    def sent(self, number=1, *blocks, **values):
        """A campaign that went out a while ago."""
        self.people(number)
        campaign = self.campaign(*blocks, **values)
        self.approve(campaign)
        self.work()
        Recipient.objects.update(sent_at=timezone.now() - timedelta(hours=1))
        campaign.refresh_from_db()
        return campaign

    def visit(self, url, agent=PHONE, method="get"):
        path = url.removeprefix("http://localhost:8010")
        return getattr(self.client_class(), method)(path, headers={"user-agent": agent})


class LinkTests(TrackingCase):
    def blocks(self):
        return (
            new_block("text", text='<p><a href="https://shop.com/?a=1&amp;b=2">See</a></p>'),
            new_block("button", button="Go", link="https://shop.com/{{first_name|you}}"),
            new_block("button", button="Again", link="https://shop.com/?a=1&b=2"),
        )

    def html(self, position=0):
        message = __import__("email").message_from_bytes(
            self.post.sent[position][1], policy=__import__("email.policy").policy.default
        )
        parts = [message.get_body((kind,)).get_content() for kind in ("html", "plain")]
        return parts

    def test_clicks_reach_the_real_page_and_are_counted(self):
        campaign = self.sent(2, *self.blocks())
        self.assertEqual(
            campaign.links, ["https://shop.com/?a=1&b=2", "https://shop.com/{{@first_name|you}}"]
        )
        html, text = self.html()
        found = re.findall(r'href="(http://localhost:8010/c/[^"]+)"', html)
        self.assertEqual([url[-3:] for url in found], ["/1/", "/2/", "/1/"])
        self.assertNotIn("shop.com", html)
        self.assertNotIn("/c/", text)
        self.assertIn("https://shop.com/N0", text)

        self.assertEqual(self.visit(found[0])["Location"], "https://shop.com/?a=1&b=2")
        answer = self.visit(found[1])
        self.assertEqual((answer.status_code, answer["Location"]), (302, "https://shop.com/N0"))
        self.assertIn("no-store", answer["Cache-Control"])
        self.visit(found[1])
        person = Recipient.objects.get(email="p0000@x.test")
        self.assertEqual((person.clicks, person.opens), (3, 0))
        self.assertTrue(person.opened_at and person.clicked_at)
        self.assertEqual(Event.objects.count(), 2)
        report = services.report(campaign)
        self.assertEqual((report["clicked"], report["clicked_share"]), (1, "50.0%"))
        self.assertEqual([link["people"] for link in report["links"]], [1, 1])
        self.assertEqual(self.visit(found[0][:-2] + "9/").status_code, 404)
        self.assertEqual(self.visit("/c/1-1." + "a" * 43 + "/1/").status_code, 404)

    def test_a_strange_name_cannot_change_where_a_link_goes(self):
        campaign = self.sent(1, *self.blocks())
        Contact.objects.update(first_name="../../evil?x=1&y=\r\nSet-Cookie: a")
        answer = self.visit(f"/c/{code_for(campaign.recipients.get())}/2/")
        self.assertTrue(answer["Location"].startswith("https://shop.com/..%2F..%2Fevil%3Fx%3D1"))
        Contact.objects.all().delete()
        answer = self.visit(f"/c/{code_for(campaign.recipients.get())}/2/")
        self.assertEqual(answer["Location"], "https://shop.com/you")

    def test_opens(self):
        campaign = self.sent(3)
        pictures = [re.search(r'src="([^"]+/o/[^"]+)"', self.html(n)[0])[1] for n in range(3)]
        answer = self.visit(pictures[0], "Mozilla/5.0 (via ggpht.com GoogleImageProxy)")
        self.assertEqual(answer["Content-Type"], "image/gif")
        self.assertIn("no-store", answer["Cache-Control"])
        self.visit(pictures[0])
        self.visit(pictures[1], "Mozilla/5.0")  # Apple loads them without anyone looking
        self.visit(pictures[1], "Barracuda Link Scanner")
        self.visit(pictures[1], method="head")
        report = services.report(campaign)
        self.assertEqual((report["opened"], report["opened_share"]), (1, "33.3%"))
        self.assertEqual(Recipient.objects.get(email="p0000@x.test").opens, 2)
        self.assertEqual(Event.objects.filter(is_machine=True).count(), 1)
        Recipient.objects.update(sent_at=timezone.now())
        self.visit(pictures[2])  # within a second of sending: a scanner
        self.assertEqual(services.report(campaign)["opened"], 1)

    def test_without_counting(self):
        campaign = self.sent(1, *self.blocks(), track=False)
        html, _ = self.html()
        self.assertEqual(campaign.links, [])
        self.assertIn("https://shop.com/N0", html)
        self.assertNotIn("/o/", html)
        self.assertNotIn("{{", html)

    def test_unsubscribing_is_on_the_report(self):
        campaign = self.sent(2)
        code = code_for(campaign.recipients.first())
        self.client.post(f"/u/{code}/")
        self.assertEqual(services.report(campaign)["unsubscribed"], 1)
        page = self.client.get(f"/app/campaigns/{campaign.pk}/people/?draw=1&did=unsubscribed")
        self.assertIn("Unsubscribed", page.json()["data"][0][2])
        self.assertEqual(len(page.json()["data"]), 1)
        self.client.post(f"/u/{code}/", {"again": "1"})
        self.assertEqual(services.report(campaign)["unsubscribed"], 0)
        self.client.post(f"/u/{code}/")
        self.assertEqual(services.report(campaign)["unsubscribed"], 1)

    def test_pages(self):
        campaign = self.sent(2, *self.blocks())
        self.visit(f"/c/{code_for(campaign.recipients.first())}/1/")
        page = self.client.get(f"/app/campaigns/{campaign.pk}/")
        self.assertContains(page, "50.0%")
        self.assertContains(page, "https://shop.com/?a=1&amp;b=2")
        rows = self.client.get(f"/app/campaigns/{campaign.pk}/people/?draw=1&did=not_opened").json()
        self.assertEqual(rows["recordsFiltered"], 1)


class ReturnTests(TrackingCase):
    def code(self, campaign, position=0):
        return code_for(campaign.recipients.order_by("pk")[position])

    def test_which_answers_mean_the_address_is_gone(self):
        for text, gone in (
            ("550 5.1.1 The email account that you tried to reach does not exist", True),
            ("550 5.4.1 Recipient address rejected: user unknown", True),
            ("550 Requested action not taken: mailbox unavailable", True),
            ("5.2.1 The account has been disabled", True),
            ("552 5.2.2 The mailbox is full", False),
            ("550 5.7.1 Message rejected as spam", False),
            ("550 5.7.26 unauthenticated email is not accepted due to domain policy", False),
            ("550 mailbox unavailable: your IP is on a blocklist", False),
            ("451 4.7.1 Try again later", False),
            ("554 5.1.8 Bad sender address", False),
        ):
            self.assertEqual(events.is_gone(text), gone, text)

    def test_bounces(self):
        campaign = self.sent(4)
        codes = [self.code(campaign, n) for n in range(4)]
        found = [
            returns.parse(bounce(codes[0])),
            returns.parse(bounce(codes[1], "5.2.2", "552 5.2.2 Mailbox full")),
        ]
        self.assertEqual([r.gone for r in found], [True, False])
        self.assertIsNone(returns.parse(bounce(codes[2], "4.4.7", "still trying", "delayed")))
        letter = f"From: MAILER-DAEMON@old.test\n\nNo such user.\nMessage-ID: <r.{codes[3]}@a.b>\n"
        found.append(returns.parse(letter.encode()))
        self.assertTrue(found[-1].gone)
        self.assertEqual((returns.apply(found), returns.apply(found)), (3, 3))
        self.assertEqual(
            sorted(Suppression.objects.values_list("email", "reason")),
            [("p0000@x.test", "bounced"), ("p0003@x.test", "bounced")],
        )
        report = services.report(campaign)
        self.assertEqual((report["bounced"], report["arrived"]), (3, 1))
        page = self.client.get(f"/app/campaigns/{campaign.pk}/people/?draw=1&did=bounced").json()
        self.assertIn("User unknown", page["data"][0][4] + page["data"][2][4])

    def test_holiday_answers_are_no_bounce(self):
        code = self.code(self.sent())
        away = f"From: a@x.test\nAuto-Submitted: auto-replied\nIn-Reply-To: <r.{code}@a.b>\n\nAway"
        self.assertIsNone(returns.parse(away.encode()))
        self.assertIsNone(returns.parse(b"\xff\xfe nonsense"))
        self.assertIsNone(returns.parse(b""))

    def test_nobody_can_block_someone_else(self):
        self.sent()
        forged = returns.parse(bounce("1-1." + "a" * 43))
        self.assertEqual(returns.apply([forged]), 0)
        self.assertFalse(Suppression.objects.exists())

    def test_spam_reports(self):
        campaign = self.sent(2)
        codes = [self.code(campaign, n) for n in range(2)]
        block = Suppression.objects.create(email="p0000@x.test", reason="unsubscribed")
        reports = [
            returns.parse(SPAM.format(code=code, kind=kind).encode())
            for code, kind in zip(codes, ("abuse", "not-spam"), strict=True)
        ]
        self.assertIsNone(reports[1])
        returns.apply(reports[:1])
        self.assertFalse(Suppression.objects.filter(pk=block.pk).exists())
        self.assertEqual(Suppression.objects.get().reason, "complained")
        self.client.post(f"/u/{codes[0]}/", {"again": "1"})
        self.assertEqual(Suppression.objects.get().reason, "complained")

    def test_refused_at_the_door(self):
        self.people(3)
        self.post.answers = {"p0001@x.test": "address"}
        with mock.patch("apps.campaigns.engine.is_gone", lambda text: True):
            campaign = self.campaign()
            self.approve(campaign)
            self.work()
        self.assertEqual(Suppression.objects.get().reason, "bounced")
        self.assertEqual(self.states(campaign), {"sent": 2, "failed": 1})
        self.assertEqual(services.report(campaign)["bounced_share"], "33.3%")


class Mailbox:
    """Stands in for an IMAP server."""

    def __init__(self, messages, validity=b"7"):
        self.messages, self.validity, self.asked = messages, validity, []

    def login(self, username, password):
        if password != "right":
            raise returns.imaplib.IMAP4.error("no")

    def select(self, name, readonly):
        assert readonly
        return "OK", [b"3"]

    def response(self, name):
        return name, [self.validity]

    def uid(self, command, *args):
        if command == "SEARCH":
            first = int(re.search(r"UID (\d+):", args[1])[1])
            found = [n for n in self.messages if n >= first] or [max(self.messages)]
            return "OK", [" ".join(map(str, found)).encode()]
        assert "PEEK" in args[1]
        self.asked.append(int(args[0]))
        return "OK", [(b"1 (UID", self.messages[int(args[0])]), b")"]

    def logout(self):
        pass


class InboxTests(TrackingCase):
    def setUp(self):
        super().setUp()
        SendingServer.objects.update(
            bounce_address="b@host.test", inbox_host="imap.host.test", inbox_username="b"
        )
        self.server.refresh_from_db()
        self.server.inbox_password = "right"
        self.server.save()

    def read(self, box):
        with mock.patch.object(returns.imaplib, "IMAP4_SSL", lambda *a, **k: box):
            read_returned_emails()
        self.server.refresh_from_db()

    def test_each_message_is_read_once(self):
        campaign = self.sent(3)
        codes = [code_for(person) for person in campaign.recipients.order_by("pk")]
        box = Mailbox({3: bounce(codes[0]), 8: b"From: x@y.test\n\nHello"})
        self.read(box)
        self.assertEqual((box.asked, self.server.inbox_mark), ([3, 8], "7:8"))
        self.read(box)
        self.assertEqual(box.asked, [3, 8])
        box.messages[9] = bounce(codes[1])
        self.read(box)
        self.assertEqual(box.asked, [3, 8, 9])
        self.assertEqual(Suppression.objects.count(), 2)
        box.validity = b"8"  # the mailbox was made anew, so its numbers start over
        self.read(box)
        self.assertEqual(self.server.inbox_mark, "8:9")

    def test_a_wrong_password_is_shown_to_root(self):
        self.server.inbox_password = "wrong"
        self.server.save()
        self.read(Mailbox({1: b""}))
        self.assertIn("refused the username", self.server.inbox_problem)
        self.client.force_login(User.objects.create_superuser("r@r.test", "pw"))
        self.assertContains(self.client.get("/console/servers/"), "Mailbox problem")

    def test_root_sets_it_up(self):
        self.client.force_login(User.objects.create_superuser("r@r.test", "pw"))
        url = f"/console/servers/{self.server.pk}/returns/"
        self.assertNotContains(self.client.get(url), "right")
        form = {"bounce_address": "new@host.test", "inbox_host": "imap.host.test",
                "inbox_port": 993, "inbox_username": "b", "inbox_password": "wrong"}  # fmt: skip
        with mock.patch.object(returns.imaplib, "IMAP4_SSL", lambda *a, **k: Mailbox({1: b""})):
            self.assertContains(self.client.post(url, form), "refused the username")
            self.assertRedirects(
                self.client.post(url, {**form, "inbox_password": ""}), "/console/servers/"
            )
        self.server.refresh_from_db()
        self.assertEqual(
            (self.server.bounce_address, self.server.inbox_password), ("new@host.test", "right")
        )
        self.assertContains(self.client.post(url, {**form, "bounce_address": ""}), "required")


class BrakeTests(TrackingCase):
    def test_too_many_bounces_stop_the_company(self):
        campaign = self.sent(120)
        rows = [returns.parse(bounce(code_for(r))) for r in campaign.recipients.order_by("pk")[:7]]
        returns.apply(rows[:6])  # exactly 5%
        self.assertFalse(Hold.objects.exists())
        Campaign.objects.update(status="sending")
        returns.apply(rows[6:])
        self.assertIn("5.8% of the emails bounced", Hold.objects.get().reason)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, "paused")
        with self.assertRaisesMessage(services.CampaignError, "Contact support"):
            services.resume(self.a, campaign)

        root = self.client_class()
        root.force_login(User.objects.create_superuser("r@r.test", "pw"))
        self.assertContains(root.get(f"/console/companies/{self.a.pk}/"), "5.8% of the emails")
        root.post(f"/console/companies/{self.a.pk}/release/")
        self.assertContains(root.get(f"/console/companies/{self.a.pk}/"), "Sending allowed again")
        services.resume(self.a, campaign)
        returns.apply(rows)  # root has seen this campaign, so it does not stop again
        self.assertFalse(Hold.objects.filter(lifted_at=None).exists())

    def test_spam_reports_stop_it_too(self):
        campaign = self.sent(120)
        for person in campaign.recipients.order_by("pk")[:3]:
            self.assertFalse(Hold.objects.exists())
            events.record_complaint(person)
            events.check_health(campaign.pk)
        self.assertIn("3 of 120 people marked it as spam", Hold.objects.get().reason)

    def test_a_bad_list_stops_while_sending(self):
        self.people(400)
        self.post.answers = {f"p{n:04}@x.test": "address" for n in range(0, 400, 4)}
        campaign = self.campaign()
        with mock.patch("apps.campaigns.engine.is_gone", lambda text: True):
            self.approve(campaign)
            self.work()
        campaign.refresh_from_db()
        self.assertEqual((campaign.status, len(self.post.sent)), ("paused", 75))

    def test_small_campaigns_are_left_alone(self):
        campaign = self.sent(20)
        returns.apply([returns.parse(bounce(code_for(r))) for r in campaign.recipients.all()[:10]])
        self.assertFalse(Hold.objects.exists())

    def test_other_companies_go_on(self):
        Hold.objects.create(reason="x")
        b = make_company("B", "b")
        from apps.core.tenancy import company_context

        with company_context(b):
            self.assertFalse(Hold.objects.exists())


class AmazonTests(TrackingCase):
    TOPIC = "arn:aws:sns:ap-south-1:123456789012:mail"
    CERT = "https://sns.ap-south-1.amazonaws.com/SimpleNotificationService-1.pem"

    def setUp(self):
        super().setUp()
        cache.clear()
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "sns.amazonaws.com")])
        now = timezone.now()
        cert = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(self.key.public_key()).serial_number(1)
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .sign(self.key, hashes.SHA256())
        )  # fmt: skip
        self.fetched = []

        def fetch(url):
            if not amazon.AMAZON.match(url):
                raise amazon.Refused("Not an Amazon address.")
            self.fetched.append(url)
            return cert.public_bytes(serialization.Encoding.PEM)

        patch = mock.patch.object(amazon, "_fetch", fetch)
        patch.start()
        self.addCleanup(patch.stop)
        self.ses = SendingServer.objects.create(
            name="SES", kind="ses", region="ap-south-1", topic=self.TOPIC, configuration_set="main"
        )

    def notice(self, message, kind="Notification", **changes):
        notice = {"Type": kind, "MessageId": "1", "TopicArn": self.TOPIC,
                  "Message": json.dumps(message), "Timestamp": "2026-12-26T00:00:00.000Z",
                  "SignatureVersion": "2", "SigningCertURL": self.CERT}  # fmt: skip
        if kind != "Notification":
            notice |= {"Token": "t", "SubscribeURL": self.CERT + "?confirm"}
        text = "".join(f"{n}\n{notice[n]}\n" for n in amazon.SIGNED[kind] if n in notice)
        signature = self.key.sign(text.encode(), padding.PKCS1v15(), hashes.SHA256())
        notice["Signature"] = base64.b64encode(signature).decode()
        return notice | changes

    def post_notice(self, notice):
        return self.client_class(enforce_csrf_checks=True).post(
            f"/hooks/ses/{self.ses.pk}/", json.dumps(notice), content_type="text/plain"
        )

    def event(self, code, **values):
        return {"mail": {"tags": {"ref": [code.replace(".", "_", 1)]}}, **values}

    def test_bounce_and_complaint(self):
        campaign = self.sent(3)
        codes = [code_for(r) for r in campaign.recipients.order_by("pk")]
        gone = {"bounceType": "Permanent", "bouncedRecipients": [{"diagnosticCode": "550 No"}]}
        full = {"bounceType": "Transient", "bounceSubType": "MailboxFull"}
        for event in (
            self.event(codes[0], eventType="Bounce", bounce=gone),
            self.event(codes[1], eventType="Bounce", bounce=full),
            self.event(codes[2], eventType="Complaint", complaint={}),
            {"eventType": "Delivery"},
        ):
            self.assertEqual(self.post_notice(self.notice(event)).status_code, 200)
        self.assertEqual(
            sorted(Suppression.objects.values_list("email", "reason")),
            [("p0000@x.test", "bounced"), ("p0002@x.test", "complained")],
        )
        self.assertEqual(self.fetched, [self.CERT], "the certificate is remembered")

    def test_only_amazon_is_believed(self):
        code = code_for(self.sent().recipients.get())
        event = self.event(code, eventType="Complaint", complaint={})
        for changes in (
            {"Message": json.dumps({**event, "x": 1})},
            {"TopicArn": self.TOPIC + "x"},
            {"SigningCertURL": "https://evil.test/a.pem"},
            {"SigningCertURL": "https://sns.ap-south-1.amazonaws.com.evil.test/a.pem"},
            {"SigningCertURL": "https://sns.x.amazonaws.com@evil.test/a.pem"},
            {"Signature": "AAAA"},
            {"Type": "Other"},
        ):
            answer = self.post_notice(self.notice(event, **changes))
            self.assertEqual(answer.status_code, 403, changes)
        self.assertEqual(self.post_notice([1]).status_code, 403)
        self.assertFalse(Suppression.objects.exists())

    def test_subscription_is_confirmed(self):
        self.assertEqual(
            self.post_notice(self.notice({}, "SubscriptionConfirmation")).status_code, 200
        )
        self.assertIn("?confirm", self.fetched[-1])

    def test_the_code_travels_as_a_tag(self):
        campaign = self.sent()
        code = code_for(campaign.recipients.get())
        labels = _ses_labels(self.ses, self.post.sent[0][1])
        self.assertEqual(labels["ConfigurationSetName"], "main")
        self.assertEqual(labels["EmailTags"][0]["Value"].replace("_", ".", 1), code)
        self.assertRegex(labels["EmailTags"][0]["Value"], r"\A[A-Za-z0-9_-]+\Z")
        with bypass_company():
            self.assertEqual(_ses_labels(SendingServer(kind="ses"), b""), {})
