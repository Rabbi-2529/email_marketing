import shutil
import tempfile
from io import BytesIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from openpyxl import Workbook

from apps.billing.services import set_end_date
from apps.contacts import importer
from apps.contacts.models import Contact, ContactList, ImportJob, ImportProblem, Tag
from apps.contacts.services import add_field, block
from apps.core.tenancy import company_context
from tests.helpers import make_company

User = get_user_model()


class ImportCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("A", "a", contacts=100)
        cls.user = User.objects.create_user("m@a.test", "pw", company=cls.company, role="manager")

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.folder = Path(folder)
        settings = override_settings(PRIVATE_ROOT=folder)
        settings.enable()
        self.addCleanup(settings.disable)
        context = company_context(self.company)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.client.force_login(self.user)

    def upload(self, content, name="people.csv", **form):
        if isinstance(content, str):
            content = content.encode()
        file = SimpleUploadedFile(name, content)
        data = {"file": file, "agree": "on", "update_existing": "on", **form}
        return self.client.post("/app/imports/add/", data)

    def begin(self, *columns):
        job = ImportJob.objects.first()
        data = {f"column_{i}": target for i, target in enumerate(columns)}
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"/app/imports/{job.pk}/columns/", data)
        job.refresh_from_db()
        return job, response

    def run_file(self, content, *columns, **form):
        self.upload(content, **form)
        return self.begin(*columns)[0]

    def problems(self):
        return list(ImportProblem.objects.values_list("row", "text", "skipped"))


class ImportTests(ImportCase):
    def test_whole_import(self):
        add_field("Birthday", "date")
        Contact.objects.create(email="old@x.test", first_name="Old", phone="1")
        Contact.objects.create(email="same@x.test", first_name="Same")
        block(["blocked@x.test"])
        news = ContactList.objects.create(name="News")
        text = (
            "E-mail,Name,Mobile,Birthday,Junk\n"
            "New@x.test,নাদিয়া,017,07/03/1995,z\n"
            "old@x.test,Newer,,,z\n"
            "same@x.test,Same,,,\n"
            "\n"
            "not-an-email,X,,,\n"
            ",NoEmail,,,\n"
            "new@x.test,Twice,,,\n"
            "blocked@x.test,B,,soon,\n"
        )
        response = self.upload(text, lists=[news.pk], new_list="Fresh", tag_name="Imported")
        page = self.client.get(response["Location"])
        self.assertEqual(len([p for p in self.folder.rglob("*") if p.is_file()]), 1)
        self.assertContains(page, "নাদিয়া")
        self.assertEqual(
            [c["guess"] for c in page.context["columns"]],
            ["email", "first_name", "phone", "data.birthday", ""],
        )
        job, _ = self.begin("email", "first_name", "phone", "data.birthday", "")
        self.assertEqual(
            (job.status, job.added, job.updated, job.unchanged, job.skipped, job.rows_done),
            ("done", 2, 1, 1, 3, 8),
        )
        new = Contact.objects.get(email="new@x.test")
        self.assertEqual((new.first_name, new.data), ("নাদিয়া", {"birthday": "1995-03-07"}))
        old = Contact.objects.get(email="old@x.test")
        self.assertEqual((old.first_name, old.phone), ("Newer", "1"))  # empty never wipes
        self.assertEqual(news.members.count(), 4)
        self.assertEqual(ContactList.objects.get(name="Fresh").members.count(), 4)
        self.assertEqual(Tag.objects.get(name="Imported").members.count(), 4)
        self.assertFalse(Contact.objects.sendable().filter(email="blocked@x.test").exists())
        self.assertEqual(
            self.problems(),
            [
                (6, "Not an email.", True),
                (7, "The email address is missing.", True),
                (8, "This email is in the file twice. The first one was used.", True),
                (9, "Birthday is not a date like 31/12/2026, so it was left empty.", False),
                (9, "Saved, but will not be emailed (blocked by you).", False),
            ],
        )
        self.assertContains(self.client.get(f"/app/imports/{job.pk}/"), "5 things to check")
        report = self.client.get(f"/app/imports/{job.pk}/problems/").content.decode()
        self.assertIn("6,not-an-email,Not an email.,No", report)
        # The uploaded personal data is not kept.
        self.assertEqual([p for p in self.folder.rglob("*") if p.is_file()], [])

    def test_existing_people_can_be_left_alone(self):
        Contact.objects.create(email="x@x.test", first_name="Keep")
        self.upload("email,name\nx@x.test,Change\n", update_existing="")
        job = ImportJob.objects.get()
        ImportJob.objects.filter(pk=job.pk).update(update_existing=False)
        job, _ = self.begin("email", "first_name")
        self.assertEqual((job.updated, job.unchanged), (0, 1))
        self.assertEqual(Contact.objects.get().first_name, "Keep")

    def test_package_limit(self):
        Contact.objects.create(email="p1@x.test")
        rows = "".join(f"p{n}@x.test\n" for n in range(130))
        with mock.patch.object(importer, "BATCH", 40):
            job = self.run_file("email\n" + rows, "email")
        self.assertEqual((job.added, job.unchanged, job.skipped), (99, 1, 30))
        self.assertEqual(Contact.objects.count(), 100)

    def test_stopping_halfway_and_running_again(self):
        """A crash in the third batch loses nothing and repeats nothing."""
        news = ContactList.objects.create(name="N")
        rows = "".join(f"p{n}@x.test\n" for n in range(50)) + "bad\nP3@x.test\n"
        self.upload("email\n" + rows, lists=[news.pk])
        real, calls = importer._save_batch, []

        def crash(*args):
            calls.append(1)
            if len(calls) == 3:
                raise RuntimeError("power cut")
            return real(*args)

        with (
            mock.patch.object(importer, "BATCH", 10),
            mock.patch.object(importer, "_save_batch", crash),
            self.assertLogs("apps.contacts.importer", "ERROR"),
        ):
            job, _ = self.begin("email")
        self.assertEqual((job.status, job.rows_done, job.added), ("failed", 20, 20))
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/app/imports/{job.pk}/retry/")
        job.refresh_from_db()
        self.assertEqual((job.status, job.rows_done, job.added), ("done", 52, 50))
        self.assertEqual((job.skipped, news.members.count()), (2, 50))
        twice = "This email is in the file twice. The first one was used."
        self.assertEqual(self.problems(), [(52, "Not an email.", True), (53, twice, True)])

    def test_second_worker_backs_off(self):
        self.upload("email\na@x.test\n")
        job = ImportJob.objects.get()
        ImportJob.objects.filter(pk=job.pk).update(mapping=["email"], status="running", rows_done=5)
        with self.assertRaises(importer.AnotherWorker):
            importer._save_batch(self.company, job, 0, [["a@x.test"]], {}, set())
        self.assertFalse(Contact.objects.exists())
        ImportJob.objects.filter(pk=job.pk).update(status="done")
        importer.run_import(self.company.pk, job.pk)
        self.assertFalse(Contact.objects.exists())

    def test_expired_company_stops(self):
        self.upload("email\na@x.test\n")
        set_end_date(
            self.company, ends_on=self.company.created_at.date().replace(year=2020), is_trial=False
        )
        job = ImportJob.objects.get()
        ImportJob.objects.filter(pk=job.pk).update(mapping=["email"], status="waiting")
        importer.run_import(self.company.pk, job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertIn("not active", job.error)


class FileTests(ImportCase):
    def test_excel(self):
        book = Workbook()
        book.active.append(["Email", "Phone"])
        book.active.append(["a@x.test", 8801712345678])
        book.active.append([None, None])
        book.active.append(["b@x.test", 17.0])
        output = BytesIO()
        book.save(output)
        self.upload(output.getvalue(), "people.xlsx")
        job, _ = self.begin("email", "phone")
        self.assertEqual((job.status, job.added, job.skipped), ("done", 2, 0))
        phones = list(Contact.objects.order_by("pk").values_list("phone", flat=True))
        self.assertEqual(phones, ["8801712345678", "17"])

    def test_csv_from_different_programs(self):
        for number, content in enumerate(
            (
                "\ufeffemail;name\r\nx0@x.test;Zoë\r\n".encode(),
                "email\tname\nx1@x.test\tZoë\n".encode("cp1252"),
                'email,name\nx2@x.test,"Zoë"\n'.encode(),
            )
        ):
            self.run_file(content, "email", "first_name")
            self.assertEqual(Contact.objects.get(email=f"x{number}@x.test").first_name, "Zoë")

    def test_bad_files_are_refused(self):
        cases = [
            (b"PK\x03\x04broken", "damaged"),
            (b"\xd0\xcf\x11\xe0old", "old Excel"),
            (b"\x89PNG\x00\x00\x00", "Use a CSV"),
        ]
        for content, message in cases:
            self.assertContains(self.upload(content), message)
        self.assertFalse(ImportJob.objects.exists())
        self.assertContains(
            self.client.post(self.upload("email\n")["Location"], follow=True), "no rows below"
        )
        page = self.client.post(
            "/app/imports/add/", {"file": SimpleUploadedFile("a.csv", b"email\na@x.test")}
        )
        self.assertContains(page, "only import people who agreed")

    def test_column_choices_are_checked(self):
        self.upload("email,name\na@x.test,A\n")
        for columns, message in (
            (("", "first_name"), "which column holds the email"),
            (("email", "email"), "same field"),
            (("email", "data.nope"), "no longer exists"),
        ):
            self.assertContains(self.begin(*columns)[1], message)
        self.assertEqual(ImportJob.objects.get().status, "draft")

    def test_starting_twice_runs_once(self):
        self.upload("email\na@x.test\n")
        job, _ = self.begin("email")
        with mock.patch.object(importer, "start") as start:
            self.begin("email")
        start.assert_not_called()
        self.assertEqual(job.added, 1)
