"""DKIM signatures. The same result as `dkim.sign`, several times faster, which matters
when a campaign signs every email by itself."""

import base64
import hashlib
import re
from functools import lru_cache

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from django.utils import timezone

SIGNED = (
    "From", "To", "Subject", "Date", "Message-ID", "Reply-To", "MIME-Version", "Content-Type",
    "List-Unsubscribe", "List-Unsubscribe-Post",
)  # fmt: skip


@lru_cache(maxsize=64)
def _load(pem):
    return serialization.load_pem_private_key(pem.encode(), None)


def _relax_header(name, value):
    value = re.sub(rb"[ \t]+", b" ", value.replace(b"\r\n", b"")).strip()
    return name.lower().strip() + b":" + value + b"\r\n"


def _relax_body(body):
    lines = re.sub(rb"[ \t]+\r\n", b"\r\n", re.sub(rb"[ \t]+", b" ", body)).rstrip(b"\r\n ")
    return lines + b"\r\n" if lines else b""


def sign(raw, domain):
    """`raw` with a DKIM-Signature on top."""
    head, _, body = raw.partition(b"\r\n\r\n")
    headers = {}
    for line in re.split(rb"\r\n(?![ \t])", head):
        name, _, value = line.partition(b":")
        headers[name.strip().lower()] = _relax_header(name, value)
    names = [name for name in SIGNED if name.lower().encode() in headers]
    digest = base64.b64encode(hashlib.sha256(_relax_body(body)).digest()).decode()
    field = (
        f"v=1; a=rsa-sha256; c=relaxed/relaxed; d={domain.name}; s={domain.selector};\r\n"
        f" t={int(timezone.now().timestamp())}; h={':'.join(names)};\r\n bh={digest};\r\n b="
    ).encode()
    signed = b"".join(headers[name.lower().encode()] for name in names)
    signed += _relax_header(b"DKIM-Signature", field).rstrip(b"\r\n")
    signature = _load(domain.private_key).sign(signed, padding.PKCS1v15(), hashes.SHA256())
    text = base64.b64encode(signature).decode()
    folded = "\r\n ".join(text[i : i + 72] for i in range(0, len(text), 72))
    return b"DKIM-Signature: " + field + folded.encode() + b"\r\n" + raw
