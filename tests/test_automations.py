from datetime import datetime, timedelta
from unittest import mock

from django.utils import timezone

from apps.automations import services
from apps.automations.models import Automation, Journey, Step
from apps.automations.tasks import wake_automations
from apps.billing.services import set_end_date
from apps.campaigns.models import Campaign, Recipient
from apps.contacts.models import Contact, ContactList, CustomField, ListMember, Tag, TagMember
from apps.contacts.services import block, join
from apps.sending.models import MonthlyEmails
from apps.templates_lib.models import EmailTemplate
from tests.test_campaigns import CampaignCase

Trigger, State, Kind = Automation.Trigger, Journey.Status, Step.Kind


class AutomationCase(CampaignCase):
    def setUp(self):
        super().setUp()
        self.group = ContactList.objects.create(name="Newsletter")
        self.now = timezone.now()

    def make(self, recipe="welcome", on=True, **values):
        automation = services.make(self.a, recipe, self.manager)
        automation.sender = self.things["sender"]
        if automation.trigger == Trigger.LIST:
            automation.group = self.group
        for name, value in values.items():
            setattr(automation, name, value)
        automation.save()
        for email in EmailTemplate.objects.filter(step__automation=automation):
            for part in email.design["blocks"]:
                if part["type"] == "footer":
                    part["address"] = "Road 1, Dhaka"
                if part.get("button") and not part["link"]:
                    part["link"] = "https://shop.test/cart?id={{cart_id}}"
            email.save()
        if on:
            self.turn_on(automation)
        return automation

    def turn_on(self, automation):
        services.turn_on(self.a, automation, self.manager)
        Automation.objects.filter(pk=automation.pk).update(on_since=self.now, checked_at=self.now)

    def joins(self, name="nadia", **values):
        contact = Contact.objects.create(email=f"{name}@x.test", first_name=name.title(), **values)
        join(ListMember, [contact.pk], [self.group.pk])
        return contact

    def pass_time(self, **gap):
        """The timer rings after some time."""
        self.clock = getattr(self, "clock", self.now) + timedelta(**(gap or {"minutes": 1}))
        with mock.patch("django.utils.timezone.now", lambda: self.clock):
            with self.captureOnCommitCallbacks(execute=True):
                wake_automations()
            self.work()

    @property
    def subjects(self):
        import email
        import email.policy

        return [
            (to, email.message_from_bytes(raw, policy=email.policy.default)["Subject"])
            for to, raw in self.post.sent
        ]


class SeriesTests(AutomationCase):
    def test_a_new_contact_moves_through_a_series(self):
        automation = self.make()
        self.joins()
        self.pass_time()
        self.assertEqual(self.subjects, [("nadia@x.test", "Welcome to Craft, Nadia")])
        self.pass_time(days=1)
        self.assertEqual(len(self.post.sent), 1)
        self.pass_time(days=1, minutes=1)
        self.assertEqual(self.subjects[1][1], "Nadia, a few words about us")
        self.pass_time(days=3, minutes=1)
        self.assertEqual(self.subjects[2][1], "A small gift for your first order")
        self.assertEqual(Journey.objects.get().status, State.DONE)
        self.pass_time(days=30)
        self.assertEqual(len(self.post.sent), 3, "once is once")
        self.assertIn(b"List-Unsubscribe", self.post.sent[0][1])
        self.assertEqual(self.client.get(f"/app/automations/{automation.pk}/").status_code, 200)
        self.assertEqual(self.client.get("/app/automations/").context["rows"][0].done, 1)
        page = self.client.get("/app/campaigns/?draw=1&start=0&length=10")
        self.assertNotContains(page, "Welcome")

    def test_who_does_not_start(self):
        early = Contact.objects.create(email="early@x.test")
        join(ListMember, [early.pk], [self.group.pk])
        ListMember.objects.update(created_at=self.now - timedelta(minutes=1))
        self.make()
        imported = Contact.objects.create(email="imported@x.test")
        join(ListMember, [imported.pk], [self.group.pk], is_import=True)
        self.joins("blocked")
        block(["blocked@x.test"])
        Contact.objects.create(email="elsewhere@x.test")
        self.pass_time()
        self.assertEqual(self.post.sent, [])

    def test_imported_people_when_asked_for(self):
        self.make(with_imports=True)
        contact = Contact.objects.create(email="i@x.test")
        join(ListMember, [contact.pk], [self.group.pk], is_import=True)
        self.pass_time()
        self.assertEqual(len(self.post.sent), 1)

    def test_unsubscribing_ends_it(self):
        self.make()
        self.joins()
        self.pass_time()
        block(["nadia@x.test"], "unsubscribed")
        self.pass_time(days=3)
        self.assertEqual((len(self.post.sent), Journey.objects.get().status), (1, State.LEFT))

    def test_a_deleted_contact_gets_nothing_more(self):
        self.make()
        contact = self.joins()
        self.pass_time()
        contact.delete()
        self.pass_time(days=3)
        self.assertEqual(len(self.post.sent), 1)

    def test_two_timers_at_once_send_one_email(self):
        self.make()
        self.joins()
        for _ in range(2):
            with self.captureOnCommitCallbacks(execute=True):
                wake_automations()
        self.pass_time()
        self.assertEqual(len(self.post.sent), 1)

    def test_only_if_they_opened(self):
        automation = self.make(on=False)
        third = automation.steps.all()[2]
        Step.objects.filter(pk=third.pk).update(kind=Kind.ONLY, test="opened", email=None)
        self.turn_on(automation)
        self.joins("reader")
        self.joins("sleeper")
        self.pass_time()
        Recipient.objects.filter(email="reader@x.test").update(opened_at=self.now)
        self.pass_time(days=2, minutes=1)
        self.pass_time(days=3, minutes=1)
        self.assertEqual([to for to, _ in self.post.sent].count("reader@x.test"), 2)
        self.assertEqual([to for to, _ in self.post.sent].count("sleeper@x.test"), 1)

    def test_a_tag_starts_and_is_added(self):
        vip, seen = Tag.objects.create(name="VIP"), Tag.objects.create(name="Seen")
        automation = self.make(on=False, trigger=Trigger.TAG, tag=vip)
        Step.objects.create(automation=automation, place=0, kind=Kind.TAG, tag=seen)
        self.turn_on(automation)
        contact = Contact.objects.create(email="v@x.test")
        join(TagMember, [contact.pk], [vip.pk])
        self.pass_time()
        self.assertEqual(len(self.post.sent), 1)
        self.assertTrue(TagMember.objects.filter(group=seen, contact=contact).exists())

    def test_off_keeps_the_place(self):
        automation = self.make()
        self.joins()
        self.pass_time()
        services.turn_off(automation)
        self.joins("later")
        self.pass_time(days=5)
        self.assertEqual(len(self.post.sent), 1)
        automation.refresh_from_db()
        with mock.patch("django.utils.timezone.now", lambda: self.clock):
            services.turn_on(self.a, automation, self.manager)
        self.pass_time()
        self.assertEqual([to for to, _ in self.post.sent], ["nadia@x.test"] * 2)

    def test_removed_and_moved_steps(self):
        automation = self.make()
        self.joins()
        self.pass_time()
        services.turn_off(automation)
        steps = list(automation.steps.all())
        services.remove_step(steps[2])  # the email they were going to get
        services.move_step(steps[4], up=True)
        self.assertEqual(
            [s.kind for s in automation.steps.all()], ["email", "wait", "email", "wait"]
        )
        self.turn_on(Automation.objects.get())
        self.pass_time(days=3)
        self.pass_time(days=3)
        self.assertEqual(len(self.post.sent), 1, "the gift moved before their place")
        self.assertEqual(Journey.objects.get().status, State.DONE)

    def test_a_changed_email_goes_out_when_published(self):
        automation = self.make()
        email = automation.steps.first().email
        email.subject, email.revision = "New words", 2
        email.save()
        page = self.client.get(f"/app/automations/{automation.pk}/")
        self.assertContains(page, "People still get the old version")
        self.joins()
        self.pass_time()
        self.client.post(f"/app/automations/{automation.pk}/on/")
        self.joins("second")
        self.pass_time()
        self.assertEqual([s for _, s in self.subjects], ["Welcome to Craft, Nadia", "New words"])

    def test_stopping_everyone(self):
        automation = self.make()
        self.joins()
        self.pass_time()
        self.client.post(f"/app/automations/{automation.pk}/clear/")
        self.pass_time(days=5)
        self.assertEqual(len(self.post.sent), 1)
        self.client.post(f"/app/automations/{automation.pk}/delete/")
        self.assertFalse(Automation.objects.exists() or Step.objects.exists())
        self.assertFalse(EmailTemplate.objects.filter(is_quick=True).exists())
        self.assertEqual(Recipient.objects.filter(status="sent").count(), 1, "the record stays")

    def test_an_ended_package_stops_it(self):
        self.make()
        self.joins()
        set_end_date(self.a, ends_on=timezone.localdate() - timedelta(days=30), is_trial=False)
        self.pass_time()
        self.assertEqual(self.post.sent, [])


class YearlyTests(AutomationCase):
    def setUp(self):
        super().setUp()
        self.field = CustomField.objects.create(label="Birthday", key="birthday", kind="date")
        self.now = timezone.make_aware(datetime(2027, 2, 27, 12))

    def test_birthdays_come_every_year(self):
        self.make("birthday", field=self.field)
        for name, day in (("leap", "1992-02-29"), ("feb", "1990-02-28"), ("march", "1990-03-01")):
            Contact.objects.create(email=f"{name}@x.test", data={"birthday": day})
        self.pass_time(hours=20)  # 8 in the morning
        self.assertEqual(self.post.sent, [])
        self.pass_time(hours=2)
        self.assertEqual(self.post.people, ["feb@x.test", "leap@x.test"])
        self.pass_time(hours=5)
        self.assertEqual(len(self.post.sent), 2)
        self.pass_time(days=1)
        self.assertEqual(len(self.post.sent), 3)
        self.clock = timezone.make_aware(datetime(2028, 2, 28, 8))
        Automation.objects.update(checked_at=self.clock)
        self.pass_time(hours=2)
        self.assertEqual(len(self.post.sent), 4, "2028 has a real 29 February")
        self.pass_time(days=1)
        self.assertEqual(self.post.people.count("leap@x.test"), 2)

    def test_a_missed_day_is_caught_up(self):
        self.make("birthday", field=self.field)
        Contact.objects.create(email="b@x.test", data={"birthday": "1990-02-28"})
        self.pass_time(days=2)
        self.assertEqual(len(self.post.sent), 1)


class ShopTests(AutomationCase):
    def tell(self, event, email="nadia@x.test", **details):
        contact, _ = Contact.objects.get_or_create(email=email)
        with mock.patch("django.utils.timezone.now", lambda: getattr(self, "clock", self.now)):
            return services.record(contact, event, details)

    def test_a_cart_left_behind(self):
        self.make("cart")
        self.tell("cart_updated", cart_total="500 Tk", cart_items="One pen", other="x")
        self.pass_time(minutes=50)
        self.tell("cart_updated", cart_total="900 Tk", cart_items="Two pens", cart_id="A 1")
        self.pass_time(minutes=50)
        self.assertEqual(self.post.sent, [], "the hour starts again")
        self.pass_time(minutes=15)
        raw = self.post.sent[0][1].replace(b"=\r\n", b"")
        self.assertIn(b"Two pens, 900 Tk", raw)
        self.assertEqual(
            Campaign.objects.filter(is_auto=True).first().links,
            ["https://shop.test/cart?id={{@cart_id}}"],
        )
        self.tell("order_placed")
        self.pass_time(days=3)
        self.assertEqual((len(self.post.sent), Journey.objects.get().status), (1, State.DONE))
        self.assertEqual(self.tell("cart_updated"), 1)
        self.assertEqual(Journey.objects.count(), 2, "another cart, days later")

    def test_an_order_in_time_means_no_email(self):
        self.make("cart")
        self.tell("cart_updated")
        self.pass_time(minutes=30)
        self.tell("order_placed")
        self.pass_time(days=3)
        self.assertEqual(self.post.sent, [])
        self.assertEqual(self.tell("nothing_known"), 0)

    def test_own_events(self):
        automation = self.make(
            on=False, trigger=Trigger.EVENT, event="course_finished", columns=["course"]
        )
        email = automation.steps.first().email
        email.subject = "You finished {{course}}"
        email.save()
        self.turn_on(automation)
        self.tell("course_finished", course="Django")
        self.pass_time()
        self.assertEqual(self.subjects[0][1], "You finished Django")


class PageTests(AutomationCase):
    package = {"automations": 1, "ab_testing": True}

    def test_making_one_by_hand(self):
        page = self.client.post("/app/automations/add/", {"recipe": "blank"})
        automation = Automation.objects.get()
        base = f"/app/automations/{automation.pk}/"
        self.assertRedirects(page, f"{base}settings/")
        wrong = self.client.post(f"{base}settings/", {"name": "x", "trigger": "list"})
        self.assertIn("group", wrong.context["form"].errors)
        self.client.post(
            f"{base}settings/",
            {"name": "Mine", "trigger": "event", "event": "bought", "details": "Item, size",
             "sender": self.things["sender"].pk, "days_before": 0, "at_hour": 9},
        )  # fmt: skip
        self.assertContains(self.client.get(base), "Add at least one email.")
        answer = self.client.post(f"{base}add/email/", {"start": "plain"})
        email = Step.objects.get().email
        self.assertRedirects(answer, f"/app/emails/{email.pk}/", fetch_redirect_response=False)
        self.assertEqual(email.columns, ["item", "size"])
        self.assertContains(self.client.get(answer["Location"]), "size")
        self.client.post(f"{base}add/wait/", {"number": 3, "unit": 60})
        self.client.post(f"{base}add/only/", {"test": "clicked"})
        page = self.client.get(base)
        self.assertContains(page, "Wait 3 hours")
        self.assertContains(page, "Go on only if they clicked in the last email")
        self.client.post("/app/automations/add/", {"recipe": "blank"})
        self.assertEqual(Automation.objects.count(), 1, "the package allows one")

    def test_not_ready_cannot_be_turned_on(self):
        automation = self.make(on=False)
        Automation.objects.update(group=None)
        page = self.client.post(f"/app/automations/{automation.pk}/on/", follow=True)
        self.assertContains(page, "Choose which group starts it.")
        self.assertFalse(Automation.objects.get().is_on)

    def test_nothing_changes_while_it_is_on(self):
        automation = self.make()
        step = automation.steps.first()
        self.client.post(f"/app/automations/steps/{step.pk}/delete/")
        self.client.post(f"/app/automations/{automation.pk}/settings/", {"name": "x"})
        self.assertEqual(automation.steps.count(), 5)

    def test_the_emails_of_an_automation_are_not_steered_as_campaigns(self):
        self.make()
        campaign = Campaign.objects.filter(is_auto=True).first()
        self.assertEqual(self.client.get(f"/app/campaigns/{campaign.pk}/").status_code, 200)
        self.assertEqual(self.client.post(f"/app/campaigns/{campaign.pk}/stop/").status_code, 404)


class QuotaTests(AutomationCase):
    package = {"emails": 1, "automations": None}

    def test_it_carries_on_next_month(self):
        self.make()
        self.joins("one")
        self.pass_time()
        self.joins("two")
        self.pass_time()
        self.assertEqual(len(self.post.sent), 1)
        MonthlyEmails.objects.all().delete()
        self.pass_time(minutes=30)
        self.assertEqual(len(self.post.sent), 1)
        self.pass_time(hours=1)
        self.assertEqual(len(self.post.sent), 2)


class VersionTests(AutomationCase):
    """A/B tests of campaigns."""

    package = {"ab_testing": True}

    def start(self, people=20, **values):
        self.people(people)
        campaign = self.campaign(**{"test_percent": 20, "subject_b": "Version B", **values})
        with self.captureOnCommitCallbacks(execute=True):
            services.campaigns.approve(self.a, campaign, self.manager)
        self.work()
        campaign.refresh_from_db()
        return campaign

    def test_the_better_version_goes_to_the_rest(self):
        campaign = self.start()
        self.assertEqual(len(self.post.sent), 4)
        self.assertEqual(sum(s == "Version B" for _, s in self.subjects), 2)
        self.assertEqual((campaign.status, campaign.winner), ("sending", ""))
        self.assertIn("The test is running", campaign.note)
        campaign.recipients.filter(variant="b").update(opened_at=timezone.now())
        self.after(hours=5)
        campaign.refresh_from_db()
        self.assertEqual((campaign.status, campaign.winner), ("sent", "b"))
        self.assertEqual(len(set(self.post.people)), 20)
        self.assertEqual(len(self.post.sent), 20)
        self.assertEqual(sum(s == "Version B" for _, s in self.subjects), 18)
        page = self.client.get(f"/app/campaigns/{campaign.pk}/")
        self.assertContains(page, "Version B won")

    def test_half_and_half(self):
        campaign = self.start(people=11, test_percent=100)
        self.assertEqual((campaign.status, len(self.post.sent)), ("sent", 11))
        self.assertEqual(sum(s == "Version B" for _, s in self.subjects), 5)

    def test_one_person_is_no_problem(self):
        self.assertEqual(self.start(people=1).status, "sent")

    def test_the_form(self):
        self.people(3)
        values = {"name": "T", "email": self.design().pk, "sender": self.things["sender"].pk,
                  "who": "everyone", "track": "on", "subject_b": "Other", "test_percent": 50,
                  "test_by": "clicked", "test_hours": 2}  # fmt: skip
        page = self.client.post("/app/campaigns/new/", values)
        self.assertEqual(page.status_code, 302, page.context and page.context["form"].errors)
        campaign = Campaign.objects.get(name="T")
        self.assertEqual((campaign.test_percent, campaign.test_by), (50, "clicked"))
        page = self.client.post("/app/campaigns/new/", {**values, "track": ""})
        self.assertIn("track", page.context["form"].errors)


class NoVersionTests(AutomationCase):
    package = {"ab_testing": False}

    def test_the_package_decides(self):
        self.assertNotContains(self.client.get("/app/send/"), "A/B test")
        self.people(3)
        campaign = self.campaign(test_percent=20, subject_b="B")
        with self.assertRaisesMessage(services.campaigns.CampaignError, "does not include A/B"):
            services.campaigns.approve(self.a, campaign, self.manager)
