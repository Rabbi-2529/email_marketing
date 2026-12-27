from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.companies.models import Company
from apps.sending import blocklists
from apps.sending.models import SendingServer, WatchedIP
from apps.sending.tasks import check_ip_health

MAIL, PANEL = "8.8.4.4", "8.8.8.8"
HOSTS = {"mail.x.test": [MAIL], "panel.x.test": [PANEL]}


class Lists:
    """Stands in for the internet: what each list says about each address."""

    def __init__(self):
        self.on, self.silent = {}, set()

    def ask(self, one, ip, servers):
        if one.key in self.silent:
            raise blocklists.NoAnswer(one.name)
        return ["127.0.0.2"] if ip == "127.0.0.2" else self.on.get((one.key, ip), [])


@override_settings(SITE_URL="https://panel.x.test")
class IPHealthTests(TestCase):
    URL = "/console/ip-health/"

    def setUp(self):
        cache.clear()
        self.lists, self.hosts = Lists(), dict(HOSTS)
        for name, stand_in in (
            ("_ask", self.lists.ask),
            ("_addresses", self.where),
            ("_servers", lambda one: []),
        ):
            patch = mock.patch.object(blocklists, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)
        self.server = SendingServer.objects.create(name="Ours", kind="smtp", host="mail.x.test")
        self.root = User.objects.create_superuser("root@x.test", "pw-Long-77")
        self.client.force_login(self.root)

    def where(self, host):
        if self.hosts[host] is None:
            raise blocklists.NoAnswer(host)
        return self.hosts[host]

    def state(self, key="spamhaus", ip=MAIL):
        return WatchedIP.objects.get(ip=ip).results[key]["state"]

    def test_it_finds_our_addresses_and_calls_them_clean(self):
        self.assertContains(self.client.get(self.URL), "Nothing checked yet")
        page = self.client.post(f"{self.URL}check/", follow=True)
        self.assertContains(page, "On no list", count=2)
        self.assertEqual(WatchedIP.objects.get(ip=MAIL).used_by, "Ours")
        self.assertEqual(WatchedIP.objects.get(ip=PANEL).used_by, "This panel")
        self.assertNotContains(page, "is on a spam list")

    def test_the_daily_job_warns_root_on_every_page(self):
        self.lists.on["spamhaus", MAIL] = ["127.0.0.3"]
        check_ip_health()
        since = WatchedIP.objects.get(ip=MAIL).listed_since
        self.assertContains(self.client.get("/console/"), f"{MAIL} is on a spam list")
        page = self.client.get(self.URL)
        self.assertContains(page, f"https://check.spamhaus.org/results/?query={MAIL}")
        self.assertContains(page, "Ask for removal<", count=1)
        check_ip_health()
        self.assertEqual(WatchedIP.objects.get(ip=MAIL).listed_since, since)
        self.lists.on.clear()
        check_ip_health()
        self.assertIsNone(WatchedIP.objects.get(ip=MAIL).listed_since)
        self.assertNotContains(self.client.get("/console/"), "is on a spam list")

    def test_no_answer_is_never_called_clean(self):
        self.lists.silent.add("spamhaus")
        check_ip_health()
        self.assertEqual((self.state(), self.state("psbl")), ("unknown", "clean"))
        self.assertContains(self.client.get(self.URL), "Not listed, but 1 did not answer", count=2)

    def test_a_list_that_goes_silent_does_not_end_the_warning(self):
        self.lists.on["spamhaus", MAIL] = ["127.0.0.2"]
        check_ip_health()
        self.lists.silent.add("spamhaus")
        check_ip_health()
        self.assertEqual(self.state(), "listed")
        self.assertIsNotNone(WatchedIP.objects.get(ip=MAIL).listed_since)

    def test_refusals_and_lists_that_name_everybody_are_not_believed(self):
        self.lists.on["spamhaus", MAIL] = ["127.255.255.254"]
        self.lists.on["psbl", "127.0.0.1"] = ["127.0.0.2"]
        self.lists.on["psbl", MAIL] = ["127.0.0.2"]
        self.lists.on["spamcop", MAIL] = ["203.0.113.9"]
        check_ip_health()
        states = [self.state(key) for key in ("spamhaus", "psbl", "spamcop")]
        self.assertEqual(states, ["unknown"] * 3)

    def test_a_policy_entry_is_no_warning(self):
        self.lists.on["spamhaus", PANEL] = ["127.0.0.10"]
        check_ip_health()
        self.assertEqual(self.state(ip=PANEL), "policy")
        self.assertContains(self.client.get(self.URL), "Not for direct sending")
        self.assertNotContains(self.client.get("/console/"), "is on a spam list")

    def test_addresses_follow_the_servers(self):
        self.client.post(self.URL, {"ip": "9.9.9.9", "note": "Second line"})
        self.hosts["mail.x.test"] = None  # DNS is down: forget nothing
        check_ip_health()
        self.assertEqual(WatchedIP.objects.count(), 3)
        self.server.is_active = False
        self.server.save()
        check_ip_health()
        ips = set(WatchedIP.objects.values_list("ip", flat=True))
        self.assertEqual(ips, {PANEL, "9.9.9.9"})

    def test_adding_and_removing_by_hand(self):
        page = self.client.post(self.URL, {"ip": "192.168.1.4"})
        self.assertContains(page, "not on the internet")
        page = self.client.post(self.URL, {"ip": "9.9.9.9", "note": "Second line"}, follow=True)
        self.assertContains(page, "9.9.9.9 is added and checked")
        mine, found = WatchedIP.objects.get(ip="9.9.9.9"), WatchedIP.objects.get(ip=MAIL)
        self.assertEqual(self.client.post(f"{self.URL}{found.pk}/remove/").status_code, 404)
        self.client.post(f"{self.URL}{mine.pk}/remove/")
        self.assertFalse(WatchedIP.objects.filter(pk=mine.pk).exists())

    def test_check_now_cannot_be_hammered(self):
        self.client.post(f"{self.URL}check/")
        with mock.patch.object(blocklists, "check_all") as again:
            page = self.client.post(f"{self.URL}check/", follow=True)
        again.assert_not_called()
        self.assertContains(page, "Checked a moment ago")

    def test_companies_see_nothing_of_it(self):
        self.lists.on["spamhaus", MAIL] = ["127.0.0.2"]
        check_ip_health()
        company = Company.objects.create(name="A")
        owner = User.objects.create_user("o@x.test", "pw-Long-77", role="owner", company=company)
        self.client.force_login(owner)
        self.assertNotContains(self.client.get("/app/"), "spam list")
        self.assertIn(self.client.get(reverse("console:ip_health")).status_code, (302, 403, 404))
