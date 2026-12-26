"""The DNS records a domain needs, and checking whether they are there."""

from dataclasses import dataclass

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


def lookup(host, kind):
    """The values at a DNS name. An empty list means there surely are none."""
    resolver = dns.resolver.Resolver(configure=not settings.DNS_SERVERS)
    if settings.DNS_SERVERS:
        resolver.nameservers = settings.DNS_SERVERS
    resolver.lifetime = 6
    try:
        answer = resolver.resolve(host, kind)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except dns.exception.DNSException as error:
        raise DnsDown(host) from error
    if kind == "MX":
        return [f"{r.preference} {r.exchange.to_text(omit_final_dot=True)}" for r in answer]
    return [b"".join(r.strings).decode("utf-8", "replace") for r in answer]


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
