import io
from datetime import timedelta
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from openpyxl import Workbook

from apps.accounts.models import User
from apps.campaigns import compose, services
from apps.campaigns.compose_form import WAYS
from apps.campaigns.models import Campaign, Recipient
from apps.contacts.models import Contact, ContactList, ListMember, Suppression
from apps.contacts.services import block
from apps.sending.models import Message
from apps.templates_lib.blocks import new_block
from apps.templates_lib.models import EmailTemplate
from tests.test_campaigns import CampaignCase

URL = "/app/send/"


def sheet(*rows):
    book, out = Workbook(), io.BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(out)
    return SimpleUploadedFile("people.xlsx", out.getvalue())


class ComposeCase(CampaignCase):
    def body(self, **values):
        return {
            "way": "typed",
            "sender": self.things["sender"].pk,
            "emails": "a@x.test\nb@x.test",
            "look": "designed",
            "subject": "Notice",
            "content": "<p>We are closed on Friday.</p>",
            "address": "Road 1, Dhaka",
            "when": "now",
            "agree": "on",
        } | values

    def send(self, url=URL, **values):
        with self.captureOnCommitCallbacks(execute=True):
            answer = self.client.post(url, self.body(**values))
        self.work()
        return answer

    def errors(self, **values):
        answer = self.send(**values)
        self.assertEqual(answer.status_code, 200)
        self.assertFalse(Campaign.objects.exists())
        self.assertFalse(EmailTemplate.objects.filter(is_quick=True).exists())
        self.assertEqual(self.post.sent, [])
        return answer.context["form"].errors


class TypedTests(ComposeCase):
    def test_typed_addresses_get_it_at_once(self):
        block(["blocked@x.test"])
        text = "A@x.test, a@x.test\r\n\r\nKarim Uddin <k@x.test>; blocked@x.test"
        answer = self.send(emails=text, content="<p>Hi {{first_name|friend}}</p>")
        campaign = Campaign.objects.get()
        self.assertRedirects(answer, f"/app/campaigns/{campaign.pk}/")
        self.assertEqual(self.post.people, ["a@x.test", "k@x.test"])
        raw = dict(self.post.sent)
        self.assertIn(b"Hi friend", raw["a@x.test"])
        self.assertIn(b"Hi Karim Uddin", raw["k@x.test"])
        self.assertIn(b"List-Unsubscribe", raw["a@x.test"])
        self.assertFalse(Contact.objects.exists(), "nobody is added to the contacts")
        page = self.client.get(f"/app/campaigns/{campaign.pk}/")
        self.assertContains(page, "The addresses you gave")
        campaign.refresh_from_db()
        self.assertEqual((campaign.status, campaign.total), ("sent", 2))
        self.assertNotContains(self.client.get("/app/emails/"), campaign.name)

    def test_the_page_shows_how_it_works(self):
        page = self.client.get(URL)
        self.assertContains(page, "data-guide-open")
        self.assertContains(page, "How to send an email")
        for way in WAYS:
            self.assertContains(page, f'data-way="{way}"', count=1)
        self.assertContains(page, 'data-go="', count=8 * len(WAYS))
        self.assertContains(page, "js/guide.js")

    def test_left_out_people_are_told(self):
        block(["blocked@x.test"])
        answer = self.client.post(URL, self.body(emails="a@x.test\nA@x.test\nblocked@x.test"))
        page = self.client.get(answer["Location"])
        self.assertContains(page, "Left out: 1 repeated, 1 blocked or unsubscribed.")

    def test_a_known_contact_keeps_its_details(self):
        Contact.objects.create(email="a@x.test", first_name="Nadia")
        self.send(emails="a@x.test", content="<p>Hi {{first_name}}</p>")
        self.assertIn(b"Hi Nadia", self.post.sent[0][1])
        Contact.objects.all().delete()
        recipient = Recipient.objects.get()
        self.assertEqual(recipient.details(self.a, [])["first_name"], "")

    def test_what_is_missing_is_said_and_nothing_is_left(self):
        for values, name in (
            ({"emails": ""}, "emails"),
            ({"emails": "a@x.test\nwrong"}, "emails"),
            ({"sender": ""}, "sender"),
            ({"subject": ""}, "subject"),
            ({"content": "<p><br></p>"}, "content"),
            ({"address": ""}, "address"),
            ({"agree": ""}, "agree"),
            ({"button": "Shop"}, "link"),
            ({"link": "javascript:alert(1)", "button": "x"}, "link"),
            ({"when": "later"}, "send_at"),
            ({"when": "later", "send_at": "2020-01-01T10:00"}, "send_at"),
            ({"way": "file"}, "file"),
            ({"way": "group"}, "groups"),
            ({"way": "employee"}, "staff"),
            ({"content": "<p>{{nope}}</p>"}, "__all__"),
        ):
            with self.subTest(values=values):
                self.assertIn(name, self.errors(**values))
        self.things["domain"].delete()
        self.assertIn("sender", self.errors())

    def test_the_text_comes_back_after_an_error(self):
        answer = self.send(subject="", content="<p>Long work</p><script>x</script>")
        self.assertContains(answer, "Long work")
        self.assertNotContains(answer, "<script>x")

    def test_the_page_can_send_the_form_itself(self):
        header = {"X-Requested-With": "fetch"}
        answer = self.client.post(URL, self.body(agree=""), headers=header)
        self.assertEqual((answer.status_code, list(answer.json()["errors"])), (400, ["agree"]))
        answer = self.client.post(URL, self.body(), headers=header)
        campaign = Campaign.objects.get()
        self.assertEqual(answer.json(), {"go": f"/app/campaigns/{campaign.pk}/"})

    def test_later(self):
        at = timezone.localtime() + timedelta(days=1)
        self.send(when="later", send_at=f"{at:%Y-%m-%dT%H:%M}")
        campaign = Campaign.objects.get()
        self.assertEqual((campaign.status, self.post.sent), ("scheduled", []))
        self.after(days=1, minutes=2)
        self.assertEqual(len(self.post.sent), 2)

    def test_a_scheduled_one_can_be_changed(self):
        at = timezone.localtime() + timedelta(days=1)
        self.send(when="later", send_at=f"{at:%Y-%m-%dT%H:%M}", button="Go", link="x.test")
        old = Campaign.objects.get()
        services.unschedule(old)
        answer = self.client.get(f"/app/campaigns/{old.pk}/edit/")
        self.assertRedirects(answer, f"{URL}?again={old.pk}")
        page = self.client.get(answer["Location"])
        self.assertContains(page, "The same 2 people")
        form = page.context["form"]
        self.assertEqual(form["content"].value(), "<p>We are closed on Friday.</p>")
        self.assertEqual((form["button"].value(), form["link"].value()), ("Go", "https://x.test"))
        self.send(f"{URL}?again={old.pk}", emails="c@x.test", agree="")
        self.assertEqual(self.post.people, ["a@x.test", "b@x.test", "c@x.test"])
        self.assertFalse(Campaign.objects.filter(pk=old.pk).exists())

    def test_unsubscribing_works_without_a_contact(self):
        self.send(emails="a@x.test")
        from apps.campaigns.links import code_for

        self.client.post(f"/u/{code_for(Recipient.objects.get())}/")
        self.assertTrue(Suppression.objects.filter(email="a@x.test").exists())
        self.assertIn("__all__", self.send(emails="a@x.test").context["form"].errors)
        self.assertEqual(len(self.post.sent), 1)

    def test_only_those_who_may_send(self):
        self.client.force_login(
            User.objects.create_user("e@a.test", "pw", company=self.a, role="editor")
        )
        self.assertEqual(self.client.get(URL).status_code, 403)


class FileTests(ComposeCase):
    rows = (
        ["Customer", "Email", "Due", "বকেয়া মাস", "Email"],
        ["Nadia", "n@x.test", 500, "মে", "other@x.test"],
        ["Rahim", "r@x.test", 750.5, "জুন", ""],
        ["", "wrong", 1, "", ""],
    )

    def test_the_page_learns_the_columns(self):
        found = self.client.post("/app/send/columns/", {"file": sheet(*self.rows)}).json()
        self.assertEqual((found["email"], found["rows"]), (1, 3))
        keys = [c["key"] for c in found["columns"]]
        self.assertEqual(keys, ["customer", "", "due", "column_4", "email_5"])
        found = self.client.post(
            "/app/send/columns/", {"file": sheet(["who", "where"], ["Eva", "e@x.test"])}
        ).json()
        self.assertEqual(found["email"], 1, "found by what is in it")
        bad = SimpleUploadedFile("x.csv", b"\x00\x01")
        self.assertEqual(self.client.post("/app/send/columns/", {"file": bad}).status_code, 400)

    def test_everyone_gets_their_own_text(self):
        self.send(
            way="dynamic", file=sheet(*self.rows), column=1, subject="{{customer}}, a reminder",
            content="<p>You owe {{due}} Tk for {{column_4}}</p>",
        )  # fmt: skip
        self.assertEqual(self.post.people, ["n@x.test", "r@x.test"])
        import email
        import email.policy

        raw = dict(self.post.sent)["r@x.test"]
        found = email.message_from_bytes(raw, policy=email.policy.default)
        self.assertEqual(found["Subject"], "Rahim, a reminder")
        self.assertIn("You owe 750.5 Tk for জুন", found.get_body(("html",)).get_content())
        page = self.client.get(f"/app/campaigns/{Campaign.objects.get().pk}/")
        self.assertContains(page, "Nadia, a reminder")

    def test_values_from_a_file_are_not_html(self):
        rows = (["email", "note"], ["a@x.test", "<img src=x>"])
        self.send(way="dynamic", file=sheet(*rows), column=0, content="<p>{{note}}</p>")
        self.assertIn(b"&lt;img src=3Dx&gt;", self.post.sent[0][1].replace(b"=\r\n", b""))

    def test_a_plain_file(self):
        file = SimpleUploadedFile("x.csv", b"email\na@x.test\nb@x.test\n")
        self.send(way="file", file=file, column=0)
        self.assertEqual(self.post.people, ["a@x.test", "b@x.test"])

    def test_too_long_a_file(self):
        with mock.patch.object(compose, "MOST_IN_FILE", 2):
            self.assertIn("file", self.errors(way="file", file=sheet(*self.rows), column=1))


class OtherWaysTests(ComposeCase):
    def test_groups(self):
        self.people(3)
        group = ContactList.objects.create(name="Friends")
        for contact in Contact.objects.all()[:2]:
            ListMember.objects.create(group=group, contact=contact)
        self.assertContains(self.client.get(f"{URL}?group={group.pk}"), "Friends (2)")
        self.send(way="group", groups=[f"list:{group.pk}"], agree="")
        self.assertEqual(len(self.post.sent), 2)
        self.send(way="group", groups=["everyone"], agree="")
        self.assertEqual(len(self.post.sent), 5)

    def test_employees(self):
        self.manager.full_name = "Mina Khan"
        self.manager.save()
        self.send(way="employee", staff=[self.manager.pk], content="<p>{{first_name}}!</p>")
        self.assertEqual(self.post.people, ["m@a.test"])
        self.assertIn(b"Mina!", self.post.sent[0][1])

    def test_a_template(self):
        design = self.design(new_block("text", text="<p>From the template</p>"))
        self.assertContains(self.client.get(f"{URL}?template={design.pk}"), "Write my own instead")
        self.send(template=design.pk, content="", address="", subject="My own subject")
        self.assertIn(b"From the template", self.post.sent[0][1])
        self.assertIn(b"Subject: My own subject", self.post.sent[0][1])
        design.refresh_from_db()
        self.assertEqual(design.subject, "Hi {{first_name|friend}}")

    def test_preview_and_test(self):
        answer = self.client.post(URL, self.body(only="preview", emails="", look="plain"))
        self.assertIn("closed on Friday", answer.json()["html"])
        with mock.patch("apps.sending.mail.connect", self.post):
            answer = self.client.post(URL, self.body(only="test", emails=""))
        self.assertEqual(answer.json(), {"text": "Test sent to m@a.test."})
        self.assertEqual(self.post.people, ["m@a.test"])
        self.assertEqual(Message.objects.get().kind, "test")
        answer = self.client.post(URL, self.body(only="test", subject=""))
        self.assertIn("subject", answer.json()["errors"])
        self.assertFalse(Campaign.objects.exists())


class LimitTests(ComposeCase):
    package = {"emails": 1}

    def test_the_package_limit_holds(self):
        self.assertIn("__all__", self.errors())
        self.assertContains(self.client.get(URL), "You can send 1 more this month")
