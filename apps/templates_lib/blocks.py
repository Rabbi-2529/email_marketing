"""What an email can be built from, and checking what the browser sends.

The editor draws its forms from BLOCKS, so a new block only needs an entry here and a
function in render.py.
"""

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import nh3
from django.utils import timezone

from apps.contacts.models import Segment

from . import details
from .models import Picture

MAX_BLOCKS = 60
COLOUR = re.compile(r"\A#[0-9a-fA-F]{6}\Z")
LINK = re.compile(r"\A(https?://[^\s/?#]+\S*|mailto:[^\s@]+@\S+|tel:[+0-9 ()-]+)\Z", re.I)
RICH_TAGS = {"p", "br", "strong", "b", "em", "i", "u", "a", "ul", "ol", "li"}


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "line"  # line, rich, link, picture, colour, choice, moment or items
    start: object = ""
    choices: tuple = ()
    fields: tuple = ()
    most: int = 0
    help: str = ""


@dataclass(frozen=True)
class Block:
    label: str
    fields: tuple = field(default=())


def choice(name, label, *options):
    return Field(name, label, "choice", options[0][0], options)


ALIGN = choice("align", "Position", ("center", "Centre"), ("left", "Left"))
BACK = Field("back", "Other background", "colour")


def tone(*order):
    """Backgrounds that follow the company's colours, even if those change later."""
    names = {"white": "White", "soft": "Soft", "main": "Main colour", "dark": "Dark"}
    return choice("tone", "Background", *((key, names[key]) for key in order))


BLOCKS = {
    "header": Block(
        "Header",
        (
            choice("show", "Show", ("logo", "Logo"), ("name", "Name"), ("both", "Both")),
            ALIGN,
            tone("white", "soft", "main", "dark"),
            BACK,
        ),
    ),
    "hero": Block(
        "Big heading",
        (
            Field("title", "Heading", start="Write a heading"),
            Field("text", "Text", "rich"),
            Field("button", "Button text"),
            Field("link", "Button link", "link"),
            Field("picture", "Picture", "picture"),
            Field("alt", "Picture description", help="Read out loud to people who cannot see it."),
            ALIGN,
            tone("soft", "main", "dark", "white"),
            BACK,
        ),
    ),
    "text": Block("Text", (Field("text", "Text", "rich", "<p>Write something here.</p>"), ALIGN)),
    "picture": Block(
        "Picture",
        (
            Field("picture", "Picture", "picture"),
            Field("alt", "Description", help="Read out loud to people who cannot see it."),
            Field("link", "Opens this link", "link"),
            choice("size", "Size", ("full", "Full width"), ("half", "Half width")),
        ),
    ),
    "button": Block(
        "Button",
        (
            Field("button", "Text", start="Shop now"),
            Field("link", "Link", "link"),
            ALIGN,
            Field("colour", "Colour", "colour"),
        ),
    ),
    "products": Block(
        "Products",
        (
            choice("columns", "In a row", ("2", "2"), ("3", "3"), ("1", "1")),
            Field(
                "items",
                "Products",
                "items",
                most=12,
                fields=(
                    Field("picture", "Picture", "picture"),
                    Field("name", "Name", start="Product name"),
                    Field("price", "Price"),
                    Field("was", "Old price"),
                    Field("button", "Button text", start="Buy"),
                    Field("link", "Link", "link"),
                ),
            ),
        ),
    ),
    "coupon": Block(
        "Coupon",
        (
            Field("title", "Heading", start="Your discount code"),
            Field("code", "Code", start="SAVE10"),
            Field("note", "Small print"),
        ),
    ),
    "countdown": Block(
        "Countdown",
        (
            Field("title", "Heading", start="Offer ends in"),
            Field("ends", "Ends", "moment", help="Shows the time left when the email is opened."),
        ),
    ),
    "video": Block(
        "Video",
        (
            Field("link", "Video link", "link", help="A YouTube picture is added by itself."),
            Field("title", "Title", start="Watch the video"),
            Field("picture", "Own picture", "picture"),
        ),
    ),
    "social": Block(
        "Social links",
        (
            Field(
                "items",
                "Links",
                "items",
                most=8,
                fields=(
                    choice(
                        "name",
                        "Page",
                        *(
                            (name, name)
                            for name in (
                                "Facebook", "Instagram", "YouTube", "WhatsApp", "LinkedIn",
                                "TikTok", "X", "Website",
                            )
                        ),
                    ),
                    Field("link", "Link", "link"),
                ),
            ),
        ),
    ),
    "divider": Block("Line"),
    "footer": Block(
        "Footer",
        (
            Field("address", "Your postal address", help="The law in many countries requires it."),
            Field("text", "Extra text", "rich"),
        ),
    ),
}  # fmt: skip

SETTINGS = (
    choice("style", "Style", ("card", "Card on a background"), ("plain", "Plain, like a letter")),
    Field("accent", "Buttons and links", "colour"),
    Field("back", "Background", "colour"),
)


class DesignError(ValueError):
    """The design is not something our editor could have made."""


def new_block(kind, **values):
    block = {"id": uuid.uuid4().hex[:12], "type": kind, "segment": None}
    for spec in BLOCKS[kind].fields:
        block[spec.name] = values.pop(spec.name, [] if spec.kind == "items" else spec.start)
        if spec.kind == "items":
            block[spec.name] = [
                {f.name: item.get(f.name, f.start) for f in spec.fields}
                for item in block[spec.name]
            ]
    if values:
        raise TypeError(f"{kind} has no {', '.join(values)}")
    return block


def clean_text(text, limit=20_000):
    """Formatted text with only our few tags. Everything else is taken out."""
    return nh3.clean(
        str(text)[:limit],
        tags=RICH_TAGS,
        attributes={"a": {"href"}},
        url_schemes={"http", "https", "mailto", "tel"},
        link_rel=None,
    )


def clean_link(text):
    """Returns a usable link, or an empty string."""
    text = str(text).strip()[:2000]
    if "unsubscribe_url" in text and text != "{{unsubscribe_url}}":
        return ""  # inside another address, that address would learn it
    if text and re.match(r"\A[\w-]+(\.[\w-]+)+([/?#]|\Z)", text):
        text = f"https://{text}"
    return text if LINK.match(text) else ""


class Cleaner:
    """Turns whatever arrives into a safe design, and lists what the writer should fix."""

    def __init__(self, columns=()):
        """`columns`: more details that only this sending has, from its own file."""
        self.known = {**details.available(), **dict.fromkeys(columns, "")}
        self.pictures = {}
        self.segments = dict(Segment.objects.values_list("pk", "name"))
        self.problems = []
        self.block_id = ""

    def problem(self, text):
        self.problems.append({"block": self.block_id, "text": text})

    def design(self, design):
        if not isinstance(design, dict) or not isinstance(design.get("blocks"), list):
            raise DesignError("This is not an email design.")
        if len(design["blocks"]) > MAX_BLOCKS:
            raise DesignError(f"Use {MAX_BLOCKS} blocks or fewer.")
        settings = design.get("settings")
        settings = settings if isinstance(settings, dict) else {}
        result = {"settings": self.values(SETTINGS, settings), "blocks": []}
        self._load_pictures(design["blocks"])
        footers = []
        for block in design["blocks"]:
            clean = self.block(block)
            (footers if clean["type"] == "footer" else result["blocks"]).append(clean)
        # Every email has exactly one footer, at the end, because it holds the unsubscribe link.
        footer = footers[0] if footers else new_block("footer")
        footer["segment"] = None
        self.block_id = footer["id"]
        if not footer["address"]:
            self.problem("Footer: add your postal address.")
        if not result["blocks"]:
            self.block_id = ""
            self.problem("The email is empty. Add a block.")
        result["blocks"].append(footer)
        return result

    def block(self, block):
        if not isinstance(block, dict) or block.get("type") not in BLOCKS:
            raise DesignError("The design has a block we do not know.")
        kind = block["type"]
        ident = str(block.get("id", ""))
        self.block_id = ident if re.match(r"\A[a-z0-9]{6,20}\Z", ident) else uuid.uuid4().hex[:12]
        segment = block.get("segment")
        if segment is not None and segment not in self.segments:
            self.problem("The segment this block was shown to no longer exists.")
            # Kept as impossible rather than shown to everyone.
            segment = 0
        self.label = BLOCKS[kind].label
        values = self.values(BLOCKS[kind].fields, block)
        self._missing(kind, values)
        return {"id": self.block_id, "type": kind, "segment": segment, **values}

    def _load_pictures(self, blocks):
        """All in one query, and only this company's."""
        wanted = set()
        for block in blocks:
            if isinstance(block, dict):
                items = block.get("items") if isinstance(block.get("items"), list) else []
                for holder in (block, *items):
                    if isinstance(holder, dict) and type(holder.get("picture")) is int:
                        wanted.add(holder["picture"])
        self.pictures = {p.pk: p for p in Picture.objects.filter(pk__in=wanted)}

    def values(self, fields, given):
        return {spec.name: self.value(spec, given.get(spec.name, spec.start)) for spec in fields}

    def value(self, spec, value):
        if spec.kind == "items":
            items = value if isinstance(value, list) else []
            return [self.values(spec.fields, i) for i in items[: spec.most] if isinstance(i, dict)]
        if spec.kind == "picture":
            return value if type(value) is int and value in self.pictures else ""
        text = value if isinstance(value, str) else ""
        if spec.kind == "choice":
            return text if text in dict(spec.choices) else spec.start
        if spec.kind == "colour":
            return text.lower() if COLOUR.match(text) else ""
        if spec.kind == "moment":
            try:
                return datetime.strptime(text[:16], "%Y-%m-%dT%H:%M").strftime("%Y-%m-%dT%H:%M")
            except ValueError:
                return ""
        if spec.kind == "link":
            clean = clean_link(text)
            if text.strip() and not clean:
                self.problem(f"{self.label}: “{text[:60]}” is not a web address.")
        elif spec.kind == "rich":
            clean = clean_text(text)
        else:
            clean = " ".join(text.split())[:300]
        for name in details.unknown(clean, self.known):
            self.problem(f"{self.label}: there is no detail called {name}.")
        return clean

    def _missing(self, kind, values):
        """Things that are allowed while writing, but would look broken in an inbox."""
        for holder in (values, *values.get("items", [])):
            if holder.get("button") and not holder.get("link"):
                self.problem(f"{self.label}: the button “{holder['button']}” has no link.")
        if kind in ("picture", "hero") and values["picture"] and not values["alt"]:
            self.problem(f"{self.label}: describe the picture.")
        if kind == "picture" and not values["picture"]:
            self.problem("Picture: choose a picture.")
        if kind == "video" and not values["link"]:
            self.problem("Video: add the video link.")
        if kind == "social" and not any(item["link"] for item in values["items"]):
            self.problem("Social links: add at least one link.")
        if kind == "products" and not values["items"]:
            self.problem("Products: add a product.")
        if kind == "countdown":
            if not values["ends"]:
                self.problem("Countdown: choose when it ends.")
            elif moment(values["ends"]) <= timezone.now():
                self.problem("Countdown: this time has already passed.")


def moment(text):
    return timezone.make_aware(datetime.strptime(text, "%Y-%m-%dT%H:%M"))


def clean_subject(cleaner, subject, preheader):
    cleaner.block_id = ""
    cleaner.label = "Subject"
    line = Field("subject", "Subject")
    subject, preheader = cleaner.value(line, subject)[:200], cleaner.value(line, preheader)[:200]
    if not subject:
        cleaner.problem("Write a subject.")
    return subject, preheader


def schema():
    """The editor's forms."""

    def describe(spec):
        return {
            "name": spec.name,
            "label": spec.label,
            "kind": spec.kind,
            "start": spec.start,
            "choices": spec.choices,
            "fields": [describe(f) for f in spec.fields],
            "most": spec.most,
            "help": spec.help,
        }

    return {
        "blocks": {
            kind: {"label": block.label, "fields": [describe(f) for f in block.fields]}
            for kind, block in BLOCKS.items()
        },
        "settings": [describe(f) for f in SETTINGS],
    }
