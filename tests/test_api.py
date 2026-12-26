import json
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.api import docs, keys, messages
from apps.api.models import SCOPES, ApiKey, RootKey, SavedAnswer
from apps.api.tasks import clean_answers, wake_messages
from apps.automations.models import Automation, Journey, Step
from apps.billing.services import set_end_date, set_suspended
from apps.billing.usage import used
from apps.campaigns import returns
from apps.campaigns.links import code_for, find
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.contacts.models import Contact, ContactList, ImportJob, Segment, Suppression, Tag
from apps.contacts.services import add_field, block
from apps.core.tenancy import company_context
from apps.sending.models import Hold, Message, SendingServer
from apps.sending.providers import _ses_labels
from apps.templates_lib.blocks import new_block
from apps.templates_lib.models import EmailTemplate
from apps.webhooks.models import Notice, Webhook
from tests.helpers import make_company, make_package, make_sending
from tests.test_campaigns import Post
from tests.test_tracking import BOUNCE

ORDER = {"to": "nadia@x.test", "subject": "Order {{n}}", "html": "<p>Hi {{first_name|there}}</p>",
         "data": {"n": 7}, "reference": "A-7"}  # fmt: skip


class ApiCase(TestCase):
    package = {}

    def setUp(self):
        cache.clear()
        self.a = make_company("Craft", "a", api=True, **self.package)
        self.b = make_company("Books", "b", api=True)
        self.things = make_sending(self.a)
        self.key = self.new_key(self.a)
        self.post = Post()
        patch = mock.patch.object(messages, "connect", self.post)
        patch.start()
        self.addCleanup(patch.stop)

    def new_key(self, company, scopes=tuple(SCOPES)):
        with company_context(company):
            return keys.make(ApiKey(name="K", scopes=list(scopes)), None)

    def call(self, method, path, data=None, key=None, run=True, **headers):
        """One request, and the jobs it leaves behind."""
        with self.captureOnCommitCallbacks(execute=run):
            return self.client.generic(
                method,
                f"/api/v1/{path}",
                b"" if data is None else json.dumps(data),
                "application/json",
                headers={"Authorization": f"Bearer {key or self.key}", **headers},
            )

    def inside(self):
        return company_context(self.a)

    def message(self, **values):
        with self.inside():
            return Message.objects.filter(kind="api", **values).latest("pk")


class DocumentedTests(ApiCase):
    """The documentation is the list of addresses, so nothing can be left out."""

    def calls(self, for_root=False):
        for section in docs.sections(for_root):
            for call in section["calls"]:
                yield call["method"], call["path"].removeprefix("/api/v1/")

    def test_every_address_needs_a_key(self):
        root = keys.make(RootKey(name="R"), None)
        for for_root in (False, True):
            for method, path in self.calls(for_root):
                path = path.replace("{id}", "1").replace("{uid}", "x")
                other = self.key if for_root else root
                for bad in ("wrong", other):
                    with self.subTest(method=method, path=path):
                        answer = self.call(method, path, {}, key=bad)
                        self.assertEqual(answer.status_code, 401)
                        self.assertEqual(answer.json()["error"]["code"], "no_key")

    def test_every_address_needs_its_permission_and_package(self):
        empty = self.new_key(self.a, ())
        plain = self.new_key(make_company("Plain", "c"))
        for method, path in self.calls():
            path = path.replace("{id}", "1").replace("{uid}", "x")
            with self.subTest(method=method, path=path):
                answer = self.call(method, path, {}, key=plain).json()
                self.assertEqual(answer["error"]["code"], "not_in_package")
                answer = self.call(method, path, {}, key=empty)
                if path in ("usage", "senders"):
                    self.assertEqual(answer.status_code, 200)
                else:
                    self.assertEqual(answer.json()["error"]["code"], "missing_permission")

    def test_nothing_of_another_company_can_be_reached(self):
        with company_context(self.b):
            Contact.objects.create(pk=1, email="secret@b.test")
            ContactList.objects.create(pk=1, name="Secret")
            Tag.objects.create(pk=1, name="Secret")
            EmailTemplate.objects.create(pk=1, name="Secret", kind="offer")
            Campaign.objects.create(pk=1, name="Secret")
            Webhook.objects.create(pk=1, url="https://secret.test")
            ImportJob.objects.create(pk=1, kind="csv", file_name="Secret")
            Message.objects.create(uid="x", kind="api", to="secret@b.test", from_email="b@b.test")
        for method, path in self.calls():
            path = path.replace("{id}", "1").replace("{uid}", "x")
            with self.subTest(method=method, path=path):
                answer = self.call(method, path, {})
                self.assertNotIn("ecret", answer.content.decode())
                if "/1" in path or path.endswith("/x"):
                    self.assertEqual(answer.status_code, 404)

    def test_every_example_works(self):
        with self.inside():
            design = {"blocks": [new_block("text", text="<p>Hi {{first_name}}</p>"),
                                 new_block("footer", address="Road 1")]}  # fmt: skip
            EmailTemplate.objects.create(pk=12, name="D", kind="offer", subject="Hi", design=design)
            ContactList.objects.create(pk=3, name="L")
            hook = Webhook.objects.create(url="http://127.0.0.1:9/", events=["opened"])
            made = {
                "contacts": Contact.objects.create(email="c@x.test").pk, "lists": 3,
                "tags": Tag.objects.create(name="T").pk, "templates": 12, "webhooks": hook.pk,
                "campaigns": Campaign.objects.create(name="C").pk,
                "segments": Segment.objects.create(name="S").pk,
            }  # fmt: skip
        public = mock.patch("apps.webhooks.forms.check")
        public.start()
        self.addCleanup(public.stop)
        done = 0
        for path, methods in docs.schema()["paths"].items():
            for method, spec in methods.items():
                body = spec.get("requestBody", {}).get("content", {}).get("application/json", {})
                for example in body.get("examples", {}).values():
                    place = path.removeprefix("/api/v1/")
                    place = place.replace("{id}", str(made.get(place.split("/")[0])))
                    with self.subTest(method=method, path=path), transaction.atomic():
                        with mock.patch("apps.contacts.importer.start"):
                            answer = self.call(method.upper(), place, example["value"])
                        # Everything works but starting a campaign that is still empty.
                        good = (409,) if place.endswith(("/send", "/action")) else (200, 201, 202)
                        self.assertIn(answer.status_code, good, answer.content)
                        transaction.set_rollback(True)
                    done += 1
        self.assertGreater(done, 14)

    def test_page_and_file_are_public(self):
        page = self.client.get("/api/docs/")
        self.assertContains(page, "Your first email")
        self.assertContains(page, "/api/v1/messages/batch")
        self.assertNotContains(page, "/api/v1/root/")
        self.assertIn("/api/v1/contacts", self.client.get("/api/openapi.json").json()["paths"])


class MessageTests(ApiCase):
    def test_an_order_email(self):
        with self.inside():
            Contact.objects.create(email="nadia@x.test", first_name="Nadia")
        answer = self.call(
            "POST", "messages", ORDER | {"to": "Nadia@X.test", "reply_to": "h@x.test"}
        )
        self.assertEqual(answer.status_code, 202)
        shown = answer.json()
        self.assertEqual((shown["status"], shown["subject"]), ("queued", "Order 7"))
        [(to, raw)] = self.post.sent
        self.assertEqual(to, "nadia@x.test")
        for part in (b"Subject: Order 7", b"Hi Nadia", b"Reply-To: h@x.test", b"DKIM-Signature"):
            self.assertIn(part, raw)
        self.assertNotIn(b"List-Unsubscribe", raw)
        shown = self.call("GET", f"messages/{shown['id']}").json()
        self.assertEqual((shown["status"], shown["reference"]), ("sent", "A-7"))
        self.assertEqual(self.message().html, "", "the content is not kept")
        self.assertEqual(used(self.a, "emails"), 1)
        found = self.call("GET", "messages?reference=A-7").json()
        self.assertEqual((len(found["data"]), found["next"]), (1, None))

    def test_values_are_escaped_in_html(self):
        self.call("POST", "messages", ORDER | {"html": "<p>{{n}}</p>", "data": {"n": "<script>"}})
        self.assertIn(b"&lt;script&gt;", self.post.sent[0][1])

    def test_a_design_and_the_unsubscribe_link(self):
        with self.inside():
            design = EmailTemplate.objects.create(
                name="D", kind="offer", subject="Hi {{first_name}}",
                design={"blocks": [new_block("text", text="<p>{{points}} points</p>"),
                                   new_block("footer", address="Road 1")]},
            )  # fmt: skip
            add_field("Points", "text")
        body = {"to": "n@x.test", "template": design.pk, "data": {"points": 5, "first_name": "Eva"}}
        self.assertEqual(self.call("POST", "messages", body).status_code, 202)
        raw = self.post.sent[0][1]
        self.assertIn(b"5 points", raw)
        self.assertIn(b"Subject: Hi Eva", raw)
        self.assertIn(b"List-Unsubscribe-Post", raw)
        code = code_for(self.message())
        self.assertContains(self.client.get(f"/u/{code}/"), "Stop these emails?")
        self.client.post(f"/u/{code}/")
        self.assertIsNotNone(self.message().unsubscribed_at)
        refused = self.call("POST", "messages", body)
        self.assertEqual(refused.json()["error"]["code"], "blocked")
        self.client.post(f"/u/{code}/", {"again": 1})
        self.assertEqual(self.call("POST", "messages", body).status_code, 202)
        self.assertEqual(self.client.get(f"/o/{code}.gif").status_code, 404)

    def test_wrong_input_says_what_is_wrong(self):
        for change, place in (
            ({"to": "nobody"}, "to"),
            ({"subject": None}, "subject"),
            ({"html": ""}, "html"),
            ({"from": "other@x.test"}, "from"),
            ({"template": 99}, "template"),
            ({"data": {"n": [1]}}, "data"),
        ):
            with self.subTest(place=place):
                answer = self.call("POST", "messages", ORDER | change)
                self.assertEqual(answer.status_code, 400)
                error = answer.json()["error"]
                self.assertIn(place, error["fields"])
                self.assertTrue(error["message"].startswith(place), error)
        bad = self.client.post("/api/v1/messages", "{", "application/json",
                               headers={"Authorization": f"Bearer {self.key}"})  # fmt: skip
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.post.sent, [])

    def test_headers_cannot_be_injected(self):
        self.call("POST", "messages", ORDER | {"subject": "Hi\r\nBcc: spy@x.test"})
        self.assertNotIn(b"\nBcc:", self.post.sent[0][1])

    def test_a_batch_goes_even_if_some_are_blocked(self):
        with self.inside():
            block(["b@x.test"])
        items = [{**ORDER, "to": f"{who}@x.test", "data": {"n": who}} for who in "abc"]
        answer = self.call("POST", "messages/batch", {"messages": items}).json()["messages"]
        self.assertEqual([row["status"] for row in answer], ["queued", "refused", "queued"])
        self.assertEqual(self.post.people, ["a@x.test", "c@x.test"])
        self.assertEqual(used(self.a, "emails"), 2)
        items[1]["to"] = "wrong"
        answer = self.call("POST", "messages/batch", {"messages": items})
        self.assertIn("messages[1].to", answer.json()["error"]["message"])

    def test_a_repeated_request_sends_once(self):
        once = {"Idempotency-Key": "order-7"}
        first = self.call("POST", "messages", ORDER, **once)
        again = self.call("POST", "messages", ORDER, **once)
        self.assertEqual((again.status_code, again.json()), (202, first.json()))
        self.assertEqual(again["Idempotency-Replayed"], "true")
        self.assertEqual(len(self.post.sent), 1)
        other = self.call("POST", "messages", ORDER | {"to": "z@x.test"}, **once)
        self.assertEqual(other.json()["error"]["code"], "key_used")
        # A refused request did nothing, so it may be repaired and sent with the same key.
        self.call("POST", "messages", {"to": "x"}, **{"Idempotency-Key": "k2"})
        fixed = self.call("POST", "messages", ORDER, **{"Idempotency-Key": "k2"})
        self.assertEqual(fixed.status_code, 202)
        with self.inside():
            self.assertEqual(SavedAnswer.objects.count(), 2)
            SavedAnswer.objects.update(created_at=timezone.now() - timedelta(days=3))
        clean_answers()
        with self.inside():
            self.assertEqual(SavedAnswer.objects.count(), 0)

    def later(self, **gap):
        moment = timezone.now() + timedelta(**gap)
        with mock.patch("django.utils.timezone.now", lambda: moment):
            with self.captureOnCommitCallbacks(execute=True):
                wake_messages()

    def test_a_busy_server_is_tried_again(self):
        for kind in ("busy", "server", "later"):
            with self.subTest(kind=kind):
                self.post.answers, self.post.sent = {"*": kind}, []
                self.call("POST", "messages", ORDER)
                self.assertEqual(self.message().status, "queued")
                self.later(seconds=30)
                self.assertEqual(self.message().tries, 1, "too early")
                self.later(minutes=2)
                self.assertEqual(self.message().tries, 2)
                self.post.answers = {}
                self.later(hours=2)
                self.assertEqual((self.message().status, len(self.post.sent)), ("sent", 1))

    def test_we_give_up_after_a_day_and_give_the_email_back(self):
        self.post.answers = {"*": "busy"}
        self.call("POST", "messages", ORDER)
        self.later(hours=25)
        self.assertEqual(self.message().status, "failed")
        self.assertEqual(used(self.a, "emails"), 0)

    def test_an_unsure_email_is_never_repeated(self):
        self.post.answers = {"*": "unsure"}
        self.call("POST", "messages", ORDER)
        self.assertEqual(self.message().status, "unsure")
        self.call("POST", "messages", ORDER, run=False)
        with self.inside():
            Message.objects.filter(status="queued").update(status="sending")  # we died here
        self.post.answers = {}
        self.later(minutes=11)
        self.assertEqual((self.message().status, self.post.sent), ("unsure", []))

    def test_a_job_that_was_lost_is_found_again(self):
        self.call("POST", "messages", ORDER, run=False)
        self.assertEqual(self.post.sent, [])
        self.later(minutes=1)
        self.assertEqual(len(self.post.sent), 1)

    def test_blocked_after_it_was_taken_in(self):
        self.call("POST", "messages", ORDER, run=False)
        with self.inside():
            block(["nadia@x.test"])
        self.later(minutes=1)
        self.assertEqual((self.message().status, self.post.sent), ("failed", []))

    def test_order_emails_keep_to_the_servers_pace(self):
        SendingServer.objects.update(per_hour=600)  # ten a minute
        items = [{**ORDER, "to": f"{n}@x.test"} for n in range(25)]
        self.call("POST", "messages/batch", {"messages": items})
        self.assertEqual(len(self.post.sent), 10)
        self.later(minutes=1)
        self.later(minutes=2)
        self.assertEqual(len(self.post.sent), 25)

    def test_a_bounce_blocks_the_address(self):
        self.call("POST", "messages", ORDER)
        code = code_for(self.message())
        self.assertEqual(find(code)[1], self.message())
        raw = BOUNCE.format(
            code=code, action="failed", status="5.1.1", reason="550 5.1.1 no such user"
        )
        self.assertEqual(returns.apply([returns.parse(raw.encode())]), 1)
        self.assertIsNotNone(self.message().bounced_at)
        self.assertEqual(self.call("POST", "messages", ORDER).json()["error"]["code"], "blocked")
        server = SendingServer(configuration_set="s")
        labels = _ses_labels(server, self.post.sent[0][1])
        self.assertEqual(labels["EmailTags"][0]["Value"].replace("_", ".", 1), code)

    def test_too_many_bounces_stop_the_company(self):
        items = [{**ORDER, "to": f"{n}@x.test"} for n in range(120)]
        self.call("POST", "messages/batch", {"messages": items})
        with self.inside():
            rows = [code_for(m) for m in Message.objects.filter(kind="api")[:7]]
        text = [BOUNCE.format(code=c, action="failed", status="5.1.1", reason="no such user")
                for c in rows]  # fmt: skip
        returns.apply([returns.parse(raw.encode()) for raw in text])
        with self.inside():
            self.assertTrue(Hold.objects.filter(lifted_at=None).exists())
        answer = self.call("POST", "messages", ORDER).json()["error"]
        self.assertEqual(answer["code"], "cannot_send")
        with self.inside():
            Hold.objects.update(lifted_at=timezone.now())
        self.assertEqual(self.call("POST", "messages", ORDER).status_code, 202)


class LimitTests(ApiCase):
    package = {"emails": 3, "contacts": 1}

    def test_package_limits_hold(self):
        items = [{**ORDER, "to": f"{n}@x.test"} for n in range(4)]
        answer = self.call("POST", "messages/batch", {"messages": items})
        self.assertEqual(
            (answer.status_code, answer.json()["error"]["code"]), (403, "limit_reached")
        )
        self.assertEqual(self.post.sent, [])
        self.assertEqual(self.call("POST", "contacts", {"email": "a@x.test"}).status_code, 201)
        again = self.call("POST", "contacts", {"email": "A@x.test", "first_name": "A"})
        self.assertEqual(again.status_code, 200)
        answer = self.call("POST", "contacts", {"email": "b@x.test"})
        self.assertEqual(answer.json()["error"]["code"], "limit_reached")
        limits = {row["name"]: row for row in self.call("GET", "usage").json()["limits"]}
        self.assertEqual((limits["contacts"]["used"], limits["emails"]["limit"]), (1, 3))

    def test_an_ended_package_only_reads(self):
        set_end_date(self.a, ends_on=timezone.localdate() - timedelta(days=60), is_trial=False)
        self.assertEqual(self.call("GET", "contacts").status_code, 200)
        answer = self.call("POST", "messages", ORDER)
        self.assertEqual(answer.json()["error"]["code"], "package_ended")
        set_suspended(self.a, True)
        self.assertEqual(self.call("GET", "contacts").json()["error"]["code"], "suspended")

    @override_settings(API_PER_MINUTE=2)
    def test_too_many_requests(self):
        other = self.new_key(self.a)
        codes = [self.call("GET", "usage").status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(self.call("GET", "usage", key=other).status_code, 200)

    def test_a_revoked_key_stops(self):
        with self.inside():
            self.assertIsNotNone(self.call("GET", "usage") and ApiKey.objects.get().used_at)
            self.assertNotIn(self.key, str(ApiKey.objects.values()))
            ApiKey.objects.update(revoked_at=timezone.now())
        self.assertEqual(self.call("GET", "usage").status_code, 401)


class AudienceTests(ApiCase):
    def test_contacts(self):
        with self.inside():
            add_field("City", "text")
            add_field("Birthday", "date")
        new = self.call("POST", "lists", {"name": "News"}).json()["id"]
        old = self.call("POST", "lists", {"name": "Old"}).json()["id"]
        body = {"email": "N@x.test", "data": {"city": "Dhaka", "birthday": "2000-02-01"},
                "lists": [old], "tags": ["VIP", "vip"]}  # fmt: skip
        shown = self.call("POST", "contacts", body).json()
        self.assertEqual(
            (shown["email"], shown["lists"], shown["tags"]), ("n@x.test", [old], ["VIP"])
        )
        body = {"email": "n@x.test", "lists": [new], "data": {"city": None}}
        shown = self.call("POST", "contacts", body).json()
        self.assertEqual((shown["lists"], shown["data"]), ([new, old], {"birthday": "2000-02-01"}))
        url = f"contacts/{shown['id']}"
        shown = self.call("PATCH", url, {"lists": [new], "phone": "017"}).json()
        self.assertEqual((shown["lists"], shown["phone"], shown["tags"]), ([new], "017", ["VIP"]))
        self.assertEqual(len(self.call("GET", f"contacts?list={new}").json()["data"]), 1)
        self.assertEqual(self.call("GET", f"contacts?list={old}").json()["data"], [])
        for bad in ({"data": {"nope": 1}}, {"data": {"birthday": "soon"}}, {"lists": [999]}):
            answer = self.call("PATCH", url, bad)
            self.assertEqual(answer.status_code, 400, bad)
        with self.inside():
            block(["n@x.test"], Suppression.Reason.UNSUBSCRIBED)
        self.assertEqual(self.call("GET", url).json()["blocked"], "unsubscribed")
        self.assertEqual(self.call("DELETE", url).status_code, 204)
        self.assertEqual(self.call("GET", url).status_code, 404)

    def test_pages(self):
        with self.inside():
            Contact.objects.bulk_create(Contact(email=f"{n}@x.test") for n in range(5))
        found, after = [], 0
        while after is not None:
            page = self.call("GET", f"contacts?limit=2&after={after}").json()
            found += [row["email"] for row in page["data"]]
            after = page["next"]
        self.assertEqual(found, [f"{n}@x.test" for n in range(5)])
        self.assertEqual(self.call("GET", "contacts?after=x").status_code, 400)

    def test_names_are_used_once(self):
        first = self.call("POST", "tags", {"name": "A"}).json()["id"]
        self.assertEqual(self.call("POST", "tags", {"name": "a"}).status_code, 400)
        self.assertEqual(self.call("PATCH", f"tags/{first}", {"name": "a"}).json()["name"], "a")
        self.assertEqual(self.call("DELETE", f"tags/{first}").status_code, 204)
        bad = {"name": "S", "rules": [{"field": "nope", "op": "is", "value": 1}]}
        self.assertEqual(self.call("POST", "segments", bad).status_code, 400)

    def test_import(self):
        group = self.call("POST", "lists", {"name": "Shop"}).json()["id"]
        people = [
            {"email": "a@x.test", "first_name": "=A"},
            {"email": "bad"},
            {"email": "c@x.test"},
        ]
        body = {"contacts": people, "lists": [group], "tag": "New", "consent": True}
        with self.settings(PRIVATE_ROOT=self.folder()):
            job = self.call("POST", "contacts/import", body)
            self.assertEqual(job.status_code, 202, job.content)
            shown = self.call("GET", f"contacts/import/{job.json()['id']}").json()
            self.assertEqual((shown["status"], shown["added"], shown["skipped"]), ("done", 2, 1))
            file = SimpleUploadedFile("x.csv", b"Email,First name\nd@x.test,Dina\n")
            with self.captureOnCommitCallbacks(execute=True):
                answer = self.client.post(
                    "/api/v1/contacts/import", {"file": file, "consent": "true"},
                    headers={"Authorization": f"Bearer {self.key}"},
                )  # fmt: skip
            self.assertEqual(answer.status_code, 202, answer.content)
        names = {c["email"]: c["first_name"] for c in self.call("GET", "contacts").json()["data"]}
        self.assertEqual(names, {"a@x.test": "=A", "c@x.test": "", "d@x.test": "Dina"})
        for bad in ({"consent": False}, {"contacts": [{"x": 1}]}, {"contacts": []}):
            self.assertEqual(self.call("POST", "contacts/import", body | bad).status_code, 400)

    def folder(self):
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return folder.name


class CampaignTests(ApiCase):
    def test_make_send_and_see(self):
        with self.inside():
            design = EmailTemplate.objects.create(
                name="D", kind="offer", subject="Hi",
                design={"blocks": [new_block("text", text="<p>Hi</p>"),
                                   new_block("footer", address="Road 1")]},
            )  # fmt: skip
            Contact.objects.create(email="a@x.test")
        body = {"name": "Eid", "template": design.pk}
        self.assertEqual(self.call("POST", "campaigns", body).status_code, 400)  # to whom?
        made = self.call("POST", "campaigns", body | {"everyone": True}).json()
        self.assertEqual((made["status"], made["from"]), ("draft", "hello@shop.test"))
        url = f"campaigns/{made['id']}"
        self.assertEqual(
            self.call("PUT", url, body | {"everyone": True, "name": "Eid 2"}).json()["name"],
            "Eid 2",
        )
        past = self.call("POST", f"{url}/send", {"send_at": "2020-01-01T10:00:00+06:00"})
        self.assertEqual(past.json()["error"]["code"], "not_possible")
        later = (timezone.now() + timedelta(days=2)).isoformat()
        self.assertEqual(
            self.call("POST", f"{url}/send", {"send_at": later}).json()["status"], "scheduled"
        )
        self.assertEqual(self.call("DELETE", url).status_code, 409)
        back = self.call("POST", f"{url}/action", {"action": "unschedule"})
        self.assertEqual(back.json()["status"], "draft")
        with (
            mock.patch("apps.campaigns.engine.connect", self.post),
            self.settings(CAMPAIGN_LANES=1),
        ):
            self.assertEqual(self.call("POST", f"{url}/send").status_code, 202)
        self.assertEqual(self.post.people, ["a@x.test"])
        stats = self.call("GET", f"{url}/stats").json()
        self.assertEqual((stats["status"], stats["sent"], stats["waiting"]), ("sent", 1, 0))
        shown = self.call("POST", f"templates/{design.pk}/render", {}).json()
        self.assertIn("Hi", shown["html"])

    def test_writing_is_not_sending(self):
        with self.inside():
            campaign = Campaign.objects.create(name="C")
        key = self.new_key(self.a, ["campaigns.write"])
        answer = self.call("POST", f"campaigns/{campaign.pk}/send", {}, key=key)
        self.assertEqual(answer.status_code, 403)


class RootTests(ApiCase):
    def test_create_a_company(self):
        root = User.objects.create_superuser("r@r.test", "pw", full_name="Rabbi")
        key = keys.make(RootKey(name="R"), root)
        package = make_package("Gold", api=True)
        body = {"name": "New Shop", "owner_name": "Eva", "owner_email": "eva@x.test",
                "package": package.pk, "is_trial": True}  # fmt: skip
        made = self.call("POST", "root/companies", body, key=key)
        self.assertEqual(made.status_code, 201, made.content)
        self.assertEqual((made.json()["package"], made.json()["state"]), ("Gold", "trial"))
        self.assertIn("Rabbi", mail.outbox[0].body)
        self.assertEqual(self.call("POST", "root/companies", body, key=key).status_code, 400)
        url = f"root/companies/{made.json()['id']}"
        day = str(timezone.localdate() + timedelta(days=30))
        given = self.call(
            "POST", f"{url}/package", {"package": package.pk, "ends_on": day}, key=key
        )
        self.assertEqual((given.json()["state"], given.json()["ends_on"]), ("active", day))
        off = self.call("POST", f"{url}/suspend", {"suspended": True}, key=key)
        self.assertEqual(off.json()["state"], "suspended")
        self.assertEqual(self.call("GET", url, key=key).json()["company"]["name"], "New Shop")
        names = [row["name"] for row in self.call("GET", "root/companies", key=key).json()["data"]]
        self.assertEqual(len(names), Company.objects.count())


class PanelTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user("o@a.test", "pw", company=self.a, role="owner")
        self.client.force_login(self.owner)

    def test_a_key_is_shown_once_and_works(self):
        page = self.client.post("/app/api/keys/add/", {"name": "Shop", "scopes": ["messages.send"]})
        text = page.context["text"]
        self.assertContains(page, text)
        self.assertEqual(page["Cache-Control"], "no-store")
        self.assertNotContains(self.client.get("/app/api/"), text)
        self.assertEqual(self.call("POST", "messages", ORDER, key=text).status_code, 202)
        self.assertEqual(self.call("GET", "contacts", key=text).status_code, 403)
        table = self.client.get("/app/api/emails/", {"draw": 1}).json()
        self.assertEqual(table["recordsTotal"], 1)
        with self.inside():
            pk = ApiKey.objects.get(name="Shop").pk
        self.client.post(f"/app/api/keys/{pk}/revoke/")
        self.assertEqual(self.call("GET", "usage", key=text).status_code, 401)

    def test_a_session_does_not_open_the_api(self):
        self.assertEqual(self.client.get("/api/v1/contacts").status_code, 401)

    def test_without_the_feature(self):
        owner = User.objects.create_user(
            "o@c.test", "pw", company=make_company("Plain", "c"), role="owner"
        )
        self.client.force_login(owner)
        self.assertContains(self.client.get("/app/api/"), "does not include the API")
        self.assertRedirects(self.client.get("/app/api/keys/add/"), "/app/api/")

    def test_events_reach_the_outbox(self):
        with self.inside():
            Webhook.objects.create(url="https://x.test", events=["delivered", "failed"])
        with mock.patch("apps.webhooks.outbox.post", return_value=(200, "", 5)):
            self.call("POST", "messages", ORDER)
        with self.inside():
            notice = Notice.objects.get()
        self.assertEqual((notice.kind, notice.data["message"]["reference"]), ("delivered", "A-7"))
        self.assertIsNotNone(notice.sent_at)


class EventTests(ApiCase):
    def test_a_shop_reports_a_cart(self):
        with self.inside():
            automation = Automation.objects.create(
                name="Cart", trigger="cart", columns=["cart_total"], is_on=True
            )
            Step.objects.create(automation=automation, place=1, kind="wait", minutes=60)
        cart = {"event": "cart_updated", "email": "New@x.test", "first_name": "Nadia",
                "details": {"cart_total": "900", "other": "x"}}  # fmt: skip
        answer = self.call("POST", "events", cart)
        self.assertEqual((answer.status_code, answer.json()["automations"]), (202, 1))
        with self.inside():
            journey = Journey.objects.get()
            self.assertEqual(journey.values, {"cart_total": "900"})
            self.assertEqual((journey.contact.email, journey.contact.source), ("new@x.test", "api"))
        for wrong in ({**cart, "event": "Bad name"}, {**cart, "email": "x"}, {"event": "x"}):
            self.assertEqual(self.call("POST", "events", wrong).status_code, 400)
        other = self.call("POST", "events", cart, key=self.new_key(self.b))
        self.assertEqual(other.json()["automations"], 0)
        reader = self.new_key(self.a, ["contacts.read"])
        self.assertEqual(self.call("POST", "events", cart, key=reader).status_code, 403)
