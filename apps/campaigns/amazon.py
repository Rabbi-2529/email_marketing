"""Bounces and spam reports from Amazon SES, which arrive as signed notifications (SNS)."""

import base64
import json
import re
import urllib.error
import urllib.request

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from django.core.cache import cache

from .returns import Report

# Anyone can post to us and name an address to fetch, so only Amazon's own are allowed.
AMAZON = re.compile(r"https://sns\.[a-z0-9-]+\.amazonaws\.com(?:\.cn)?/[^\s@\\]*\Z")
SIGNED = {
    "Notification": ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type"),
    "SubscriptionConfirmation": (
        "Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type",
    ),
}  # fmt: skip


class Refused(Exception):
    pass


def _fetch(url):
    if not AMAZON.match(url):
        raise Refused("Not an Amazon address.")
    try:
        with urllib.request.urlopen(url, timeout=10) as answer:  # noqa: S310 (checked above)
            return answer.read(100_000)
    except (urllib.error.URLError, OSError) as error:
        raise Refused("Amazon did not answer.") from error


def _certificate(url):
    key = f"sns-certificate:{url}"[:200]
    if (found := cache.get(key)) is None:
        found = _fetch(url)
        cache.set(key, found, 24 * 3600)
    return x509.load_pem_x509_certificate(found)


def read(body, topic):
    """The notice inside, once it is certain that Amazon sent it, about our topic."""
    try:
        notice = json.loads(body)
        kind = notice["Type"]
        if not topic or notice["TopicArn"] != topic:
            raise Refused("Another topic.")
        text = "".join(f"{name}\n{notice[name]}\n" for name in SIGNED[kind] if name in notice)
        algorithm = hashes.SHA256() if notice["SignatureVersion"] == "2" else hashes.SHA1()  # noqa: S303
        key = _certificate(notice["SigningCertURL"]).public_key()
        key.verify(base64.b64decode(notice["Signature"]), text.encode(), PKCS1v15(), algorithm)
    except (ValueError, KeyError, TypeError, AttributeError, InvalidSignature) as error:
        raise Refused("Not a genuine notice.") from error
    return notice


def confirm(notice):
    """Amazon asks once whether we want these notices."""
    _fetch(notice["SubscribeURL"])


def reports(notice):
    try:
        event = json.loads(notice["Message"])
        kind = event.get("eventType") or event.get("notificationType")
        code = event["mail"]["tags"]["ref"][0].replace("_", ".", 1)
        if kind == "Bounce":
            bounce = event["bounce"]
            people = bounce.get("bouncedRecipients") or [{}]
            text = people[0].get("diagnosticCode") or bounce.get("bounceSubType", "")
            return [Report(code, "bounce", text[:300], bounce["bounceType"] == "Permanent")]
        if kind == "Complaint":
            if event["complaint"].get("complaintFeedbackType") == "not-spam":
                return []
            return [Report(code, "complaint")]
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        pass  # a test notice, or about an email that was no campaign
    return []
