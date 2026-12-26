import json
import socket
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.api import docs
from apps.campaigns import events
from apps.campaigns.models import Recipient
from apps.contacts.models import Contact
from apps.core.tenancy import company_context
from apps.webhooks import outbox, post
from apps.webhooks.forms import WebhookForm
from apps.webhooks.models import Call, Notice, Webhook
from apps.webhooks.tasks import clean_webhooks, wake_webhooks
from tests.helpers import make_company
from tests.test_campaigns import CampaignCase


class Receiver:
    """A real web server, as a customer would have."""

    def __init__(self, test, status=200):
        self.got, self.status = [], status
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.got.append((self.path, dict(self.headers), body))
                self.send_response(outer.status)
                self.send_header("Location", "http://127.0.0.1:1/")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{server.server_port}/hook?a=1"
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}).start()
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)

    @property
    def events(self):
        return [event for _, _, body in self.got for event in json.loads(body)["events"]]


class OutboxTests(TestCase):
    def setUp(self):
        self.a = make_company("A", "a")
        context = company_context(self.a)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.receiver = Receiver(self)
        self.hook = Webhook.objects.create(url=self.receiver.url, events=["bounced", "opened"])

    def tell(self, *kinds, number=1):
        with self.captureOnCommitCallbacks(execute=True) as jobs:
            for kind in kinds * number:
                outbox.notify(kind, {"email": "নাদিয়া@x.test"})
        return len(jobs)

    def later(self, **gap):
        moment = timezone.now() + timedelta(**gap)
        with mock.patch("django.utils.timezone.now", lambda: moment):
            with self.captureOnCommitCallbacks(execute=True):
                wake_webhooks()
        self.hook.refresh_from_db()

    def test_it_arrives_with_a_signature_that_the_documented_check_accepts(self):
        self.tell("bounced", "clicked")
        [(path, headers, body)] = self.receiver.got
        self.assertEqual(path, "/hook?a=1")
        [event] = self.receiver.events
        self.assertEqual((event["type"], event["data"]["email"]), ("bounced", "নাদিয়া@x.test"))
        place = {}
        exec(docs.CHECK, place)  # noqa: S102 (our own text, exactly as customers copy it)
        genuine = place["is_genuine"]
        signature = headers["Webhook-Signature"]
        self.assertTrue(genuine(self.hook.secret, signature, body))
        self.assertFalse(genuine(self.hook.secret, signature, body + b" "))
        self.assertFalse(genuine("other", signature, body))
        old = outbox.signature(self.hook.secret, 1000, body)
        self.assertFalse(genuine(self.hook.secret, old, body))

    def test_many_events_travel_together_in_order(self):
        jobs = self.tell("bounced", number=250)
        self.assertEqual(jobs, 1, "one job for all of them")
        self.assertEqual([c.events for c in Call.objects.order_by("pk")], [100, 100, 50])
        ids = [event["id"] for event in self.receiver.events]
        self.assertEqual(ids, list(Notice.objects.order_by("pk").values_list("uid", flat=True)))
        self.assertEqual(len(set(ids)), 250)

    def test_a_server_that_is_down_misses_nothing(self):
        self.receiver.status = 500
        self.tell("bounced")
        self.hook.refresh_from_db()
        self.assertEqual((self.hook.state[1], self.hook.problem), ("warn", "It answered 500."))
        self.tell("opened")
        self.assertEqual(len(self.receiver.got), 1, "it waits before trying again")
        self.later(minutes=1)
        self.assertEqual((len(self.receiver.got), self.hook.fails), (2, 2))
        self.receiver.got, self.receiver.status = [], 204
        self.later(hours=1)
        self.assertEqual([event["type"] for event in self.receiver.events], ["bounced", "opened"])
        self.assertEqual(self.hook.state[1], "ok")

    def test_it_is_switched_off_after_three_days(self):
        self.receiver.status = 404
        self.tell("bounced")
        self.later(days=3, minutes=5)
        self.assertFalse(self.hook.is_active)
        self.assertIn("three days", self.hook.problem)
        self.receiver.got, self.receiver.status = [], 200
        self.later(days=4)
        self.assertEqual(self.receiver.got, [])
        form = WebhookForm(
            {"url": self.hook.url, "events": ["bounced"], "is_active": True}, instance=self.hook
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.later(minutes=1)
        self.assertEqual(len(self.receiver.events), 1)

    def test_only_one_job_posts_at_a_time(self):
        Webhook.objects.update(busy_until=timezone.now() + timedelta(minutes=1))
        self.tell("bounced")
        self.assertEqual(self.receiver.got, [])
        self.later(minutes=2)  # that worker is gone
        self.assertEqual(len(self.receiver.got), 1)

    def test_events_that_come_while_posting_are_not_forgotten(self):
        told = outbox._told

        def slow(hook, rows):
            if len(self.receiver.got) == 0:
                Notice.objects.create(webhook=hook, kind="opened")  # its own job found us busy
            return told(hook, rows)

        with mock.patch.object(outbox, "_told", slow):
            self.tell("bounced")
        self.assertEqual(len(self.receiver.events), 2)

    def test_a_redirect_is_not_followed(self):
        self.receiver.status = 302
        self.assertEqual(outbox.send_test(self.hook).error, "It answered 302.")

    def test_old_records_go(self):
        self.tell("bounced")
        for model in (Notice, Call):
            model.objects.update(created_at=timezone.now() - timedelta(days=15))
        clean_webhooks()
        self.assertEqual((Notice.objects.count(), Call.objects.count()), (0, 0))

    def test_the_panel_page(self):
        owner = User.objects.create_user("o@a.test", "pw", company=self.a, role="owner")
        self.client.force_login(owner)
        url = f"/app/api/webhooks/{self.hook.pk}/"
        self.assertContains(self.client.post(f"{url}test/", follow=True), "It works")
        self.assertEqual(self.receiver.events[0]["type"], "test")
        self.client.post(f"{url}secret/")
        self.assertNotEqual(Webhook.objects.get().secret, self.hook.secret)
        bad = {"url": "ftp://x", "events": ["bounced"]}
        self.assertContains(self.client.post(url, bad), "starts with https://")
        self.client.post(f"{url}delete/")
        self.assertFalse(Webhook.objects.exists())


@override_settings(WEBHOOKS_TO_PRIVATE_ADDRESSES=False)
class AddressTests(SimpleTestCase):
    """Nobody may use us to look into our own network."""

    def found(self, *addresses):
        rows = [(None, None, None, "", (address, 443)) for address in addresses]
        return mock.patch.object(socket, "getaddrinfo", return_value=rows)

    def test_private_addresses_are_refused(self):
        for address in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "0.0.0.0",
                        "::1", "fe80::1%eth0", "fd00::1", "::ffff:127.0.0.1", "100.64.0.1",
                        "224.0.0.1"):  # fmt: skip
            with self.subTest(address=address), self.found("93.184.216.34", address):
                with self.assertRaises(post.BadAddress):
                    post.check("https://shop.test/x")
                with mock.patch.object(socket, "create_connection") as connect:
                    status, error, _ = post.post("https://shop.test/x", b"", {})
                self.assertIsNone(status)
                self.assertIn("not a public address", error)
                connect.assert_not_called()

    def test_the_checked_address_is_the_one_used(self):
        with self.found("93.184.216.34") as look:
            with mock.patch.object(socket, "create_connection", side_effect=OSError) as connect:
                post.post("https://shop.test/x", b"", {})
        self.assertEqual(connect.call_args[0][0], ("93.184.216.34", 443))
        self.assertEqual(look.call_count, 1)

    def test_odd_addresses(self):
        for url in ("http://shop.test/", "https://", "file:///etc/passwd", "https://u:p@shop.test",
                    "https://shop.test:99999/", "https://shop.test/\r\nX: y", "x"):  # fmt: skip
            with self.subTest(url=url), self.assertRaises(post.BadAddress):
                post.split(url)

    @override_settings(WEBHOOKS_TO_PRIVATE_ADDRESSES=True)
    def test_a_server_that_drips_is_cut_off(self):
        line = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(line.close)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def drip():
            caller, _ = line.accept()
            with caller:
                caller.sendall(b"HTTP/1.1 200 OK\r\nX: ")
                while not stop.wait(0.05):
                    try:
                        caller.sendall(b"x")
                    except OSError:
                        return

        threading.Thread(target=drip).start()
        with mock.patch.object(post, "AT_MOST", 0.5):
            status, error, ms = post.post(f"http://127.0.0.1:{line.getsockname()[1]}/", b"", {})
        self.assertIsNone(status)
        self.assertLess(ms, 3000)


class CampaignEventTests(CampaignCase):
    """What happens in a campaign reaches the webhook, once, and never for machines."""

    def test_the_life_of_an_email(self):
        kinds = Webhook.Kind.values
        hook = Webhook.objects.create(url="https://x.test", events=kinds)
        self.people(3)
        campaign = self.campaign()
        self.approve(campaign)
        self.work()
        Recipient.objects.update(sent_at=timezone.now() - timedelta(hours=1))
        campaign.refresh_from_db()
        campaign.links = ["https://shop.test/"]
        campaign.save()
        with self.captureOnCommitCallbacks(execute=False):
            one, two, three = campaign.recipients.select_related("campaign").order_by("pk")
            for _ in range(2):
                events.record_open(one, machine=True)
                events.record_open(one, machine=False)
                events.record_click(one, 1, machine=False)
                events.record_bounce(two, "5.1.1 no such user", gone=True)
                events.record_complaint(three)
                events.unsubscribe(one)
        found = list(hook.notices.order_by("pk").values_list("kind", "data__email"))
        self.assertEqual(
            sorted(found),
            sorted([
                *(("delivered", c.email) for c in Contact.objects.all()),
                ("opened", one.email), ("clicked", one.email), ("bounced", two.email),
                ("complained", three.email), ("unsubscribed", one.email),
            ]),
        )  # fmt: skip
        click = hook.notices.get(kind="clicked").data
        self.assertEqual((click["link"], click["campaign"]["name"]), ("https://shop.test/", "Eid"))
