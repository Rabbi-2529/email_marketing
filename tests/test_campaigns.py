import email
import email.policy
import re
from datetime import timedelta
from unittest import mock

import dkim
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.billing.services import set_end_date
from apps.billing.usage import used
from apps.campaigns import engine, services
from apps.campaigns.links import code_for
from apps.campaigns.models import Campaign, Lane, Recipient
from apps.campaigns.tasks import wake_campaigns
from apps.contacts.models import Contact, ContactList, ListMember, Segment, Suppression
from apps.contacts.services import block
from apps.core.tenancy import company_context
from apps.sending import dnscheck
from apps.sending.models import DailyEmails, SendingServer
from apps.sending.providers import SendError
from apps.sending.warmup import left_today
from apps.templates_lib.blocks import new_block
from apps.templates_lib.models import EmailTemplate
from tests.helpers import make_company, make_sending, make_server

User = get_user_model()
Status = Recipient.Status


class Post:
    """Stands in for the mail server. `answers` maps an address to a SendError kind."""

    def __init__(self):
        self.sent, self.answers, self.on_send = [], {}, None

    def __call__(self, server):
        return self

    def __enter__(self):
        return self.send

    def __exit__(self, *args):
        return False

    def send(self, raw, from_email, to, return_path):
        if self.on_send:
            self.on_send(to)
        kind = self.answers.get(to) or self.answers.get("*")
        if kind:
            raise SendError(kind, f"{kind}!")
        self.sent.append((to, raw))
        return f"id-{len(self.sent)}"

    @property
    def people(self):
        return sorted(to for to, _ in self.sent)


class Killed(BaseException):
    """The process dies. Nothing in the code catches this, as with a real kill."""


@override_settings(CAMPAIGN_LANES=1)
class CampaignCase(TestCase):
    package = {}

    def setUp(self):
        self.a = make_company("Craft", "a", **self.package)
        self.manager = User.objects.create_user("m@a.test", "pw", company=self.a, role="manager")
        self.client.force_login(self.manager)
        context = company_context(self.a)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.server = make_server(warm_up=False)
        self.things = make_sending(self.a, server=self.server)
        self.post, self.jobs = Post(), []
        for target, value in (
            ("connect", self.post),
            ("hand_over", lambda *job: self.jobs.append(job)),
        ):
            patch = mock.patch.object(engine, target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def people(self, number, prefix="p"):
        Contact.objects.bulk_create(
            [Contact(email=f"{prefix}{n:04}@x.test", first_name=f"N{n}") for n in range(number)]
        )

    def design(self, *blocks, subject="Hi {{first_name|friend}}"):
        design = {"blocks": [*blocks, new_block("footer", address="Road 1, Dhaka")]}
        return EmailTemplate.objects.create(name="D", kind="offer", subject=subject, design=design)

    def campaign(self, *blocks, everyone=True, **values):
        blocks = blocks or (new_block("text", text="<p>Dear {{first_name}}</p>"),)
        return Campaign.objects.create(
            name="Eid", email=self.design(*blocks), sender=self.things["sender"],
            everyone=everyone, by=self.manager, **values,
        )  # fmt: skip

    def approve(self, campaign, **options):
        with self.captureOnCommitCallbacks(execute=True):
            services.approve(self.a, campaign, self.manager, **options)

    def work(self, most=200):
        """Run waiting jobs that are due. Returns the waits asked for by the others."""
        waits = []
        while self.jobs:
            self.assertGreater(most := most - 1, 0, "The jobs never end.")
            *job, wait = self.jobs.pop(0)
            if wait:
                waits.append(wait)
            else:
                engine.run_lane(*job)
        return waits

    def after(self, **gap):
        """Pretend some time has passed for the timer."""
        moment = timezone.now() + timedelta(**gap)
        with mock.patch("django.utils.timezone.now", lambda: moment):
            with self.captureOnCommitCallbacks(execute=True):
                wake_campaigns()
            return self.work()

    def states(self, campaign):
        campaign.refresh_from_db()
        found = services.counts(campaign)
        return {s.value: found[s] for s in Status if found[s]}


class SendingTests(CampaignCase):
    def test_everyone_gets_their_own_email_once(self):
        self.people(250)
        block(["p0007@x.test"])
        campaign = self.campaign()
        self.approve(campaign)
        self.assertEqual(self.work(), [])
        self.assertEqual(self.states(campaign), {"sent": 249})
        self.assertEqual(campaign.status, "sent")
        self.assertEqual(len(set(self.post.people)), 249)
        self.assertNotIn("p0007@x.test", self.post.people)
        self.assertEqual(used(self.a, "emails"), 249)

        to, raw = self.post.sent[3]
        message = email.message_from_bytes(raw, policy=email.policy.default)
        self.assertEqual((message["To"], message["Subject"]), (to, "Hi N3"))
        self.assertIn("Dear N3", message.get_body(("html",)).get_content())
        record = dnscheck.records_for(self.things["domain"])[0]
        self.assertTrue(dkim.verify(raw, dnsfunc=lambda name, timeout=5: record.value.encode()))

    def test_unsubscribe_button_and_link(self):
        """Gmail reads the header as it stands, so it must be one plain, signed line."""
        self.people(1)
        campaign = self.campaign()
        self.approve(campaign)
        self.work()
        raw = self.post.sent[0][1].decode()
        url = re.search(r"\r\nList-Unsubscribe: <(http://localhost:8010/u/[\w.-]+/)>\r\n", raw)[1]
        self.assertIn("\r\nList-Unsubscribe-Post: List-Unsubscribe=One-Click\r\n", raw)
        self.assertRegex(raw, r"h=[^;]*List-Unsubscribe:List-Unsubscribe-Post;")
        message = email.message_from_string(raw, policy=email.policy.default)
        self.assertIn(url, message.get_body(("html",)).get_content())
        self.assertIn(url, message.get_body(("plain",)).get_content())

        path = url.removeprefix("http://localhost:8010")
        strict = self.client_class(enforce_csrf_checks=True)
        self.assertContains(strict.get(path), "Stop these emails?")
        self.assertFalse(Suppression.objects.exists(), "opening the link changes nothing")
        page = strict.post(path, {"List-Unsubscribe": "One-Click"})
        self.assertContains(page, "You are unsubscribed")
        self.assertEqual(Suppression.objects.get().reason, "unsubscribed")
        self.assertContains(strict.get(path), "You are unsubscribed")
        self.assertContains(strict.post(path, {"again": "1"}), "Welcome back")
        self.assertFalse(Suppression.objects.exists())
        for wrong in ("x", path[3:-2], "1-1." + "a" * 43):
            self.assertEqual(strict.get(f"/u/{wrong}/").status_code, 404)

    def test_subscribing_again_does_not_lift_other_blocks(self):
        self.people(1)
        campaign = self.campaign()
        self.approve(campaign)
        block(["p0000@x.test"], "complained")
        code = code_for(campaign.recipients.get())
        self.client.post(f"/u/{code}/", {"again": "1"})
        self.assertEqual(Suppression.objects.get().reason, "complained")

    def test_who_gets_it(self):
        self.people(6)
        ids = list(Contact.objects.order_by("pk").values_list("pk", flat=True))
        one, two = (ContactList.objects.create(name=n) for n in ("One", "Two"))
        for group, members in ((one, ids[:4]), (two, ids[3:5])):
            ListMember.objects.bulk_create([ListMember(group=group, contact_id=i) for i in members])
        rule = {"field": "first_name", "op": "is", "value": "N5"}
        segment = Segment.objects.create(name="Five", rules=[rule])
        audience = {"lists": [one.pk], "segments": [segment.pk], "not_lists": [two.pk]}
        campaign = self.campaign(everyone=False, audience=audience)
        self.approve(campaign)
        self.work()
        self.assertEqual([p[:5] for p in self.post.people], ["p0000", "p0001", "p0002", "p0005"])
        # A removed list could be the one that leaves people out, so nothing is guessed.
        two.delete()
        found = services.review(self.a, self.campaign(everyone=False, audience=audience))
        self.assertIn("was removed", found["stops"][0])

    def test_blocks_for_a_segment(self):
        self.people(2)
        rule = {"field": "first_name", "op": "is", "value": "N1"}
        segment = Segment.objects.create(name="VIP", rules=[rule])
        coupon = {**new_block("coupon", code="VIPCODE"), "segment": segment.pk}
        self.approve(self.campaign(new_block("text", text="<p>Hi</p>"), coupon))
        self.work()
        seen = {to[:5]: b"VIPCODE" in raw for to, raw in self.post.sent}
        self.assertEqual(seen, {"p0000": False, "p0001": True})

    def test_approved_text_is_what_goes_out(self):
        self.people(1)
        campaign = self.campaign()
        self.approve(campaign, send_at=timezone.now() + timedelta(hours=1))
        EmailTemplate.objects.update(subject="Changed", design={"blocks": []})
        self.assertEqual(self.after(minutes=30), [])
        self.assertEqual(self.post.sent, [])
        self.after(minutes=61)
        self.assertIn(b"Dear N0", self.post.sent[0][1])
        self.assertIn(b"Subject: Hi N0", self.post.sent[0][1])

    def test_unsubscribing_midway_counts(self):
        self.people(150)
        self.post.on_send = lambda to: to == "p0050@x.test" and block(["p0120@x.test"])
        campaign = self.campaign()
        self.approve(campaign)
        self.work()
        self.assertEqual(self.states(campaign), {"sent": 149, "skipped": 1})
        self.assertEqual(used(self.a, "emails"), 149)


class CrashTests(CampaignCase):
    def die_at(self, address, after=False):
        def on_send(to):
            if to == address:
                self.post.on_send = None
                if after:
                    self.post.send(b"", "", to, "")
                raise Killed

        self.post.on_send = on_send

    def test_a_killed_worker_never_causes_a_second_copy(self):
        self.people(230)
        campaign = self.campaign()
        self.approve(campaign)
        self.die_at("p0130@x.test", after=True)
        with self.assertRaises(Killed):
            self.work()
        self.assertEqual(self.after(seconds=30), [])  # its time is not up yet
        self.assertEqual(self.states(campaign)["queued"], 69)
        self.after(minutes=5)
        # It had left, but nobody told us, so it stays "not sure".
        self.assertEqual(self.states(campaign), {"sent": 229, "unsure": 1})
        self.assertEqual(len(self.post.people), 230)
        self.assertEqual(len(set(self.post.people)), 230)
        self.assertEqual(used(self.a, "emails"), 230)

    def test_an_old_job_that_comes_back_does_nothing(self):
        self.people(150)
        campaign = self.campaign()
        self.approve(campaign)
        first = self.jobs[0]
        self.work()
        engine.run_lane(*first[:-1])
        self.assertEqual((self.jobs, len(self.post.sent)), ([], 150))

    def test_two_workers_in_one_lane(self):
        """The slow one wakes up after its lane was given away."""
        self.people(20)
        campaign = self.campaign()
        self.approve(campaign)

        def rival(to):
            if to == "p0005@x.test" and self.post.on_send:
                self.post.on_send = None
                self.after(minutes=5)

        self.post.on_send = rival
        self.work()
        self.after(minutes=10)
        self.assertEqual(sorted(set(self.post.people)), self.post.people)
        self.assertEqual(self.states(campaign), {"sent": 20})
        self.assertEqual(campaign.status, "sent")

    def test_the_list_carries_on_after_a_crash(self):
        self.people(25)
        campaign = self.campaign()
        real, calls = engine._list_batch, []

        def dying(*args):
            calls.append(1)
            if len(calls) == 2:
                raise Killed
            return real(*args)

        with (
            mock.patch.object(engine, "LIST_BATCH", 10),
            mock.patch.object(engine, "_list_batch", dying),
        ):
            with self.assertRaises(Killed):
                self.approve(campaign)
            self.assertEqual(campaign.recipients.count(), 10)
            self.after(minutes=5)
        self.assertEqual(self.states(campaign), {"sent": 25})
        self.assertEqual(campaign.total, 25)

    def test_a_crash_while_paused_is_tidied_up(self):
        self.people(20)
        campaign = self.campaign()
        self.approve(campaign)
        self.die_at("p0005@x.test")
        with self.assertRaises(Killed):
            self.work()
        services.stop(self.a, campaign)
        self.after(minutes=5)
        self.assertEqual(self.states(campaign), {"sent": 5, "unsure": 1, "skipped": 14})
        self.assertEqual(used(self.a, "emails"), 6)
        self.assertFalse(Lane.objects.exclude(busy_until=None).exists())


class TroubleTests(CampaignCase):
    def test_refused_and_later(self):
        self.people(5)
        self.post.answers = {"p0001@x.test": "address", "p0002@x.test": "later"}
        campaign = self.campaign()
        self.approve(campaign)
        self.assertTrue(self.work())
        self.assertEqual(self.states(campaign), {"sent": 3, "failed": 1, "waiting": 1})
        self.assertEqual(used(self.a, "emails"), 3)
        for hours in (1, 3, 9):
            self.jobs = []
            self.after(hours=hours)
        self.assertEqual(self.states(campaign), {"sent": 3, "failed": 2})
        self.assertEqual(campaign.status, "sent")
        self.assertEqual(campaign.recipients.get(email="p0002@x.test").tries, 3)

    def test_unsure_is_not_repeated(self):
        self.people(2)
        self.post.answers = {"p0000@x.test": "unsure"}
        campaign = self.campaign()
        self.approve(campaign)
        self.work()
        self.assertEqual(self.states(campaign), {"sent": 1, "unsure": 1})

    def test_a_broken_server_pauses_and_loses_nobody(self):
        self.people(5)
        self.post.answers = {"*": "server"}
        campaign = self.campaign()
        self.approve(campaign)
        self.work()
        self.assertEqual(self.states(campaign), {"waiting": 5})
        self.assertEqual(campaign.status, "paused")
        self.assertIn("server!", campaign.note)
        self.assertEqual(used(self.a, "emails"), 0)
        self.post.answers = {}
        services.resume(self.a, campaign)
        self.work()
        self.assertEqual(self.states(campaign), {"sent": 5})

    def test_a_busy_server_is_tried_again(self):
        self.people(5)
        self.post.answers = {"*": "busy"}
        campaign = self.campaign()
        self.approve(campaign)
        self.assertEqual(self.work(), [60])
        self.assertEqual(self.states(campaign), {"waiting": 5})
        self.assertEqual((campaign.status, campaign.trouble), ("sending", 1))
        self.post.answers = {}
        self.after(minutes=10)
        self.assertEqual(self.states(campaign), {"sent": 5})
        self.assertEqual((campaign.trouble, campaign.note), (0, ""))
        Campaign.objects.update(status="sending", trouble=engine.MAX_TROUBLE - 1)
        self.assertEqual(engine._stumble(Campaign.objects.get(), SendError("busy", "x")), 0)
        self.assertEqual(Campaign.objects.get().status, "paused")

    def test_an_expired_package_pauses(self):
        self.people(150)
        campaign = self.campaign()
        self.approve(campaign)
        set_end_date(self.a, ends_on=timezone.localdate() - timedelta(days=30), is_trial=False)
        self.work()
        self.assertEqual(self.states(campaign), {"waiting": 150})
        self.assertIn("not active", campaign.note)

    def test_removed_sender(self):
        self.people(1)
        campaign = self.campaign()
        self.approve(campaign)
        self.things["sender"].delete()
        self.work()
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, "paused")
        with self.assertRaisesMessage(services.CampaignError, "was removed"):
            services.resume(self.a, campaign)


class PaceTests(CampaignCase):
    def test_emails_per_hour(self):
        self.people(30)
        campaign = self.campaign(per_hour=600)
        self.approve(campaign)
        self.assertIn(self.work(), ([60], [61]))  # ten a minute
        self.assertEqual(len(self.post.sent), 10)
        for minutes in (4, 8, 12):
            self.jobs = []
            self.after(minutes=minutes)
        self.assertEqual(self.states(campaign), {"sent": 30})

    def test_the_server_limit_is_shared(self):
        SendingServer.objects.update(per_hour=300)
        self.people(10)
        for _ in range(2):
            self.approve(self.campaign())
        self.assertEqual(len(self.work()), 2)
        self.assertEqual(len(self.post.sent), 5)

    def test_warming_up(self):
        SendingServer.objects.update(warm_up=True)
        self.things["domain"].refresh_from_db()
        domain = self.things["domain"]
        domain.server.warm_up = True
        self.people(12)
        campaign = self.campaign()
        with mock.patch("apps.sending.warmup.STEPS", (5, 8)):
            self.approve(campaign)
            self.assertTrue(self.work())
            self.assertEqual(len(self.post.sent), 5)
            campaign.refresh_from_db()
            self.assertIn("goes on tomorrow", campaign.note)
            DailyEmails.objects.update(day=timezone.localdate() - timedelta(days=1))
            self.assertEqual(left_today(domain), 8)
            self.after(minutes=10)
            self.assertEqual(self.states(campaign), {"sent": 12})
            DailyEmails.objects.create(domain=domain, day=timezone.localdate() - timedelta(days=2),
                                       count=1)  # fmt: skip
            self.assertIsNone(left_today(domain))


class LimitTests(CampaignCase):
    package = {"emails": 10, "contacts": 100}

    def test_monthly_allowance(self):
        self.people(12)
        campaign = self.campaign()
        with self.assertRaisesMessage(services.CampaignError, "you have 10 emails left"):
            self.approve(campaign)
        Contact.objects.filter(email__gte="p0008").delete()
        first, second = campaign, self.campaign()
        self.approve(first)
        self.approve(second)  # fits when approved, no longer when it starts
        self.work()
        self.assertEqual(len(self.post.sent), 10)
        self.assertEqual(used(self.a, "emails"), 10)
        second.refresh_from_db()
        self.assertEqual(second.status, "paused")
        self.assertIn("all emails of this month", second.note)


class PageTests(CampaignCase):
    def url(self, campaign, name=""):
        return f"/app/campaigns/{campaign.pk}/{name}"

    def test_from_form_to_sent(self):
        self.people(3)
        group = ContactList.objects.create(name="News")
        ListMember.objects.create(group=group, contact=Contact.objects.first())
        design = self.design(new_block("text", text="<p>Hi</p>"))
        form = {"name": "Eid", "email": design.pk, "sender": self.things["sender"].pk,
                "who": "some"}  # fmt: skip
        self.assertContains(self.client.post("/app/campaigns/new/", form), "Choose at least one")
        self.client.post("/app/campaigns/new/", {**form, "lists": [group.pk]})
        campaign = Campaign.objects.get()
        page = self.client.get(self.url(campaign))
        self.assertContains(page, "Ready to send to 1 person")
        self.assertContains(page, "only work here")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url(campaign, "send/"))
        self.work()
        page = self.client.get(self.url(campaign))
        self.assertContains(page, "Results")
        self.assertEqual(self.client.get(self.url(campaign) + "?progress=1").json()["percent"], 100)
        rows = self.client.get("/app/campaigns/?draw=1").json()["data"]
        self.assertIn("1 of 1", rows[0])
        rows = self.client.get(self.url(campaign, "people/") + "?draw=1&status=sent").json()
        self.assertEqual(rows["recordsTotal"], 1)
        self.assertContains(self.client.get(self.url(campaign, "show/")), ">Hi</p>")
        self.client.post(self.url(campaign, "delete/"))
        self.client.post(self.url(campaign, "send/"))
        self.assertEqual((Campaign.objects.count(), len(self.post.sent)), (1, 1))
        self.client.post(self.url(campaign, "copy/"))
        self.assertEqual(Campaign.objects.first().audience["lists"], [group.pk])

    def test_schedule_and_calendar(self):
        self.people(1)
        campaign = self.campaign()
        past = {"send_at": "2020-01-01T10:00"}
        page = self.client.post(self.url(campaign, "schedule/"), past, follow=True)
        self.assertContains(page, "Choose a time in the future")
        at = timezone.localtime() + timedelta(days=2)
        self.client.post(self.url(campaign, "schedule/"), {"send_at": f"{at:%Y-%m-%dT%H:%M}"})
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, "scheduled")
        span = f"?start={at.date() - timedelta(days=5)}&end={at.date() + timedelta(days=5)}"
        event = self.client.get(f"/app/campaigns/calendar/{span}").json()[0]
        self.assertTrue(event["start"].startswith(f"{at:%Y-%m-%dT%H:%M}"))
        self.client.post(self.url(campaign, "unschedule/"))
        self.after(days=3)
        self.assertEqual(self.post.sent, [])

    def test_pause_resume_stop(self):
        self.people(120)
        campaign = self.campaign()
        self.approve(campaign)
        self.client.post(self.url(campaign, "pause/"))
        self.work()
        self.assertEqual((campaign.refresh_from_db(), campaign.status), (None, "paused"))
        self.assertEqual(self.post.sent, [])
        self.client.post(self.url(campaign, "resume/"))
        self.work()
        self.assertEqual(len(self.post.sent), 120)
        page = self.client.post(self.url(campaign, "stop/"), follow=True)
        self.assertContains(page, "finished already")

    def test_what_is_missing_is_listed(self):
        campaign = self.campaign(new_block("button", button="Go"))
        stops = " ".join(services.review(self.a, campaign)["stops"])
        for part in ("“Go” has no link", "Nobody would get this"):
            self.assertIn(part, stops)
        self.client.post(self.url(campaign, "send/"))
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, "draft")

    def test_editors_prepare_but_cannot_send(self):
        self.people(1)
        campaign = self.campaign()
        editor = User.objects.create_user("e@a.test", "pw", company=self.a, role="editor")
        self.client.force_login(editor)
        self.assertContains(self.client.get(self.url(campaign)), "A manager or the owner can send")
        self.assertEqual(self.client.post(self.url(campaign, "send/")).status_code, 403)

    def test_other_companies_are_out_of_reach(self):
        b = make_company("B", "b")
        with company_context(b):
            theirs = Campaign.objects.create(name="Secret", everyone=True)
        for name in ("", "show/", "people/", "edit/"):
            self.assertEqual(self.client.get(self.url(theirs, name)).status_code, 404)
        self.assertEqual(self.client.post(self.url(theirs, "send/")).status_code, 404)
