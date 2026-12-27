"""Looks up the addresses our emails come from on the public spam lists.

A list is a DNS zone: 192.0.2.1 is on it when 1.2.0.192.<zone> exists. Every list must hold
127.0.0.2 and never 127.0.0.1, so both are asked first. A list that fails that is broken or
refuses us, and then we say so instead of calling an address clean.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

import dns.exception
import dns.resolver
from django.conf import settings
from django.db.models import F
from django.utils import timezone

from .dnscheck import _resolver
from .models import SendingServer, SystemEmail, WatchedIP

CLEAN, LISTED, POLICY, UNKNOWN = "clean", "listed", "policy", "unknown"
MUST_HAVE, MUST_NOT_HAVE = "127.0.0.2", "127.0.0.1"


@dataclass(frozen=True)
class SpamList:
    key: str
    name: str
    zone: str
    link: str  # its page about removal
    removal: str
    servers: tuple = ()  # asked directly, because it refuses the big public DNS services
    policy: tuple = ()  # answers that are no complaint about spam

    def link_for(self, ip):
        return self.link.format(ip=ip)


LISTS = (
    SpamList(
        "spamhaus",
        "Spamhaus",
        "zen.spamhaus.org",
        "https://check.spamhaus.org/results/?query={ip}",
        "The most important one. Fix the cause, then ask for removal on its page. It is free.",
        servers=tuple(f"{letter}.gns.spamhaus.org" for letter in "abcde"),
        policy=("127.0.0.10", "127.0.0.11"),
    ),
    SpamList(
        "barracuda",
        "Barracuda",
        "b.barracudacentral.org",
        "https://www.barracudacentral.org/rbl/removal-request",
        "Fill in its form. It usually answers within a day. It is free.",
    ),
    SpamList(
        "spamcop",
        "SpamCop",
        "bl.spamcop.net",
        "https://www.spamcop.net/bl.shtml?{ip}",
        "It goes away by itself about a day after the last complaint.",
    ),
    SpamList(
        "psbl",
        "PSBL",
        "psbl.surriel.com",
        "https://psbl.org/listing?ip={ip}",
        "Its page has a removal button. It is free.",
    ),
    SpamList(
        "uceprotect",
        "UCEPROTECT",
        "dnsbl-1.uceprotect.net",
        "https://www.uceprotect.net/en/rblcheck.php?ipr={ip}",
        "It goes away by itself after seven quiet days. You do not need to pay.",
    ),
)


class NoAnswer(Exception):
    pass


def _servers(one):
    """The addresses of the servers of a list that must be asked directly."""
    if not one.servers or settings.DNS_SERVERS:
        return []
    found = []
    for server in one.servers:
        try:
            found += [answer.address for answer in _resolver(3).resolve(server, "A")]
        except dns.exception.DNSException:
            continue
    return list(dict.fromkeys(found))


def _ask(one, ip, servers):
    """The answers of a list about an address. An empty list means it is not there."""
    resolver = _resolver(4)
    if servers:
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = servers
        # Some of them never answer some networks, so go on to the next one quickly.
        resolver.timeout, resolver.lifetime = 1, 10
    name = ".".join(reversed(ip.split("."))) + f".{one.zone}."
    for last in (False, True):  # one lost packet is no reason to know nothing until tomorrow
        try:
            return [answer.address for answer in resolver.resolve(name, "A")]
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []
        except dns.exception.DNSException as error:
            if last or servers:
                raise NoAnswer(one.name) from error


def _state(one, answers):
    # 127.255.255.x is how a list says "I do not answer you", and anything outside 127 is a lie.
    if any(a.startswith("127.255.") or not a.startswith("127.") for a in answers):
        return UNKNOWN
    if not answers:
        return CLEAN
    return POLICY if set(answers) <= set(one.policy) else LISTED


def look_up(ips, ask=None):
    """{ip: {list key: state}}, asking everything at the same time."""
    ask = ask or _ask
    servers = {one.key: _servers(one) for one in LISTS}

    def state(job):
        one, ip = job
        try:
            return _state(one, ask(one, ip, servers[one.key]))
        except NoAnswer:
            return UNKNOWN

    jobs = [(one, ip) for one in LISTS for ip in (MUST_HAVE, MUST_NOT_HAVE, *ips)]
    with ThreadPoolExecutor(12) as pool:
        found = dict(zip(jobs, pool.map(state, jobs), strict=True))
    works = {
        one.key: found[one, MUST_HAVE] == LISTED and found[one, MUST_NOT_HAVE] == CLEAN
        for one in LISTS
    }
    return {
        ip: {one.key: found[one, ip] if works[one.key] else UNKNOWN for one in LISTS} for ip in ips
    }


def _addresses(host):
    """The public addresses of a host. Raises NoAnswer when DNS does not say."""
    try:
        found = [str(ip_address(host))]
    except ValueError:
        try:
            found = [answer.address for answer in _resolver(6).resolve(host, "A")]
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []
        except dns.exception.DNSException as error:
            raise NoAnswer(host) from error
    return [ip for ip in found if ip_address(ip).version == 4 and ip_address(ip).is_global]


def find_ours(addresses=None):
    """Keeps the list of addresses the same as the servers root has set up."""
    addresses = addresses or _addresses
    hosts = [
        (server.host, server.name)
        for server in SendingServer.objects.filter(is_active=True, kind=SendingServer.Kind.SMTP)
    ]
    if mailbox := SystemEmail.current():
        hosts.append((mailbox.host, "Password emails"))
    hosts.append((urlsplit(settings.SITE_URL).hostname or "", "This panel"))
    found, sure = {}, True
    for host, label in hosts:
        try:
            for ip in addresses(host) if host else []:
                labels = found.setdefault(ip, [])
                if label not in labels:
                    labels.append(label)
        except NoAnswer:
            sure = False
    for ip, labels in found.items():
        WatchedIP.objects.update_or_create(ip=ip, defaults={"used_by": ", ".join(labels)[:300]})
    if sure:
        gone = WatchedIP.objects.exclude(ip__in=found)
        gone.filter(is_manual=False).delete()
        gone.update(used_by="")


def check_all(ask=None, addresses=None):
    """Looks every address up and remembers since when it is listed."""
    find_ours(addresses)
    watched = list(WatchedIP.objects.all())
    if not watched:
        return
    found, now = look_up([one.ip for one in watched], ask), timezone.now()
    for one in watched:
        results = {}
        for key, state in found[one.ip].items():
            old = one.results.get(key, {})
            if state == UNKNOWN and old.get("state") == LISTED:
                results[key] = old  # no answer today does not mean it is off the list
            else:
                since = old.get("since") if old.get("state") == state else now.isoformat()
                results[key] = {"state": state, "since": since}
        is_listed = any(result["state"] == LISTED for result in results.values())
        one.results, one.checked_at = results, now
        one.listed_since = (one.listed_since or now) if is_listed else None
        one.save(update_fields=["results", "checked_at", "listed_since", "updated_at"])


def watched():
    """Every address with what each list says, the listed ones first."""
    rows = list(WatchedIP.objects.order_by(F("listed_since").asc(nulls_last=True), "ip"))
    for row in rows:
        row.lists = [
            {
                "list": one,
                "state": row.results.get(one.key, {}).get("state", UNKNOWN),
                "link": one.link_for(row.ip),
            }
            for one in LISTS
        ]
        row.bad = sum(item["state"] == LISTED for item in row.lists)
        row.unsure = sum(item["state"] == UNKNOWN for item in row.lists)
    return rows
