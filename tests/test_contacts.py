from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.contacts import segments
from apps.contacts.models import (
    Contact,
    ContactList,
    CustomField,
    ListMember,
    Segment,
    Suppression,
    Tag,
)
from apps.contacts.services import add_field, block, join
from apps.contacts.values import parse_value
from apps.core.tenancy import company_context
from tests.helpers import make_company

User = get_user_model()


class ContactsCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = make_company("A", "a", contacts=50)
        cls.b = make_company("B", "b")
        cls.manager = User.objects.create_user("m@a.test", "pw", company=cls.a, role="manager")
        with company_context(cls.b):
            cls.their_contact = Contact.objects.create(email="same@x.test", first_name="Theirs")
            cls.their_list = ContactList.objects.create(name="Their list")
            join(ListMember, [cls.their_contact.pk], [cls.their_list.pk])

    def setUp(self):
        self.client.force_login(self.manager)
        context = company_context(self.a)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def table(self, name, **params):
        return self.client.get(f"/app/{name}/", {"draw": 1, "length": 100, **params}).json()

    def emails(self, **params):
        return sorted(
            row[1].split(">")[1].split("<")[0] for row in self.table("contacts", **params)["data"]
        )


class ContactTests(ContactsCase):
    def test_add_edit_and_find(self):
        vip, news = Tag.objects.create(name="VIP"), ContactList.objects.create(name="News")
        add_field("Birthday", "date")
        form = {"email": " Same@X.test ", "first_name": "Nadia", "lists": [news.pk],
                "tags": [vip.pk], "data_birthday": "1995-03-07"}  # fmt: skip
        self.assertRedirects(self.client.post("/app/contacts/add/", form), "/app/contacts/")
        contact = Contact.objects.get()
        self.assertEqual((contact.email, contact.data), ("same@x.test", {"birthday": "1995-03-07"}))
        self.assertEqual(self.emails(**{"search[value]": "nadia"}), ["same@x.test"])
        self.assertEqual(self.emails(list=news.pk, tag=vip.pk), ["same@x.test"])

        url = f"/app/contacts/{contact.pk}/"
        self.assertContains(self.client.get(url), "1995-03-07")
        self.client.post(url, {"email": "same@x.test", "tags": [vip.pk], "data_birthday": ""})
        contact.refresh_from_db()
        self.assertEqual(contact.data, {})
        self.assertEqual(self.emails(list=news.pk), [])
        self.assertEqual(self.emails(tag=vip.pk), ["same@x.test"])

    def test_same_email_and_bad_values_are_refused(self):
        Contact.objects.create(email="x@x.test")
        add_field("Age", "number")
        page = self.client.post("/app/contacts/add/", {"email": "X@x.test", "data_age": "old"})
        self.assertContains(page, "already have a contact")
        self.assertContains(page, "is not a number")

    def test_contact_limit(self):
        Contact.objects.bulk_create([Contact(email=f"{n}@x.test") for n in range(50)])
        page = self.client.post("/app/contacts/add/", {"email": "new@x.test"})
        self.assertContains(page, "Your package allows 50 contacts")
        self.assertEqual(Contact.objects.count(), 50)

    def test_other_companies_are_out_of_reach(self):
        contact, group = self.their_contact.pk, self.their_list.pk
        self.assertEqual(self.client.get(f"/app/contacts/{contact}/").status_code, 404)
        self.assertEqual(self.client.post(f"/app/contacts/{contact}/delete/").status_code, 404)
        self.assertEqual(self.client.get(f"/app/lists/{group}/").status_code, 404)
        self.assertEqual(self.emails(list=group), [])
        self.client.post("/app/contacts/bulk/", {"ids": [contact], "action": "delete"})
        mine = Contact.objects.create(email="m@x.test")
        response = self.client.post(
            "/app/contacts/bulk/", {"ids": [mine.pk], "action": f"list:{group}"}
        )
        self.assertEqual(response.status_code, 404)
        page = self.client.post("/app/contacts/add/", {"email": "z@x.test", "lists": [group]})
        self.assertContains(page, "not one of the available choices")
        self.assertNotIn("Theirs", self.client.get("/app/contacts/export/").content.decode())
        with company_context(self.b):
            self.assertEqual(Contact.objects.count(), 1)

    def test_bulk_actions(self):
        people = [Contact.objects.create(email=f"{n}@x.test") for n in range(3)]
        ids = [p.pk for p in people]
        tag = Tag.objects.create(name="VIP")
        send = lambda **data: self.client.post("/app/contacts/bulk/", data)  # noqa: E731
        send(ids=ids[:2], action=f"tag:{tag.pk}")
        send(ids=ids[:2], action=f"tag:{tag.pk}")
        self.assertEqual(self.emails(tag=tag.pk), ["0@x.test", "1@x.test"])
        send(ids=ids[:1], action="block")
        self.assertEqual(self.emails(status="blocked"), ["0@x.test"])
        self.assertEqual(self.emails(status="ok"), ["1@x.test", "2@x.test"])
        send(ids=[*ids[1:], "junk", "9" * 40], action="delete")
        self.assertEqual(self.emails(), ["0@x.test"])

    def test_export_is_filtered_and_safe_for_excel(self):
        Contact.objects.create(email="a@x.test", first_name="=1+1", phone="+8801")
        Contact.objects.create(email="b@x.test")
        block(["b@x.test"])
        text = self.client.get("/app/contacts/export/?status=ok").content.decode("utf-8-sig")
        self.assertIn("a@x.test,'=1+1,,'+8801,Can be emailed", text)
        self.assertNotIn("b@x.test", text)

    def test_names_are_escaped_in_the_table(self):
        contact = Contact.objects.create(email="a@x.test", first_name="<b>x</b>")
        tag = Tag.objects.create(name="<i>t</i>")
        self.client.post("/app/contacts/bulk/", {"ids": [contact.pk], "action": f"tag:{tag.pk}"})
        text = str(self.table("contacts")["data"])
        self.assertNotIn("<b>x", text)
        self.assertNotIn("<i>t", text)


class BlockedTests(ContactsCase):
    def test_a_blocked_person_stays_blocked(self):
        contact = Contact.objects.create(email="x@x.test")
        block(["X@x.test"], Suppression.Reason.UNSUBSCRIBED)
        block(["x@x.test"], Suppression.Reason.MANUAL)
        contact.delete()
        Contact.objects.create(email="x@x.test")
        self.assertEqual(Contact.objects.sendable().count(), 0)
        self.assertEqual(Suppression.objects.get().reason, "unsubscribed")

    def test_only_some_reasons_can_be_undone(self):
        for reason in Suppression.Reason.values:
            block([f"{reason}@x.test"], reason)
        for entry in Suppression.objects.all():
            self.client.post(f"/app/blocked/{entry.pk}/")
        left = set(Suppression.objects.values_list("reason", flat=True))
        self.assertEqual(left, {"unsubscribed", "complained"})

    def test_blocking_in_one_company_does_not_affect_another(self):
        block(["same@x.test"])
        with company_context(self.b):
            self.assertEqual(Contact.objects.sendable().count(), 1)

    def test_block_form(self):
        self.client.post("/app/blocked/add/", {"emails": "A@x.test, b@x.test\nc@x.test"})
        self.assertEqual(Suppression.objects.count(), 3)
        page = self.client.post("/app/blocked/add/", {"emails": "nope"})
        self.assertContains(page, "nope is not an email address")


class GroupAndFieldTests(ContactsCase):
    def test_names_are_unique_whatever_the_case(self):
        self.client.post("/app/tags/add/", {"name": "VIP"})
        self.assertContains(self.client.post("/app/tags/add/", {"name": "vip"}), "already have one")
        self.client.post("/app/lists/add/", {"name": "Their list"})
        self.assertEqual(ContactList.objects.count(), 1)

    def test_deleting_a_list_keeps_people(self):
        group = ContactList.objects.create(name="L")
        contact = Contact.objects.create(email="x@x.test")
        join(ListMember, [contact.pk], [group.pk])
        self.assertEqual(self.table("lists")["data"][0][1], "1")
        self.client.post(f"/app/lists/{group.pk}/delete/")
        self.assertEqual((ContactList.objects.count(), Contact.objects.count()), (0, 1))

    def test_field_keys(self):
        self.client.post("/app/fields/add/", {"label": "First name", "kind": "text"})
        self.client.post("/app/fields/add/", {"label": "শহর", "kind": "text"})
        first, bangla = CustomField.objects.all()
        self.assertEqual((first.key, bangla.key), ("first_name_2", "field"))
        self.client.post(f"/app/fields/{first.pk}/remove/")
        self.client.post("/app/fields/add/", {"label": "First name", "kind": "number"})
        self.assertEqual(CustomField.objects.last().key, "first_name_3")

    def test_values(self):
        cases = [
            ("number", "1,250", 1250),
            ("number", "1.5", 1.5),
            ("number", "", None),
            ("date", "07/03/1995", "1995-03-07"),
            ("date", "7 Mar 1995", "1995-03-07"),
            ("text", " x ", "x"),
            ("text", 17123.0, "17123"),
        ]
        for kind, raw, expected in cases:
            self.assertEqual(parse_value(kind, raw), expected)
        for kind, raw in (
            ("number", "NaN"),
            ("number", "1e999"),
            ("date", "31/02/2026"),
            ("date", "x"),
        ):
            with self.assertRaises(ValueError):
                parse_value(kind, raw)


class SegmentTests(ContactsCase):
    def setUp(self):
        super().setUp()
        add_field("City", "text")
        add_field("Spent", "number")
        add_field("Visit", "date")
        today = timezone.localdate()
        self.news = ContactList.objects.create(name="News")
        for name, phone, data in (
            ("ann", "017", {"city": "Dhaka", "spent": 500, "visit": today.isoformat()}),
            ("bob", "", {"city": "dhaka north", "spent": 9, "visit": "2020-01-01"}),
            ("cat", "", {"spent": 1000.5}),
            ("dan", "018", {}),
        ):
            Contact.objects.create(email=f"{name}@x.test", first_name=name, phone=phone, data=data)
        old = Contact.objects.get(first_name="dan")
        Contact.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=40))
        join(ListMember, [Contact.objects.get(first_name="ann").pk], [self.news.pk])

    def find(self, *rules, match_all=True):
        rules = [dict(zip(("field", "op", "value"), rule, strict=False)) for rule in rules]
        names = segments.people(rules, match_all).values_list("first_name", flat=True)
        return "".join(sorted(name[0] for name in names))

    def test_every_comparison(self):
        today = timezone.localdate()
        cases = [
            (("first_name", "is", "ANN"), "a"),
            (("first_name", "is_not", "ann"), "bcd"),
            (("email", "contains", "b@"), "b"),
            (("email", "not_contains", "b@"), "acd"),
            (("email", "starts", "c"), "c"),
            (("phone", "empty"), "bc"),
            (("phone", "filled"), "ad"),
            (("data.city", "is", "DHAKA"), "a"),
            (("data.city", "is_not", "dhaka"), "bcd"),
            (("data.city", "contains", "dhaka"), "ab"),
            (("data.city", "not_contains", "dhaka"), "cd"),
            (("data.city", "starts", "dhaka n"), "b"),
            (("data.city", "empty"), "cd"),
            (("data.city", "filled"), "ab"),
            (("data.spent", "is", "500"), "a"),
            (("data.spent", "above", "100"), "ac"),
            (("data.spent", "below", "100"), "b"),
            (("data.spent", "empty"), "d"),
            (("data.visit", "is", today.isoformat()), "a"),
            (("data.visit", "before", "2021-01-01"), "b"),
            (("data.visit", "after", "2021-01-01"), "a"),
            (("data.visit", "last_days", "1"), "a"),
            (("data.visit", "filled"), "ab"),
            (("created_at", "last_days", "30"), "abc"),
            (("created_at", "before", today.isoformat()), "d"),
            (("created_at", "after", (today - timedelta(days=1)).isoformat()), "abc"),
            (("list", "in", self.news.pk), "a"),
            (("list", "not_in", self.news.pk), "bcd"),
        ]
        for rule, expected in cases:
            with self.subTest(rule):
                self.assertEqual(self.find(rule), expected)
        tested = {(segments.fields()[rule[0]][1], rule[1]) for rule, _ in cases}
        known = {(kind, op) for kind, ops in segments.OPS.items() for op in ops}
        self.assertEqual(known - tested, {("number", "filled"), ("date", "empty")})

    def test_all_and_any(self):
        rules = (("phone", "filled"), ("data.city", "filled"))
        self.assertEqual(self.find(*rules), "a")
        self.assertEqual(self.find(*rules, match_all=False), "abd")

    def test_bad_rules_are_refused(self):
        ok = {"field": "email", "op": "is", "value": "x"}
        bad = [
            [], "x", None, [1], [ok] * 21,
            [{**ok, "field": "company"}], [{**ok, "field": "data.nope"}],
            [{**ok, "field": "email__regex"}], [{**ok, "op": "regex"}], [{**ok, "value": ""}],
            [{**ok, "value": {"a": 1}}],
            [{"field": "list", "op": "in", "value": self.their_list.pk}],
            [{"field": "data.spent", "op": "above", "value": "lots"}],
            [{"field": "created_at", "op": "last_days", "value": "0"}],
        ]  # fmt: skip
        for rules in bad:
            with self.subTest(rules), self.assertRaises(segments.RuleError):
                segments.clean_rules(rules)

    def test_pages(self):
        rules = '[{"field": "data.spent", "op": "above", "value": "100"}]'
        block(["ann@x.test"])
        data = self.client.get("/app/segments/count/", {"rules": rules}).json()
        self.assertEqual(data, {"count": 2, "sendable": 1})
        for text in ("", "{", "[]", "[[[["):
            response = self.client.get("/app/segments/count/", {"rules": text})
            self.assertEqual(response.status_code, 400)
        form = {"name": "Big", "match_all": "True", "rules": rules}
        self.assertRedirects(self.client.post("/app/segments/add/", form), "/app/segments/")
        segment = Segment.objects.get()
        self.assertEqual(self.emails(segment=segment.pk), ["ann@x.test", "cat@x.test"])
        CustomField.objects.filter(key="spent").update(is_removed=True)
        self.assertIn("Needs fixing", self.table("segments")["data"][0][1])
        self.assertEqual(self.emails(segment=segment.pk), [])
        self.assertEqual(self.client.get(f"/app/segments/{segment.pk}/").status_code, 200)
        broken = {"name": "X", "match_all": "True", "rules": '[{"field": "email", "op": "is"}]'}
        self.assertContains(self.client.post("/app/segments/add/", broken), "fill in a value")
