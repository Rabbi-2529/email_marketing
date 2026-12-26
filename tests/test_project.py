import io
import logging
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from apps.branding.models import Branding
from apps.companies.models import Company
from apps.core.checks import every_model_has_an_owner, unowned_models
from apps.core.logs import OncePerHour
from apps.core.middleware import CDN, SCRIPTS
from apps.core.tenancy import company_context
from tests.testapp.models import Item

ROOT = Path(settings.BASE_DIR)


class GuardTests(SimpleTestCase):
    def test_every_model_has_an_owner(self):
        self.assertEqual(every_model_has_an_owner(None), [])
        self.assertEqual(unowned_models([Item, Group], []), [Group])

    def test_only_the_root_console_reads_across_companies(self):
        allowed = ("apps/core/", "apps/console/")
        pattern = re.compile(r"\b(all_objects|bypass_company|_base_manager)\b")
        found = [
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "apps").rglob("*.py")
            if "migrations" not in path.parts
            and pattern.search(path.read_text(encoding="utf8"))
            and not path.relative_to(ROOT).as_posix().startswith(allowed)
        ]
        self.assertEqual(found, [])

    def test_colours_live_only_in_the_engine(self):
        colour = re.compile(r"(?<!&)#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(")
        files = [
            *(ROOT / "static").rglob("*.css"),
            *(ROOT / "static").rglob("*.js"),
            *(ROOT / "templates").rglob("*.html"),
        ]
        self.assertGreater(len(files), 2)
        found = [f.name for f in files if colour.search(f.read_text(encoding="utf8"))]
        self.assertEqual(found, [])


class PageTests(TestCase):
    def test_home(self):
        self.assertContains(self.client.get("/"), settings.PRODUCT_NAME)

    def test_health(self):
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})

    def test_health_reports_a_lost_database(self):
        with mock.patch("apps.core.views.connection.cursor", side_effect=OSError):
            self.assertEqual(self.client.get("/healthz").status_code, 503)


class SafetyTests(TestCase):
    def test_pages_say_what_may_run(self):
        policy = self.client.get("/login/")["Content-Security-Policy"]
        scripts = next(p for p in policy.split("; ") if p.startswith("script-src"))
        self.assertNotIn("unsafe", scripts)
        self.assertIn("https://*.sslcommerz.com", policy)

    def test_no_page_needs_more_than_the_policy_allows(self):
        """Our pages have no scripts written into them, and load only the ones on the list."""
        allowed = {CDN + path for path in SCRIPTS}
        for path in (ROOT / "templates").rglob("*.html"):
            text = path.read_text(encoding="utf8")
            for tag in re.findall(r"<script\b[^>]*>", text):
                source = re.search(r'src="([^"]+)"', tag)
                self.assertTrue(source, f"{path.name}: {tag}")
                self.assertTrue(source[1].startswith("{% static") or source[1] in allowed, tag)
            self.assertIsNone(re.search(r"<[^>]+\son[a-z]+=", text), path.name)

    def test_an_admin_gets_one_email_about_the_same_problem(self):
        once = OncePerHour()
        records = [logging.LogRecord("a", 40, "x.py", line, "m", (), None) for line in (1, 1, 2)]
        self.assertEqual([once.filter(r) for r in records], [True, False, True])


class RestoreCheckTests(TestCase):
    def check(self, folder="."):
        out = io.StringIO()
        call_command("check_restore", media=Path(folder), stdout=out)
        return out.getvalue()

    def test_a_whole_copy(self):
        get_user_model().objects.create_superuser("r@x.test", "x")
        self.assertIn("The backup is whole", self.check())

    def test_what_is_missing_is_named(self):
        with self.assertRaisesMessage(CommandError, "no root user"):
            self.check()
        get_user_model().objects.create_superuser("r@x.test", "x")
        company = Company.objects.create(name="A", slug="a")
        with company_context(company):
            Branding.objects.create(company=company, logo="lost.png")
        with self.assertRaisesMessage(CommandError, "lost.png is missing"):
            self.check()
