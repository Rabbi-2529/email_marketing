"""The Send Email page: type or upload addresses, write, send. One page, one button.

It makes an ordinary campaign, so the pace, the limits, the blocked list, the reports and the
unsubscribe link are the same as everywhere.
"""

import re
from dataclasses import dataclass, field
from itertools import islice

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.text import slugify

from apps.contacts.importer import GUESSES
from apps.contacts.models import Contact, Suppression, clean_email
from apps.contacts.reader import FileProblem, check_file, rows
from apps.contacts.values import as_text
from apps.templates_lib.blocks import new_block

from .models import Recipient

MOST_TYPED = 10_000
MOST_IN_FILE = 50_000
BATCH = 2000
LONGEST = 400  # letters of a name and its address
TAKEN = {"email", "company", "unsubscribe_url"}


@dataclass
class People:
    """{email: {details}} and what was left out."""

    found: dict = field(default_factory=dict)
    wrong: list = field(default_factory=list)
    repeated: int = 0
    columns: list = field(default_factory=list)

    def add(self, email, values):
        email = clean_email(email)
        try:
            validate_email(email)
        except ValidationError:
            self.wrong.append(email[:80] or "(empty)")
            return
        if len(email) > 254:
            self.wrong.append(email[:80])
        elif email in self.found:
            self.repeated += 1
        else:
            self.found[email] = values

    def left_out(self, blocked):
        """In words, for the person who sent it."""
        parts = [
            f"{number:,} {word}"
            for number, word in (
                (len(self.wrong), "not an email address"),
                (self.repeated, "repeated"),
                (blocked, "blocked or unsubscribed"),
            )
            if number
        ]
        return f"Left out: {', '.join(parts)}." if parts else ""


def typed(text):
    """One address on each line. Commas and `Nadia <nadia@example.com>` work too."""
    people = People()
    for part in re.split(r"[\n\r,;]+", text):
        part = part.strip()
        if not part:
            continue
        name, email = "", part
        if len(part) <= LONGEST and part.endswith(">") and "<" in part:
            name, _, email = part[:-1].rpartition("<")
            name = name.strip().strip('"').strip()
        people.add(email[:LONGEST], {"first_name": name[:100]} if name else {})
        if len(people.found) > MOST_TYPED:
            raise FileProblem(f"That is more than {MOST_TYPED:,} addresses. Use a file instead.")
    return people


def columns_of(heading):
    """[{"title", "key"}]: the key is what goes between {{ }}. The email column has none."""
    standard = {alias: name for name, aliases in GUESSES.items() for alias in aliases}
    columns, used = [], set(TAKEN)
    for number, cell in enumerate(heading, 1):
        title = as_text(cell)
        plain = title.lower().replace("_", " ").strip()
        key = standard.get(plain, "")
        if key == "email" and not any(c["is_email"] for c in columns):
            columns.append({"title": title, "key": "", "is_email": True})
            continue
        key = key if key and key not in used else slugify(title).replace("-", "_")[:40]
        key = key or f"column_{number}"
        while key in used:
            key = f"{key}_{number}"
        used.add(key)
        columns.append({"title": title or f"Column {number}", "key": key, "is_email": False})
    return columns


def look_at(upload):
    """What the page shows after a file is chosen."""
    reader = rows(upload, check_file(upload))
    heading = next(reader, None)
    if not heading:
        raise FileProblem("The first row must hold the column names.")
    columns = columns_of(heading)
    samples = [row for row in islice(reader, 20) if row]
    if not samples:
        raise FileProblem("The file has column names but no rows below them.")
    for index, column in enumerate(columns):
        cells = [as_text(row[index]) for row in samples if index < len(row)]
        column["sample"] = cells[0][:60] if cells else ""
        column["looks"] = sum("@" in cell for cell in cells)
    email = next((i for i, c in enumerate(columns) if c["is_email"]), None)
    if email is None and max(c["looks"] for c in columns):
        email = max(range(len(columns)), key=lambda i: columns[i]["looks"])
    return {
        "columns": [{k: c[k] for k in ("title", "key", "sample")} for c in columns],
        "email": email,
        "rows": len(samples) + sum(1 for row in reader if row),
    }


def from_file(upload, column):
    """Every row of the file. `column` is the number of the one with the addresses."""
    reader = rows(upload, check_file(upload))
    columns = columns_of(next(reader, None) or [])
    if not 0 <= column < len(columns):
        raise FileProblem("Choose which column holds the email address.")
    people = People(columns=[c["key"] for c in columns if c["key"]])
    for number, row in enumerate(reader):
        if number >= MOST_IN_FILE:
            raise FileProblem(
                f"The file has more than {MOST_IN_FILE:,} rows. Import it under Contacts, then "
                "send to that group."
            )
        if row:
            values = {
                c["key"]: as_text(cell)[:500]
                for c, cell in zip(columns, row, strict=False)
                if c["key"] and as_text(cell)
            }
            people.add(as_text(row[column]) if column < len(row) else "", values)
    return people


def put_on_list(campaign, people):
    """Write the recipients. Returns how many were left out because they are blocked."""
    emails, blocked = list(people.found), 0
    for start in range(0, len(emails), BATCH):
        part = emails[start : start + BATCH]
        refused = set(Suppression.objects.filter(email__in=part).values_list("email", flat=True))
        known = dict(Contact.objects.filter(email__in=part).values_list("email", "pk"))
        Recipient.objects.bulk_create(
            Recipient(
                campaign=campaign, email=email, contact_id=known.get(email),
                values=people.found[email],
            )
            for email in part
            if email not in refused
        )  # fmt: skip
        blocked += len(refused)
    return blocked


def same_people(campaign):
    """Those of an earlier sending, for sending again."""
    people = People(columns=campaign.columns)
    people.found = {
        email: values or {}
        for email, values in campaign.recipients.order_by("pk").values_list("email", "values")
    }
    return people


def write(content, *, plain, address, button="", link=""):
    """The design of an email typed on the page."""
    blocks = [] if plain else [new_block("header")]
    blocks.append(new_block("text", text=content, **({"align": "left"} if plain else {})))
    if button:
        blocks.append(new_block("button", button=button, link=link))
    blocks.append(new_block("footer", address=address))
    return {"settings": {"style": "plain" if plain else "card"}, "blocks": blocks}


def read_back(design):
    """The fields of the page from such a design, or None if it is another kind."""
    blocks = {b["type"]: b for b in design.get("blocks", [])}
    if len(blocks) != len(design.get("blocks", [])) or not {"text"} <= blocks.keys() <= {
        "header", "text", "button", "footer",
    }:  # fmt: skip
        return None
    button = blocks.get("button", {})
    return {
        "content": blocks["text"]["text"],
        "look": "plain" if design.get("settings", {}).get("style") == "plain" else "designed",
        "button": button.get("button", ""),
        "link": button.get("link", ""),
    }
