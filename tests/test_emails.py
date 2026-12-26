import json
import re
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from apps.branding.models import Branding
from apps.contacts.models import Contact, Segment
from apps.contacts.services import active_fields, add_field
from apps.core.tenancy import company_context
from apps.sending import mail
from apps.templates_lib import details
from apps.templates_lib.blocks import BLOCKS, Cleaner, clean_link, clean_text, new_block
from apps.templates_lib.models import EmailKind, EmailTemplate, Picture, SavedBlock
from apps.templates_lib.pictures import countdown_png
from apps.templates_lib.services import Draft
from apps.templates_lib.starters import starter
from tests.helpers import make_company, make_sending

User = get_user_model()


def image_file(size=(1600, 900), mode="RGB", kind="JPEG", exif=None):
    output = BytesIO()
    Image.new(mode, size, "#336699").save(output, kind, **({"exif": exif} if exif else {}))
    return SimpleUploadedFile("photo.jpg", output.getvalue())


class EmailCase(TestCase):
    def setUp(self):
        self.a = make_company("Craft & Co", "a")
        self.editor = User.objects.create_user("e@a.test", "pw", company=self.a, role="editor")
        self.client.force_login(self.editor)
        context = company_context(self.a)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def draft(self, *blocks, subject="Hi", **settings):
        return Draft(self.a, {"settings": settings, "blocks": list(blocks)}, subject, "")

    def show(self, *blocks, values=None, segments=None, **settings):
        values = values or details.sample_values(self.a)
        return self.draft(*blocks, **settings).compile().fill(values, segments)

    def post(self, name, data, status=200):
        response = self.client.post(
            f"/app/emails/{name}/", json.dumps(data), content_type="application/json"
        )
        self.assertEqual(response.status_code, status, response.content[:300])
        return response.json() if status != 404 else None


class SafetyTests(EmailCase):
    def test_nothing_harmful_gets_through(self):
        bad = '<script>alert(1)</script><img src=x onerror=alert(1)><a href="javascript:x">a</a>'
        bad += '<p onclick="x" style="position:fixed">ok</p><iframe src="//x"></iframe>'
        for kind, block in BLOCKS.items():
            values = {}
            for spec in block.fields:
                if spec.kind == "items":
                    values[spec.name] = [{f.name: bad for f in spec.fields}]
                else:
                    values[spec.name] = bad
            html = self.show({"type": kind, "id": "abcdef", **values}, accent=bad, back=bad)[1]
            for word in ("<script", "<iframe", 'href="javascript'):
                self.assertNotIn(word, html, kind)
            self.assertNotRegex(html, r"<[^>]*position:fixed", kind)
            self.assertNotRegex(html, r"<[^>]+\son\w+=", kind)

    def test_links(self):
        for given, expected in (
            ("shop.com/a", "https://shop.com/a"),
            ("https://x.com/?e={{email}}", "https://x.com/?e={{email}}"),
            ("mailto:a@b.com", "mailto:a@b.com"),
            ("tel:+880 17", "tel:+880 17"),
            ("javascript:alert(1)", ""),
            ("data:text/html,x", ""),
            ("{{phone}}", ""),
            ("//evil.com", ""),
            ("https://", ""),
        ):
            self.assertEqual(clean_link(given), expected, given)
        self.assertNotIn("javascript", clean_text('<a href=" jAvascript:x">a</a>'))

    def test_personal_details_are_escaped_everywhere(self):
        person = {"first_name": '<b>"A"&{{email}}', "email": "a+b@x.com"}
        block = new_block(
            "hero",
            title="Hi {{first_name}}",
            text='<p>{{ first_name | you }} <a href="https://x.com/?e={{email}}&amp;n=1">go</a></p>',
            button="Go",
            link="https://x.com/{{first_name}}?e={{email|none}}",
        )
        subject, html, text = self.show(block, values=person, subject="Dear {{first_name}}")
        self.assertIn("Hi &lt;b&gt;&quot;A&quot;&amp;{{email}}", html)
        self.assertIn("https://x.com/?e=a%2Bb%40x.com&amp;n=1", html)
        self.assertIn("https://x.com/%3Cb%3E%22A%22%26%7B%7Bemail%7D%7D?e=a%2Bb%40x.com", html)
        self.assertEqual(subject, 'Dear <b>"A"&{{email}}')
        self.assertIn('Hi <b>"A"', text)
        self.assertIn("Go: https://x.com/%3Cb%3E%22A%22%26%7B%7Bemail%7D%7D?e=a%2Bb%40x.com", text)

    def test_fallbacks(self):
        block = new_block("text", text="<p>Hi {{first_name|dear &amp; friend}}{{phone}}.</p>")
        html, text = self.show(block, values={"first_name": ""})[1:]
        self.assertIn("Hi dear &amp; friend.", html)
        self.assertIn("Hi dear & friend.", text)

    def test_pictures_and_segments_of_others_are_refused(self):
        b = make_company("B", "b")
        with company_context(b):
            segment = Segment.objects.create(name="S", rules=[])
            theirs = Picture.objects.create(name="x", file="pictures/x.png", width=9, height=9)
        draft = self.draft({**new_block("picture", picture=theirs.pk), "segment": segment.pk})
        self.assertEqual(draft.design["blocks"][0]["picture"], "")
        self.assertNotIn("pictures/x.png", draft.compile().fill({})[1])
        # A lost segment hides the block. Showing it to everyone could be embarrassing.
        self.assertEqual(draft.design["blocks"][0]["segment"], 0)


class DesignTests(EmailCase):
    def test_every_starter_is_complete(self):
        for kind in EmailKind:
            subject, preheader, design = starter(kind)
            draft = Draft(self.a, design, subject, preheader)
            # Only the writer can fill these in.
            asked = ("no link", "address", "choose a picture", "at least one", "video link")
            left = [p for p in draft.problems if not any(a in p["text"] for a in asked)]
            self.assertEqual(left, [], kind)
            self.assertEqual(draft.design["blocks"][-1]["type"], "footer")
            again = Draft(self.a, draft.design, subject, preheader)
            self.assertEqual(again.design, draft.design, "cleaning twice changes nothing")
            done = draft.compile().fill(details.sample_values(self.a))
            self.assertNotIn("{{", "".join(done), kind)
            self.assertNotIn("Add a picture", done[1])
            self.assertIn("/unsubscribe/example/", done[1])
            self.assertIn("/unsubscribe/example/", done[2])
            self.assertFalse(draft.too_long(done[1]))

    def test_html_is_well_formed_for_outlook(self):
        """Outlook falls apart on a table that is not closed."""
        for kind in EmailKind:
            subject, preheader, design = starter(kind)
            for preview in (False, True):
                html = (
                    Draft(self.a, design, subject, preheader).compile(preview=preview).fill({})[1]
                )
                stack = []
                html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
                for close, tag in re.findall(r"<(/?)([a-z0-9]+)[^>]*>", html):
                    if tag in ("meta", "br", "img"):
                        continue
                    if close:
                        self.assertEqual(stack.pop(), tag, kind)
                    else:
                        stack.append(tag)
                self.assertEqual(stack, [], kind)

    def test_always_one_footer_at_the_end(self):
        footer = {**new_block("footer", address="Road 1, Dhaka"), "segment": 5}
        draft = self.draft(footer, new_block("text"), new_block("footer"))
        self.assertEqual([b["type"] for b in draft.design["blocks"]], ["text", "footer"])
        self.assertEqual(draft.design["blocks"][1]["address"], "Road 1, Dhaka")
        self.assertIsNone(draft.design["blocks"][1]["segment"])
        self.assertEqual(self.draft(new_block("text")).design["blocks"][-1]["type"], "footer")

    def test_blocks_for_a_segment(self):
        segment = Segment.objects.create(name="VIP", rules=[])
        block = {**new_block("coupon", code="VIPONLY"), "segment": segment.pk}
        self.assertIn("VIPONLY", self.show(block, segments={segment.pk})[1])
        html, text = self.show(block, segments=set())[1:]
        self.assertNotIn("VIPONLY", html + text)

    def test_brand_colours_and_own_colours(self):
        Branding.objects.create(palette="plum", display_name="Shop <1>")
        html = self.show(new_block("header"), new_block("button", link="https://x.com"))[1]
        self.assertIn('bgcolor="#b0246b"', html)
        self.assertIn("Shop &lt;1&gt;", html)
        html = self.show(new_block("button", link="https://x.com"), accent="#ffee00")[1]
        # A pale button gets dark writing.
        self.assertRegex(html, r'bgcolor="#ffee00".*?color:#1b2230')

    def test_our_line_is_a_package_feature(self):
        self.assertIn("Sent with", self.show(new_block("text"))[1])
        b = make_company("B", "b", no_footer=True)
        with company_context(b):
            draft = Draft(b, {"blocks": [new_block("text")]}, "Hi", "")
            self.assertNotIn("Sent with", draft.compile().fill({})[1])

    def test_problems(self):
        draft = self.draft(
            new_block("text", text="<p>{{nickname}}</p>"),
            new_block("button", button="Go"),
            new_block("countdown", ends="2020-01-01T10:00"),
            subject="",
        )
        text = " ".join(p["text"] for p in draft.problems)
        for part in (
            "called nickname",
            "“Go” has no link",
            "already passed",
            "Write a subject",
            "postal address",
        ):
            self.assertIn(part, text)

    def test_real_contact_values(self):
        add_field("Birthday", "date")
        contact = Contact.objects.create(email="x@y.test", data={"birthday": "1995-03-07"})
        values = details.values_for(contact, self.a, list(active_fields()), "https://u.test/1")
        html = self.show(new_block("text", text="<p>{{birthday}} {{company}}</p>"), values=values)[
            1
        ]
        self.assertIn("07 Mar 1995 Craft &amp; Co", html)
        self.assertIn('href="https://u.test/1"', html)


class EditorTests(EmailCase):
    def make(self, kind="offer"):
        response = self.client.post("/app/emails/new/", {"kind": kind})
        email = EmailTemplate.objects.first()
        self.assertRedirects(response, f"/app/emails/{email.pk}/")
        return email

    def body(self, email, **changes):
        return {
            "name": email.name, "subject": email.subject, "preheader": "", "kind": email.kind,
            "design": email.design, "revision": email.revision, **changes,
        }  # fmt: skip

    def test_make_save_copy_delete(self):
        email = self.make()
        design = {"blocks": [new_block("text", text="<p>New</p>")]}
        data = self.post(f"{email.pk}/save", self.body(email, name="Eid", design=design))
        self.assertEqual(data["revision"], 2)
        email.refresh_from_db()
        self.assertEqual((email.name, email.design["blocks"][0]["text"]), ("Eid", "<p>New</p>"))
        page = self.client.get(f"/app/emails/{email.pk}/show/")
        self.assertContains(page, "New")
        self.assertIn("sandbox", page["Content-Security-Policy"])
        self.assertEqual(page["X-Frame-Options"], "SAMEORIGIN")
        self.client.post(f"/app/emails/{email.pk}/copy/")
        self.assertEqual(EmailTemplate.objects.filter(name="Eid (copy)", revision=1).count(), 1)
        self.client.post(f"/app/emails/{email.pk}/delete/")
        self.assertEqual(EmailTemplate.objects.count(), 1)

    def test_two_people_cannot_overwrite_each_other(self):
        email = self.make()
        self.post(f"{email.pk}/save", self.body(email, name="First"))
        error = self.post(f"{email.pk}/save", self.body(email, name="Second"), 409)["error"]
        self.assertIn("changed by e@a.test", error)
        email.refresh_from_db()
        self.assertEqual(email.name, "First")

    def test_nonsense_is_refused(self):
        email = self.make()
        for design in (None, [], {"blocks": "x"}, {"blocks": [1]}, {"blocks": [{"type": "x"}]}):
            self.post("preview", {"design": design}, 400)
        self.post(f"{email.pk}/save", self.body(email, name=" "), 400)
        self.post("preview", {"design": {"blocks": [new_block("text")] * 61}}, 400)
        response = self.client.post("/app/emails/preview/", "{", content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_preview(self):
        design = {"blocks": [new_block("hero", title="Hello {{first_name}}")]}
        data = self.post("preview", {"design": design, "subject": "Hi {{first_name}}"})
        self.assertIn("Hello Nadia", data["html"])
        self.assertEqual(data["subject"], "Hi Nadia")
        long = {"blocks": [new_block("text", text="<p>" + "word " * 3900 + "</p>")] * 6}
        text = str(self.post("preview", {"design": long, "subject": "x"})["problems"])
        self.assertIn("Gmail will cut", text)

    def test_dark_mode_is_left_to_the_reader(self):
        dark = "prefers-color-scheme:dark"
        self.assertIn(dark, self.show(new_block("text"))[1])
        design = {"blocks": [new_block("text")]}
        light = self.post("preview", {"design": design})["html"]
        self.assertNotIn(dark, light)
        self.assertNotIn(".page{background", light)
        self.assertIn(
            ".page{background", self.post("preview", {"design": design, "dark": True})["html"]
        )

    def test_other_companies_are_out_of_reach(self):
        b = make_company("B", "b")
        with company_context(b):
            theirs = EmailTemplate.objects.create(name="Secret", kind="offer")
        for name in ("", "show/"):
            url = f"/app/emails/{theirs.pk}/{name}"
            self.assertEqual(self.client.get(url).status_code, 404)
        self.post(f"{theirs.pk}/save", self.body(theirs, design={"blocks": []}), 404)
        self.assertNotContains(self.client.get("/app/emails/"), "Secret")

    def test_saved_blocks(self):
        data = self.post("blocks", {"name": "My coupon", "block": new_block("coupon", code="X1")})
        self.assertEqual(data["block"]["code"], "X1")
        self.post("blocks", {"name": "F", "block": new_block("footer")}, 400)
        self.post("blocks", {"name": "F", "block": {"type": "x"}}, 400)
        self.post("blocks", {"remove": data["id"]})
        self.assertFalse(SavedBlock.objects.exists())

    def test_test_email(self):
        sender = make_sending(self.a)["sender"]
        design = {"blocks": [new_block("text", text="<p>Hi {{first_name}}</p>")]}
        data = {"design": design, "subject": "S {{first_name}}", "sender": sender.pk}
        sent = []

        class Service:
            def __enter__(self):
                return lambda raw, *args: sent.append((raw, *args)) or ""

            def __exit__(self, *args):
                pass

        with mock.patch.object(mail, "connect", lambda server: Service()):
            # Editors may not send, so a test may only go to themselves.
            self.post("test", {**data, "to": "other@x.test"}, 400)
            self.post("test", {**data, "to": "E@a.test"})
        self.assertEqual(len(sent), 1)
        self.assertIn(b"[Test] S Nadia", sent[0][0])
        self.post("test", {**data, "sender": 99, "to": "e@a.test"}, 400)


class PictureTests(EmailCase):
    def upload(self, file):
        return self.client.post("/app/emails/pictures/", {"file": file})

    def test_upload(self):
        import shutil
        import tempfile

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        exif = Image.Exif()
        exif[0x010E] = "secret place"
        with override_settings(MEDIA_ROOT=folder):
            data = self.upload(image_file(exif=exif)).json()
            picture = Picture.objects.get()
            self.assertEqual((picture.width, picture.height), (1200, 675))
            self.assertTrue(data["url"].startswith("http://localhost:8010/media/pictures/"))
            self.assertTrue(data["url"].endswith(".jpg"))
            with picture.file.open() as file:
                self.assertNotIn(b"secret place", file.read())
            png = self.upload(image_file((50, 50), "RGBA", "PNG"))
            self.assertEqual(png.status_code, 200)
            html = self.show(new_block("picture", picture=picture.pk, alt="Blue"))[1]
            self.assertIn(f'src="{picture.url}" alt="Blue" width="536"', html)
            self.assertEqual(len(self.client.get("/app/emails/pictures/").json()["pictures"]), 2)
        for bad in (b"<svg onload=x>", b"GIF89a", b""):
            response = self.upload(SimpleUploadedFile("x.png", bad))
            self.assertEqual(response.status_code, 400)

    def test_countdown(self):
        html = self.show(new_block("countdown", ends="2099-12-31T20:00"))[1]
        self.assertIn('alt="Ends 31 Dec 2099, 20:00"', html)
        path = re.search(r"http://localhost:8010(/countdown/[^\"]+)", html)[1]
        self.client.logout()
        response = self.client.get(path)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(Image.open(BytesIO(response.content)).size, (720, 180))
        self.assertEqual(self.client.get(path.replace(".png", "x.png")).status_code, 404)

        from datetime import timedelta

        self.assertTrue(countdown_png(timedelta(days=-3), "#ffffff", "#000000"))

    def test_cleaner_only_loads_own_pictures_once(self):
        blocks = [new_block("picture", picture=n) for n in range(1, 40)]
        with self.assertNumQueries(3):  # own fields, segments, pictures
            Cleaner().design({"blocks": blocks})
