import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import Group
from django.test import SimpleTestCase, TestCase

from apps.core.checks import every_model_has_an_owner, unowned_models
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
