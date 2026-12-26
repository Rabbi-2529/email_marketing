"""What the security review before launch found. None of it may come back."""

import io
import os
import time
import zipfile
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.api.models import SavedAnswer
from apps.campaigns.compose import typed
from apps.campaigns.links import code_for
from apps.contacts import reader
from apps.contacts.models import ImportJob, Suppression, private_storage
from apps.contacts.reader import FileProblem, check_file
from apps.contacts.tasks import clean_imports
from apps.core.tenancy import company_context
from apps.sending.models import Message
from apps.templates_lib.blocks import clean_link
from apps.templates_lib.details import TooLong, fill_html, leaks_unsubscribe
from apps.templates_lib.render import plain_text
from tests.helpers import make_company
from tests.test_api import ORDER, ApiCase


def order(**values):
    return ORDER | values


class SpeedTests(SimpleTestCase):
    """Text made to be slow to read takes no longer than any other text."""

    def quick(self, work, *args):
        start = time.perf_counter()
        work(*args)
        self.assertLess(time.perf_counter() - start, 3)

    def test_html(self):
        for piece in ("<a ", "<", "<!--", "<a href=", "<style>", "</", "<a href='", "&"):
            self.quick(plain_text, piece * (500_000 // len(piece)))
            self.quick(leaks_unsubscribe, piece * (500_000 // len(piece)))
        self.quick(leaks_unsubscribe, "{{unsubscribe_url" * 30_000)
        self.quick(leaks_unsubscribe, "{{" + " " * 500_000)

    def test_addresses(self):
        self.quick(typed, "a" + " " * 2_000_000 + "b")
        self.quick(typed, "<" * 2_000_000)
        found = typed('"Nadia R" <nadia@x.test>\nplain@x.test, Karim<karim@x.test>').found
        self.assertEqual(found["nadia@x.test"], {"first_name": "Nadia R"})
        self.assertEqual(list(found), ["nadia@x.test", "plain@x.test", "karim@x.test"])

    def test_plain_text_still_reads_well(self):
        html = (
            "<style>p{}</style><p>Hi &amp; hello</p><ul><li>One</li></ul><!-- no -->"
            '<a href="https://x.test/?a=1&amp;b=2">Shop</a><br>1 &lt; 2'
        )
        self.assertEqual(
            plain_text(html), "Hi & hello\n- One\n\nShop (https://x.test/?a=1&b=2)\n1 < 2"
        )


class SizeTests(ApiCase):
    def test_short_texts_cannot_become_huge(self):
        with self.assertRaises(TooLong):
            fill_html("{{a}}" * 1000, {"a": "&" * 5000})
        answer = self.call(
            "POST", "messages",
            order(html="{{a}}" * 1000, data={"a": "&" * 5000}),
        )  # fmt: skip
        self.assertEqual(answer.status_code, 422)

    def test_excel_texts(self):
        def book(texts):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("xl/workbook.xml", "x")
                archive.writestr("xl/sharedStrings.xml", "a" * texts)
            return SimpleUploadedFile("a.xlsx", out.getvalue())

        with mock.patch.object(reader, "MAX_TEXTS", 1000):
            self.assertEqual(check_file(book(1000)), "xlsx")
            with self.assertRaisesMessage(FileProblem, "too large"):
                check_file(book(1001))


class LeftoverTests(ApiCase):
    def files(self):
        root = private_storage()
        return [f for _, _, files in os.walk(root.location) for f in files]

    def test_a_failed_import_leaves_no_file(self):
        before = len(self.files())
        for _ in range(2):
            bad = SimpleUploadedFile("a.csv", b"")
            self.client.post(
                "/api/v1/contacts/import", {"file": bad, "consent": "true"},
                headers={"Authorization": f"Bearer {self.key}"},
            )  # fmt: skip
        self.assertEqual(len(self.files()), before)

    def test_forgotten_uploads_go_at_night(self):
        with company_context(self.a):
            job = ImportJob.objects.create(
                kind="csv", file_name="a", file=SimpleUploadedFile("a.csv", b"email")
            )
            path = job.file.path
            ImportJob.objects.update(created_at=timezone.now() - timedelta(days=2))
        clean_imports()
        with company_context(self.a):
            self.assertFalse(ImportJob.objects.exists())
        self.assertFalse(os.path.exists(path))


class UnsubscribeTests(ApiCase):
    def test_the_address_cannot_be_sent_elsewhere(self):
        tag = "{{unsubscribe_url}}"
        for html in (
            f'<img src="https://shop.test/p?u={tag}">', f'<a href="https://shop.test/?u={tag}">x</a>',
            f"<style>a{{background:url({tag})}}</style>", f'<img src="{tag}">',
            '<img src="https://shop.test/{{ unsubscribe_url|x }}">',
        ):  # fmt: skip
            answer = self.call("POST", "messages", order(html=html))
            self.assertEqual(answer.status_code, 400, html)
            self.assertEqual(clean_link(f"https://shop.test/?u={tag}"), "")
        fine = order(html=f'<a href="{tag}">Stop</a>', text=f"Stop: {tag} now")
        self.assertEqual(self.call("POST", "messages", fine).status_code, 202)

    def test_only_the_first_minutes_can_be_undone(self):
        self.call("POST", "messages", order())
        with company_context(self.a):
            url = f"/u/{code_for(Message.objects.get())}/"
        self.client.post(url)
        self.assertContains(self.client.post(url, {"again": 1}), "Welcome back")
        self.client.post(url)
        with company_context(self.a):
            Suppression.objects.update(created_at=timezone.now() - timedelta(hours=1))
        self.assertNotContains(self.client.get(url), "That was a mistake")
        self.assertContains(self.client.post(url, {"again": 1}), "You are unsubscribed")
        with company_context(self.a):
            self.assertTrue(Suppression.objects.exists())


class SecretTests(ApiCase):
    def test_a_saved_answer_has_no_secret(self):
        answer = self.call(
            "POST", "webhooks", {"url": "http://127.0.0.1/h", "events": ["delivered"]},
            **{"Idempotency-Key": "k1"},
        )  # fmt: skip
        self.assertIn("secret", answer.json())
        with company_context(self.a):
            self.assertNotIn("secret", SavedAnswer.objects.get().answer)


class EmailFloodTests(TestCase):
    def setUp(self):
        cache.clear()
        self.company = make_company("Craft", "a")
        self.owner = User.objects.create_user("o@a.test", "x", company=self.company, role="owner")

    def test_password_emails(self):
        for _ in range(6):
            answer = self.client.post("/password/reset/", {"email": "O@a.test"})
            self.assertRedirects(answer, "/password/reset/sent/")
        self.assertEqual(len(mail.outbox), 3)

    def test_invitations(self):
        self.client.force_login(self.owner)
        form = {"full_name": "Visit https://evil.test", "email": "v@x.test", "role": "viewer"}
        self.assertContains(self.client.post("/app/team/add/", form), "Use a plain name")
        with override_settings(INVITES_A_DAY=2):
            for number in range(4):
                form = {"full_name": "Rina", "email": f"r{number}@x.test", "role": "viewer"}
                answer = self.client.post("/app/team/add/", form, follow=True)
        self.assertContains(answer, "Too many invitations today")
        self.assertEqual(len(mail.outbox), 2)

    def test_an_invitation_can_be_withdrawn_but_a_member_cannot(self):
        self.client.force_login(self.owner)
        guest = User.objects.create_user("g@x.test", company=self.company, role="viewer")
        member = User.objects.create_user("m@x.test", "x", company=self.company, role="viewer")
        for user in (guest, member, self.owner):
            self.client.post(f"/app/team/{user.pk}/withdraw/")
        self.assertEqual(
            set(User.objects.values_list("email", flat=True)), {"m@x.test", "o@a.test"}
        )
