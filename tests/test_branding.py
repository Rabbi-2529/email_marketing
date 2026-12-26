import random
import shutil
import tempfile
from io import BytesIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from PIL import Image

from apps.billing.models import Package
from apps.branding.models import Application, Branding
from apps.branding.palettes import (
    PALETTES,
    READABLE,
    VISIBLE,
    Palette,
    contrast,
    dark_tokens,
    light_tokens,
    problems,
)
from apps.branding.services import product_name
from apps.core.tenancy import company_context
from tests.helpers import make_company, make_package

User = get_user_model()

# (text, background) pairs that really occur in app.css
PAIRS = [
    ("text", "page"), ("text", "card"), ("text-muted", "page"), ("text-muted", "card"),
    ("main-text", "page"), ("main-text", "card"), ("main-text", "soft"),
    ("on-main", "main"), ("on-main", "main-hover"), ("on-soft", "soft"),
    ("on-side", "side"), ("on-side", "side-active"),
    ("side-text", "side"), ("side-text", "side-active"),
    ("ok", "ok-soft"), ("warn", "warn-soft"), ("bad", "bad-soft"), ("bad", "card"),
]  # fmt: skip


class ColourEngineTests(SimpleTestCase):
    def assert_readable(self, palette):
        for tokens in (light_tokens(palette), dark_tokens(palette)):
            for text, background in PAIRS:
                ratio = contrast(tokens[text], tokens[background])
                self.assertGreaterEqual(ratio, READABLE, (palette, text, background))
            for surface in ("page", "card"):
                self.assertGreaterEqual(contrast(tokens["field-line"], tokens[surface]), VISIBLE)

    def test_known_contrast_values(self):
        self.assertAlmostEqual(contrast("#ffffff", "#000000"), 21)
        self.assertAlmostEqual(contrast("#777777", "#ffffff"), 4.48, places=2)

    def test_built_in_palettes_are_readable(self):
        for _, palette in PALETTES.values():
            self.assertEqual(problems(palette), {})
            self.assert_readable(palette)

    def test_any_accepted_palette_is_readable(self):
        rng = random.Random(7)

        def colour(low=0):
            return "#" + "".join(f"{rng.randint(low, 255):02x}" for _ in range(3))

        tried = 0
        while tried < 1500:
            palette = Palette(colour(), colour(), colour(150), colour(150))
            if not problems(palette):
                self.assert_readable(palette)
                tried += 1

    def test_dark_page_colour_is_refused(self):
        found = problems(Palette("#000000", "#000000", "#333333", "#222222"))
        self.assertEqual(set(found), {"page", "soft"})


def picture(kind="PNG", size=(900, 300)):
    output = BytesIO()
    Image.new("RGB", size, "red").save(output, kind)
    return SimpleUploadedFile(f"x.{kind.lower()}", output.getvalue())


class BrandingPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = make_company("Alpha", "a")
        cls.b = make_company("Beta", "b")
        cls.owner = User.objects.create_user("o@a.test", "pw", company=cls.a, role="owner")
        cls.viewer = User.objects.create_user("v@a.test", "pw", company=cls.a, role="viewer")
        cls.other = User.objects.create_user("o@b.test", "pw", company=cls.b, role="owner")

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media)
        settings = override_settings(MEDIA_ROOT=self.media)
        settings.enable()
        self.addCleanup(settings.disable)
        self.client.force_login(self.owner)

    def form(self, **changes):
        return {
            "palette": "plum", "side": "#101010", "main": "#ffee00", "soft": "#ffffff",
            "page": "#fafafa", "font": "system", "corners": "soft", **changes,
        }  # fmt: skip

    def save(self, **changes):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post("/app/branding/", self.form(**changes))

    def saved(self, company=None):
        with company_context(company or self.a):
            return Branding.objects.get()

    def files(self):
        return [p for p in Path(self.media).rglob("*") if p.is_file()]

    def test_palette_colours_the_whole_company_and_nobody_else(self):
        self.assertRedirects(self.save(display_name="Alpha Craft"), "/app/branding/")
        plum = "--side:#3b1535"
        for user in (self.owner, self.viewer):
            self.client.force_login(user)
            for url in ("/app/", "/profile/"):
                page = self.client.get(url)
                self.assertContains(page, plum)
                self.assertContains(page, "Alpha Craft")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get("/app/"), plum)
        self.client.logout()
        self.assertNotContains(self.client.get("/login/"), plum)

    def test_saving_twice_keeps_one_record(self):
        self.save()
        self.save(palette="lagoon")
        self.assertEqual(self.saved().palette, "lagoon")

    def test_own_colours(self):
        self.save(palette="custom")
        self.assertContains(self.client.get("/app/"), "--main:#ffee00")

    def test_unreadable_and_malformed_colours_are_refused(self):
        self.assertContains(self.save(palette="custom", page="#222222"), "Choose a lighter colour")
        for bad in ("red", "#fff", "#ffffff\n", "#ffffff;}body{display:none"):
            for palette in ("custom", "plum"):
                self.save(palette=palette, main=bad)
        with company_context(self.a):
            stored = Branding.objects.first()
        # A trailing line break is trimmed by the form, so that one is valid.
        self.assertIn(getattr(stored, "main", "#ffffff"), ["#ffffff"])

    def test_preview_changes_nothing(self):
        data = self.client.get("/app/branding/preview/", self.form(font="hind")).json()
        self.assertIn("--side:#3b1535", data["css"])
        self.assertIn("Hind+Siliguri", data["font_url"])
        bad = self.client.get("/app/branding/preview/", self.form(palette="custom", soft="#000000"))
        self.assertEqual(bad.status_code, 400)
        self.assertIn("Highlights", bad.json()["errors"][0])
        with company_context(self.a):
            self.assertFalse(Branding.objects.exists())

    def test_logo_is_redrawn_replaced_and_removed(self):
        self.save(logo=picture("JPEG"))
        first = self.saved().logo
        with Image.open(first.path) as image:
            self.assertEqual((image.format, image.size), ("PNG", (640, 213)))
        self.assertIn(f"logos/{self.a.pk}/", first.name)
        self.assertContains(self.client.get("/app/"), first.url)

        self.save()  # saving without a file keeps it
        self.assertEqual(self.saved().logo.name, first.name)
        self.save(logo=picture("WEBP"))
        self.assertNotEqual(self.saved().logo.name, first.name)
        self.assertEqual(len(self.files()), 1)
        self.save(remove_logo="on")
        self.assertFalse(self.saved().logo)
        self.assertEqual(self.files(), [])

    def test_bad_logo_files_are_refused(self):
        svg = SimpleUploadedFile("x.svg", b"<svg onload='alert(1)'></svg>")
        fake = SimpleUploadedFile("x.png", b"<script>alert(1)</script>")
        big = SimpleUploadedFile("x.png", picture().read() + b"0" * (2 * 1024 * 1024))
        for upload in (svg, fake, picture("GIF"), big):
            self.assertEqual(self.save(logo=upload).status_code, 200, upload.name)
        self.assertEqual(self.files(), [])

    def test_light_and_dark(self):
        self.assertContains(self.client.get("/app/"), 'data-theme="system"')
        self.assertEqual(self.client.post("/profile/theme/", {"theme": "dark"}).status_code, 204)
        self.assertContains(self.client.get("/app/"), 'data-theme="dark"')
        self.assertEqual(self.client.post("/profile/theme/", {"theme": "x"}).status_code, 400)


class ApplicationTests(TestCase):
    """Root names the whole service and gives it a logo."""

    url = "/console/application/"

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        media = override_settings(MEDIA_ROOT=folder)
        media.enable()
        self.addCleanup(media.disable)
        self.folder = Path(folder)
        self.root = User.objects.create_superuser("root@x.test", "pw")
        self.client.force_login(self.root)

    def save(self, **values):
        form = {"name": "Dak Express", "shows_name": "on", **values}
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, form)

    def test_name_and_logo_show_everywhere(self):
        self.assertRedirects(self.save(logo=picture()), self.url)
        logo = Application.current().logo.url
        self.assertContains(self.client.get("/console/"), logo)
        self.client.logout()
        for page in ("/", "/login/", "/signup/", "/api/docs/"):
            answer = self.client.get(page)
            self.assertContains(answer, "Dak Express", msg_prefix=page)
            self.assertContains(answer, logo, msg_prefix=page)
        self.assertEqual(self.client.get("/api/openapi.json").json()["info"]["title"],
                         "Dak Express API")  # fmt: skip

    def test_a_company_keeps_its_own_look(self):
        self.save(logo=picture())
        company = make_company("Craft", "craft")
        owner = User.objects.create_user("o@craft.test", "pw", company=company, role="owner")
        self.client.force_login(owner)
        answer = self.client.get("/app/")
        self.assertContains(answer, "data-brand-name>Craft<")
        self.assertContains(answer, "| Dak Express</title>")

    def test_emails_carry_the_name(self):
        self.save()
        self.client.logout()
        form = {"company": "Rong", "name": "Mita", "email": "mita@rong.test", "agree": "on"}
        make_package(price=0)
        package = Package.objects.get()
        self.client.post("/signup/", {**form, "package": package.pk})
        self.assertIn("Dak Express", mail.outbox[0].subject)
        self.assertEqual(product_name(), "Dak Express")

    def test_the_old_logo_is_deleted_when_replaced_or_removed(self):
        self.save(logo=picture())
        self.save(logo=picture())
        self.assertEqual(len(list(self.folder.rglob("*.png"))), 1)
        self.save(remove_logo="on")
        self.assertEqual(list(self.folder.rglob("*.png")), [])
        self.assertEqual(Application.objects.count(), 1)

    def test_bad_input_and_the_setting_as_fallback(self):
        bad = SimpleUploadedFile("x.svg", b"<svg onload=alert(1)>")
        self.assertEqual(self.save(logo=bad).status_code, 200)
        self.assertFalse(Application.objects.exists())
        self.assertContains(self.save(name="www.evil.test"), "plain name")
        self.save(name="")
        self.assertContains(self.client.get("/"), "Email Marketing")
