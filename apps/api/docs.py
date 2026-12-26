"""The documentation, made from the code itself, so it cannot fall behind."""

import json
import re
from functools import lru_cache

from django.conf import settings
from django.utils.html import escape
from django.utils.safestring import mark_safe
from drf_spectacular.generators import SchemaGenerator

ROOT = "/api/v1/root/"
ORDER = ("Emails", "Contacts", "Lists", "Tags", "Segments", "Designs", "Campaigns", "Automations",
         "Webhooks", "Account", "Packages", "Companies")  # fmt: skip
METHODS = ("get", "post", "put", "patch", "delete")


@lru_cache(maxsize=2)
def schema(for_root=False):
    """The OpenAPI description, for one audience."""
    found = SchemaGenerator().get_schema(request=None, public=True)
    found["paths"] = {
        path: value for path, value in found["paths"].items() if path.startswith(ROOT) == for_root
    }
    return found


@lru_cache(maxsize=2)
def sections(for_root=False):
    """[{"title", "slug", "calls": [...]}] as shown on the page."""
    found, whole = {}, schema(for_root)
    for path, methods in whole["paths"].items():
        for method in METHODS:
            if method in methods:
                call = _call(path, method, methods[method], whole)
                found.setdefault(methods[method]["tags"][0], []).append(call)
    return [
        {"title": title, "slug": title.lower().replace(" ", "-"), "calls": calls}
        for title, calls in sorted(found.items(), key=lambda one: ORDER.index(one[0]))
    ]


def _call(path, method, spec, whole):
    body = spec.get("requestBody", {}).get("content", {}).get("application/json", {})
    example = next((e["value"] for e in body.get("examples", {}).values()), None)
    answer = {}
    for code in sorted(spec["responses"]):
        content = spec["responses"][code].get("content", {}).get("application/json")
        if content:
            answer = content["schema"]
            break
    return {
        "title": spec["operationId"],
        "slug": spec["operationId"].lower().replace(" ", "-").replace(",", ""),
        "method": method.upper(),
        "path": path,
        "about": _marked(spec.get("description", "")),
        "fields": _fields(body.get("schema", {}), whole),
        "answer": _fields(answer, whole),
        "is_list": answer.get("type") == "array",
        "curl": curl(method, path, example),
    }


def _marked(text):
    """`word` is shown as code."""
    return mark_safe(re.sub(r"`([^`]+)`", r"<code>\1</code>", escape(text)))


def _real(part, whole):
    while "$ref" in part or len(part.get("allOf", [])) == 1:
        ref = part.get("$ref") or part["allOf"][0].get("$ref")
        part = whole["components"]["schemas"][ref.rpartition("/")[2]]
    return part


KINDS = {"integer": "number", "boolean": "true or false", "object": "object", "string": "text"}
FORMATS = {"email": "email address", "date-time": "date and time", "date": "date",
           "binary": "file"}  # fmt: skip


def _kind(part, whole):
    part = _real(part, whole)
    if part.get("type") == "array":
        return f"list of {_kind(part['items'], whole)}s".replace("true or falses", "flags")
    if "enum" in part:
        return "one of " + ", ".join(str(one) for one in part["enum"] if one)
    return FORMATS.get(part.get("format"), KINDS.get(part.get("type"), "any"))


def _fields(part, whole):
    part = _real(part, whole)
    if part.get("type") == "array":
        part = _real(part["items"], whole)
    needed = part.get("required", [])
    rows = [
        {
            "name": name,
            "kind": _kind(value, whole),
            "needed": name in needed,
            "about": _marked(value.get("description", "")),
        }
        for name, value in part.get("properties", {}).items()
    ]
    return sorted(rows, key=lambda row: not row["needed"])


def curl(method, path, example):
    path = path.replace("{id}", "12").replace("{uid}", "4f1c0b7e9a2d5c3f8e60")
    lines = [f"curl {settings.SITE_URL}{path}", '-H "Authorization: Bearer $EMAIL_KEY"']
    if method != "get" and (example is not None or method != "post"):
        lines[0] = f"curl -X {method.upper()} {settings.SITE_URL}{path}"
    if example is not None:
        text = json.dumps(example, indent=2, ensure_ascii=False).replace("'", "'\\''")
        lines += ['-H "Content-Type: application/json"', f"-d '{text}'"]
    return " \\\n  ".join(lines)


def first_email():
    return f'''import json, os, urllib.request

request = urllib.request.Request(
    "{settings.SITE_URL}/api/v1/messages",
    data=json.dumps({{
        "to": "nadia@example.com",
        "subject": "Your order A-1042 is on its way",
        "html": "<p>It arrives tomorrow.</p>",
        "reference": "A-1042",
    }}).encode(),
    headers={{
        "Authorization": "Bearer " + os.environ["EMAIL_KEY"],
        "Content-Type": "application/json",
        "Idempotency-Key": "order-A-1042-shipped",
    }},
)
print(json.load(urllib.request.urlopen(request)))'''


CHECK = '''import hashlib, hmac, time

def is_genuine(secret, header, body):
    """body: the bytes exactly as they arrived, before reading them as JSON."""
    parts = dict(part.split("=", 1) for part in header.split(","))
    if abs(time.time() - int(parts["t"])) > 300:
        return False  # an old request, sent again by someone else
    good = hmac.new(secret.encode(), parts["t"].encode() + b"." + body, hashlib.sha256)
    return hmac.compare_digest(good.hexdigest(), parts["v1"])'''

EVENTS = """{
  "events": [
    {
      "id": "evt_5d1f0c9ab37e42f08a61b2c4",
      "type": "delivered",
      "created_at": "2027-01-04T09:30:12+00:00",
      "data": {
        "email": "nadia@example.com",
        "message": {"id": "4f1c0b7e9a2d5c3f8e60", "reference": "A-1042"},
        "campaign": null
      }
    }
  ]
}"""
