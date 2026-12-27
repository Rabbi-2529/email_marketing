"""The DNS records a domain needs, and checking whether they are there."""

from dataclasses import dataclass
from ipaddress import ip_address

import dns.exception
import dns.resolver
from django.conf import settings

OK, MISSING, WRONG, UNKNOWN = "ok", "missing", "wrong", "unknown"


class DnsDown(Exception):
    """No answer. Says nothing about whether the record exists."""


@dataclass(frozen=True)
class Record:
    key: str
    title: str
    why: str
    kind: str
    host: str
    value: str


def records_for(domain):
    records = [
        Record(
            "dkim",
            "Signature (DKIM)",
            "Proves your emails are really yours and were not changed on the way.",
            "TXT",
            f"{domain.selector}._domainkey.{domain.name}",
            f"v=DKIM1; k=rsa; p={domain.public_key}",
        )
    ]
    server = domain.server
    if server.spf_part:
        why = "Allows our server to send for you."
        if not server.return_host:
            why += (
                " If this name already has a record that starts with v=spf1, do not add a second. "
                f"Put {server.spf_part} into yours, just before the last part."
            )
        records.append(
            Record(
                "spf",
                "Permission (SPF)",
                why,
                "TXT",
                # SPF is checked where returned emails go. See mail.return_path().
                domain.return_domain if server.return_host else domain.name,
                f"v=spf1 {server.spf_part} ~all",
            )
        )
    if server.return_host:
        records.append(
            Record(
                "mx",
                "Returned emails",
                "Lets us see which addresses do not work, and stop emailing them.",
                "MX",
                domain.return_domain,
                f"10 {server.return_host}",
            )
        )
    records.append(
        Record(
            "dmarc",
            "Policy (DMARC)",
            "Gmail and Yahoo expect it from everyone who sends in bulk. "
            "If you have one already, keep yours.",
            "TXT",
            f"_dmarc.{domain.name}",
            "v=DMARC1; p=none",
        )
    )
    return records


def _resolver(lifetime):
    resolver = dns.resolver.Resolver(configure=not settings.DNS_SERVERS)
    if settings.DNS_SERVERS:
        resolver.nameservers = settings.DNS_SERVERS
    resolver.lifetime = lifetime
    return resolver


def _own_servers(host):
    """The addresses of the servers that hold this name's zone."""
    usual = _resolver(3)
    zone = dns.resolver.zone_for_name(host, resolver=usual, lifetime=3)
    addresses = []
    for server in list(usual.resolve(zone, "NS"))[:3]:
        try:
            addresses += [answer.address for answer in usual.resolve(server.target, "A")]
        except dns.exception.DNSException:
            continue
    # A domain's owner decides what is here, so never let it point into our own network.
    public = [text for text in addresses if ip_address(text).is_global]
    return [text for text in public if not ip_address(text).is_multicast][:4]


def _values(resolver, host, kind):
    answer = resolver.resolve(host, kind)
    if kind == "MX":
        return [f"{r.preference} {r.exchange.to_text(omit_final_dot=True)}" for r in answer]
    return [b"".join(r.strings).decode("utf-8", "replace") for r in answer]


def lookup(host, kind):
    """The values at a DNS name. An empty list means there surely are none.

    The domain's own servers are asked first. Others remember for up to a day that a record was
    missing, so somebody who has just added it would be told it is not there."""
    try:
        direct = dns.resolver.Resolver(configure=False)
        direct.nameservers = _own_servers(host)
        direct.lifetime = 4
        if direct.nameservers:
            return _values(direct, host, kind)
    except dns.exception.DNSException:
        pass  # not there, or they do not answer us: the usual way decides
    try:
        return _values(_resolver(6), host, kind)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except dns.exception.DNSException as error:
        raise DnsDown(host) from error


def check(domain, lookup=None):
    """{record key: {"state": ..., "found": ...}} for every record."""
    lookup = lookup or globals()["lookup"]
    result = {}
    for record in records_for(domain):
        try:
            state, found = CHECKS[record.key](record, domain, lookup)
        except DnsDown:
            state, found = UNKNOWN, ""
        result[record.key] = {"state": state, "found": found[:300]}
    return result


def _tags(text):
    pairs = (part.partition("=") for part in text.split(";"))
    return {key.strip().lower(): "".join(value.split()) for key, _, value in pairs if key.strip()}


def _dkim(record, domain, lookup):
    found = lookup(record.host, "TXT")
    if any(_tags(text).get("p") == domain.public_key for text in found):
        return OK, ""
    return (WRONG, found[0]) if found else (MISSING, "")


def _spf(record, domain, lookup):
    found = [text for text in lookup(record.host, "TXT") if text.lower().startswith("v=spf1")]
    if len(found) > 1:  # mail servers then ignore all of them
        return WRONG, "There is more than one SPF record. Keep only one."
    needed = set(domain.server.spf_part.lower().split())
    if found and needed <= set(found[0].lower().split()):
        return OK, ""
    return (WRONG, found[0]) if found else (MISSING, "")


def _mx(record, domain, lookup):
    found = lookup(record.host, "MX")
    hosts = [text.split(" ", 1)[1].lower().rstrip(".") for text in found]
    if domain.server.return_host.lower() in hosts:
        return OK, ""
    return (WRONG, ", ".join(found)) if found else (MISSING, "")


def _dmarc(record, domain, lookup):
    """A subdomain is covered by the policy of the domain above it."""
    labels = domain.name.split(".")
    for start in range(len(labels) - 1):
        host = "_dmarc." + ".".join(labels[start:])
        found = [
            t for t in lookup(host, "TXT") if t.lower().replace(" ", "").startswith("v=dmarc1")
        ]
        if len(found) > 1:
            return WRONG, "There is more than one DMARC record. Keep only one."
        if found:
            valid = _tags(found[0]).get("p", "").lower() in ("none", "quarantine", "reject")
            return (OK, "") if valid else (WRONG, found[0])
    return MISSING, ""


CHECKS = {"dkim": _dkim, "spf": _spf, "mx": _mx, "dmarc": _dmarc}
