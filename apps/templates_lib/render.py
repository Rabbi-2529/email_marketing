"""Turning a clean design into an email.

Email programs are old: Outlook on Windows ignores most modern CSS. So the layout is made
of tables, every style is written on the element itself, and media queries only improve it
for programs that understand them (phones and dark mode).

An email is compiled once per campaign, then filled in per person, which is only a text
replacement. That keeps 50,000 emails fast.
"""

import re
from dataclasses import dataclass
from html import unescape

from django.conf import settings
from django.core import signing
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from apps.branding.fonts import CORNERS, FONTS
from apps.branding.palettes import Palette, contrast, dark_tokens, light_tokens, mix, text_on

from .blocks import moment
from .details import fill_html, fill_text, in_links

WIDTH = 600
CLIPPED_AT = 102 * 1024  # Gmail hides the rest of a longer email
COUNTDOWN_SALT = "countdown"


@dataclass
class Look:
    """The company's colours and logo, as emails use them."""

    name: str
    logo_url: str
    font: str
    radius: str
    light: dict
    dark: dict
    plain: bool = False

    @classmethod
    def of(cls, company, branding, options=None):
        options = options or {}
        base = branding.colours
        palette = Palette(
            base.side,
            options.get("accent") or base.main,
            base.soft,
            options.get("back") or base.page,
        )
        return cls(
            name=branding.display_name or company.name,
            logo_url=settings.SITE_URL + branding.logo.url if branding.logo else "",
            font=FONTS[branding.font].css,
            radius=CORNERS[branding.corners][1],
            light=light_tokens(palette),
            dark=dark_tokens(palette),
            plain=options.get("style") == "plain",
        )


@dataclass
class Compiled:
    subject: str
    top: str
    parts: list  # (segment id or None, html, text)
    bottom: str

    def fill(self, values, segments=None):
        """(subject, html, text) for one person. `segments` are the ids they belong to;
        None shows every block, for previews."""
        chosen = [p for p in self.parts if segments is None or p[0] is None or p[0] in segments]
        html = fill_html(self.top + "".join(p[1] for p in chosen) + self.bottom, values)
        text = "\n\n".join(filter(None, (fill_text(p[2], values).strip() for p in chosen)))
        return fill_text(self.subject, values), html, text


def compile_email(design, *, subject, preheader, look, pictures, our_name="", preview=False,
                  dark=None):  # fmt: skip
    """`our_name` adds our small line at the end. `preview` marks the blocks for the editor
    and shows gaps where pictures are missing. `dark` forces dark or light; None leaves it to
    the reader's device, as every sent email must."""
    pen = Pen(look, pictures, preview)
    parts = []
    for block in design["blocks"]:
        html, text = getattr(pen, block["type"])(block)
        if block["type"] == "footer" and our_name:
            html += pen.row(pen.small(format_html("Sent with {}", our_name)), "0 32px 24px")
            text += f"\nSent with {our_name}"
        if preview:
            html = format_html('<tbody data-block="{}">{}</tbody>', block["id"], html)
        parts.append((block["segment"], str(html), text))
    return Compiled(subject, _top(look, subject, preheader, dark), parts, _bottom(look))


# --- The page around the blocks ---------------------------------------------

MSO_OPEN = mark_safe(
    f'<!--[if mso]><table role="presentation" width="{WIDTH}" align="center" cellpadding="0" '
    'cellspacing="0" border="0"><tr><td><![endif]-->'
)
MSO_CLOSE = mark_safe("<!--[if mso]></td></tr></table><![endif]-->")


def _dark_css(look):
    t = look.dark
    outer = t["card"] if look.plain else t["page"]
    return (
        f".page{{background:{outer}!important}}.card{{background:{t['card']}!important;"
        f"border-color:{t['line']}!important}}.tx,.tx p,.tx li{{color:{t['text']}!important}}"
        f".mu,.mu p,.mu a{{color:{t['text-muted']}!important}}"
        f".ln{{color:{t['main-text']}!important}}.so{{background:{t['soft']}!important}}"
        f".os,.os p{{color:{t['on-soft']}!important}}.li{{border-color:{t['line']}!important}}"
    )


def _top(look, subject, preheader, dark):
    t = look.light
    css = {None: "@media (prefers-color-scheme:dark){%s}", True: "%s", False: ""}[dark]
    css = css and css % _dark_css(look)
    schemes = {None: "light dark", True: "dark", False: "light"}[dark]
    style = (
        "body{margin:0;padding:0;-webkit-text-size-adjust:100%}img{border:0;display:block}"
        "table{border-collapse:separate}.tx p{margin:0 0 12px}.tx p:last-child{margin-bottom:0}"
        "@media (max-width:620px){.pad{padding-left:20px!important;padding-right:20px!important}"
        ".col{display:block!important;width:100%!important;box-sizing:border-box}"
        ".big{font-size:26px!important}.outer{padding:0!important}}" + css
    )
    outer = t["card"] if look.plain else t["page"]
    frame = "" if look.plain else f"border:1px solid {t['line']};border-radius:{look.radius};"
    # The spaces stop inboxes from showing the first line of the email after the preheader.
    spacer = mark_safe("&#847;&zwnj;&nbsp;" * 60)
    return format_html(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="{}">'
        '<meta name="supported-color-schemes" content="{}">'
        '<meta name="format-detection" content="telephone=no,date=no,address=no">'
        "<title>{}</title><style>{}</style></head>"
        '<body class="page" style="margin:0;background:{}">'
        '<div style="display:none;max-height:0;overflow:hidden;mso-hide:all">{}{}</div>'
        '<table role="presentation" class="page" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" bgcolor="{}" style="background:{}"><tr><td class="outer" align="center" '
        'style="padding:{}">{}'
        '<table role="presentation" class="card" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" bgcolor="{}" style="max-width:{}px;background:{};{}overflow:hidden">',
        schemes,
        schemes,
        subject,
        mark_safe(style),
        outer,
        preheader,
        spacer,
        outer,
        outer,
        "8px" if look.plain else "28px 12px",
        MSO_OPEN,
        t["card"],
        WIDTH,
        t["card"],
        frame,
    )


def _bottom(look):
    return format_html("</table>{}</td></tr></table></body></html>", MSO_CLOSE)


# --- The blocks -------------------------------------------------------------


class Pen:
    """One method per block. Each returns (html rows, plain text)."""

    def __init__(self, look, pictures, preview):
        self.look, self.pictures, self.preview = look, pictures, preview
        self.t = look.light

    # Pieces the blocks share

    def row(self, content, padding="12px 32px", align="left", back="", soft=False):
        colour = self.t["soft"] if soft else back
        return format_html(
            '<tr><td class="pad{}" align="{}"{} style="padding:{};{}font-family:{}">{}</td></tr>',
            " so" if soft else "",
            align,
            format_html(' bgcolor="{}"', colour) if colour else "",
            padding,
            f"background:{colour};" if colour else "",
            self.look.font,
            content,
        )

    def words(self, content, size=16, colour="", cls="tx", weight=400, extra=""):
        return format_html(
            '<div class="{}" style="font-family:{};font-size:{}px;line-height:{}px;color:{};'
            'font-weight:{};{}">{}</div>',
            cls,
            self.look.font,
            size,
            round(size * (1.3 if size > 20 else 1.6)),
            colour or self.t["text"],
            weight,
            extra,
            content,
        )

    def small(self, content):
        return self.words(content, 13, self.t["text-muted"], "mu", extra="text-align:center;")

    def rich(self, html, colour=""):
        """Styles the few tags the editor can make, since Outlook needs them on each one."""
        colour = colour or self.t["text"]
        link = colour if colour != self.t["text"] else self.t["main-text"]
        html = html.replace("<p>", '<p style="margin:0 0 12px">')
        html = re.sub(r"<(ul|ol)>", r'<\1 style="margin:0 0 12px;padding-left:24px">', html)
        html = re.sub(
            r'<a href="([^"]*)">',
            lambda m: f'<a class="ln" href="{in_links(m[1])}" style="color:{link}">',
            html,
        )
        return mark_safe(html)

    def button_html(self, text, link, colour="", align="center", small=False):
        """A coloured cell with a link inside: the kind of button Outlook also draws."""
        back = colour or self.t["main"]
        return format_html(
            '<table role="presentation" align="{}" cellpadding="0" cellspacing="0" border="0" '
            'style="{}"><tr><td align="center" bgcolor="{}" style="background:{};'
            'border-radius:{}"><a href="{}" style="display:inline-block;padding:{};'
            "font-family:{};font-size:{}px;line-height:20px;font-weight:600;color:{};"
            'text-decoration:none">{}</a></td></tr></table>',
            align,
            "margin:0 auto" if align == "center" else "",
            back,
            back,
            self.look.radius,
            in_links(link or "#"),
            "9px 18px" if small else "13px 28px",
            self.look.font,
            14 if small else 16,
            text_on(back),
            text,
        )

    def image(self, pk, alt, width, link="", rounded=True):
        picture = self.pictures.get(pk)
        if picture is None:
            return self.gap(width) if self.preview else ""
        width = min(width, picture.width or width)
        tag = format_html(
            '<img src="{}" alt="{}" width="{}" style="display:block;width:100%;max-width:{}px;'
            'height:auto;margin:0 auto;{}">',
            picture.url,
            alt,
            width,
            width,
            f"border-radius:{self.look.radius}" if rounded else "",
        )
        return format_html('<a href="{}">{}</a>', in_links(link), tag) if link else tag

    def gap(self, width):
        return format_html(
            '<div class="so os" style="max-width:{}px;margin:0 auto;padding:44px 8px;'
            'background:{};color:{};border-radius:{};text-align:center;font-size:14px">'
            "Add a picture</div>",
            width,
            self.t["soft"],
            self.t["on-soft"],
            self.look.radius,
        )

    # Blocks

    def backing(self, b):
        """(background, writing, css class) of a block with a tone or its own colour."""
        t = self.t
        back = b["back"] or {"main": t["main"], "dark": t["side"]}.get(b["tone"], "")
        if back:
            return back, text_on(back), ""
        return ("", t["on-soft"], "os") if b["tone"] == "soft" else ("", t["text"], "tx")

    def header(self, b):
        back, ink, cls = self.backing(b)
        name = self.words(self.look.name, 20, ink, cls, 700)
        logo = ""
        if self.look.logo_url and b["show"] != "name":
            logo = format_html(
                '<img src="{}" alt="{}" height="48" style="display:inline-block;height:48px;'
                'width:auto;max-width:240px">',
                self.look.logo_url,
                self.look.name,
            )
        both = format_html("{}{}", logo, name)
        content = both if b["show"] == "both" or not logo else logo
        return self.row(content, "26px 32px", b["align"], back, cls == "os"), self.look.name

    def hero(self, b):
        back, ink, cls = self.backing(b)
        content = [self.words(b["title"], 32, ink, f"{cls} big", 700)]
        if b["text"]:
            text = self.rich(b["text"], ink)
            content.append(
                self.words(text, 17, ink, f"tx {cls}" if cls else "", 400, "padding-top:12px;")
            )
        if b["button"]:
            content.append(mark_safe('<div style="height:22px;line-height:22px">&nbsp;</div>'))
            # On a dark or similar background the button turns light, so it still stands out.
            hidden = back and contrast(back, self.t["main"]) < 3
            colour = ink if hidden else ""
            content.append(self.button_html(b["button"], b["link"], colour, b["align"]))
        rows = self.row(
            format_html_join("", "{}", ((c,) for c in content)),
            "40px 32px", b["align"], back, soft=not back and b["tone"] == "soft",
        )  # fmt: skip
        picture = self.image(b["picture"], b["alt"], WIDTH, b["link"], rounded=False)
        if b["picture"] and picture:
            rows = self.row(picture, "0") + rows
        return rows, _join(b["title"], plain_text(b["text"]), _action(b))

    def text(self, b):
        content = self.words(self.rich(b["text"]), extra=f"text-align:{b['align']};")
        return self.row(content, "14px 32px", b["align"]), plain_text(b["text"])

    def picture(self, b):
        width = 536 if b["size"] == "full" else 268
        content = self.image(b["picture"], b["alt"], width, b["link"])
        return self.row(content, align="center") if content else "", _join(
            b["alt"], in_links(b["link"])
        )

    def button(self, b):
        content = self.button_html(b["button"], b["link"], b["colour"], b["align"])
        return self.row(content, "14px 32px", b["align"]), _action(b)

    def products(self, b):
        columns = int(b["columns"])
        width = (WIDTH - 48) // columns
        rows = []
        for start in range(0, len(b["items"]), columns):
            cells = [self._product(item, width) for item in b["items"][start : start + columns]]
            while len(cells) < columns:
                cells.append(format_html('<td class="col" width="{}">&nbsp;</td>', width))
            rows.append(
                format_html("<tr>{}</tr>", format_html_join("", "{}", ((c,) for c in cells)))
            )
        table = format_html(
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
            "{}</table>",
            format_html_join("", "{}", ((r,) for r in rows)),
        )
        text = "\n\n".join(
            _join(f"{i['name']} {i['price']}".strip(), _action(i)) for i in b["items"]
        )
        return self.row(table, "12px 24px") if rows else "", text

    def _product(self, item, width):
        price = self.words(item["price"], 16, weight=700) if item["price"] else ""
        if item["was"]:
            price = format_html(
                '{}<div class="mu" style="font-size:14px;color:{};text-decoration:line-through">'
                "{}</div>",
                price,
                self.t["text-muted"],
                item["was"],
            )
        button = ""
        if item["button"]:
            button = format_html(
                '<div style="height:10px;line-height:10px">&nbsp;</div>{}',
                self.button_html(item["button"], item["link"], small=True),
            )
        return format_html(
            '<td class="col" width="{}" align="center" valign="top" style="padding:8px;'
            'font-family:{}">{}{}{}{}</td>',
            width,
            self.look.font,
            self.image(item["picture"], item["name"], width - 16, item["link"]),
            self.words(item["name"], 16, extra="padding-top:10px;"),
            price,
            button,
        )

    def coupon(self, b):
        t = self.t
        box = format_html(
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
            '<tr><td class="so" align="center" bgcolor="{}" style="background:{};padding:22px;'
            'border:2px dashed {};border-radius:{}">{}{}{}</td></tr></table>',
            t["soft"],
            t["soft"],
            t["main"],
            self.look.radius,
            self.words(b["title"], 15, t["on-soft"], "os"),
            self.words(b["code"], 28, t["on-soft"], "os", 700, "letter-spacing:3px;padding:6px 0;"),
            self.words(b["note"], 13, t["on-soft"], "os") if b["note"] else "",
        )
        return self.row(box), _join(b["title"], b["code"], b["note"])

    def countdown(self, b):
        title = self.words(b["title"], 15, self.t["on-soft"], "os", 600)
        if not b["ends"]:
            return self.row(title, "22px 32px", "center", soft=True), b["title"]
        ends = moment(b["ends"])
        when = f"{ends.day} {ends:%b %Y, %H:%M}"
        code = signing.dumps(
            [b["ends"], self.t["soft"], self.t["on-soft"]], salt=COUNTDOWN_SALT, compress=True
        )
        image = format_html(
            '<img src="{}/countdown/{}.png" alt="{}" width="360" height="90" '
            'style="display:block;width:100%;max-width:360px;height:auto;margin:8px auto 0">',
            settings.SITE_URL,
            code,
            f"Ends {when}",
        )
        # Kept light in dark mode, because the picture is.
        inside = format_html(
            '<div style="font-family:{};font-size:15px;font-weight:600;color:{}">{}</div>{}',
            self.look.font,
            self.t["on-soft"],
            b["title"],
            image,
        )
        return self.row(inside, "22px 32px", "center", self.t["soft"]), f"{b['title']} {when}"

    def video(self, b):
        picture = self.image(b["picture"], b["title"], 536, b["link"]) if b["picture"] else ""
        found = re.search(r"(?:youtu\.be/|[?&]v=|/shorts/|/embed/)([\w-]{11})", b["link"])
        if not picture and found and re.match(r"https?://(www\.|m\.)?youtu", b["link"]):
            picture = format_html(
                '<a href="{}"><img src="https://i.ytimg.com/vi/{}/hqdefault.jpg" alt="{}" '
                'width="480" style="display:block;width:100%;max-width:480px;height:auto;'
                'margin:0 auto;border-radius:{}"></a>',
                b["link"],
                found[1],
                b["title"],
                self.look.radius,
            )
        content = format_html(
            '{}<div style="height:14px;line-height:14px">&nbsp;</div>{}',
            picture or (self.gap(480) if self.preview else ""),
            self.button_html(f"▶ {b['title']}", b["link"]),
        )
        return self.row(content, align="center"), _join(b["title"], in_links(b["link"]))

    def social(self, b):
        links = [i for i in b["items"] if i["link"] or self.preview]
        content = format_html_join(
            "",
            '<a class="ln" href="{}" style="display:inline-block;padding:4px 10px;color:{};'
            'font-size:15px;font-weight:600">{}</a>',
            ((in_links(i["link"] or "#"), self.t["main-text"], i["name"]) for i in links),
        )
        text = "\n".join(f"{i['name']}: {in_links(i['link'])}" for i in links)
        return self.row(content, align="center") if links else "", text

    def divider(self, b):
        line = format_html(
            '<div class="li" style="border-top:1px solid {};font-size:0;line-height:0">'
            "&nbsp;</div>",
            mix(self.t["line"], self.t["text"], 0.06),
        )
        return self.row(line, "14px 32px"), "----------"

    def footer(self, b):
        muted = self.t["text-muted"]
        extra = self.words(self.rich(b["text"], muted), 13, muted, "mu") if b["text"] else ""
        content = format_html(
            '{}<div class="mu" style="font-size:13px;line-height:21px;color:{}">{}<br>{}<br>'
            '<a href="{}" style="color:{}">Unsubscribe</a></div>',
            extra,
            muted,
            self.look.name,
            b["address"],
            "{{unsubscribe_url}}",
            muted,
        )
        text = _join(
            plain_text(b["text"]), self.look.name, b["address"], "Unsubscribe: {{unsubscribe_url}}"
        )
        return self.row(content, "24px 32px", "center"), text


# --- The plain text version -------------------------------------------------


def _join(*lines):
    return "\n".join(line for line in lines if line)


def _action(item):
    return (
        f"{item['button']}: {in_links(item['link'])}" if item.get("button") and item["link"] else ""
    )


HREF = re.compile(r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
NAME = re.compile(r"/?[a-zA-Z][a-zA-Z0-9]*")
UNSEEN = ("style", "script", "title")


def plain_text(html):
    """What a person would read. Goes over the text once, so no input can make it slow."""
    out, href, unseen, at = [], "", "", 0
    while at < len(html):
        start = html.find("<", at)
        if start < 0:
            start = len(html)
        if start > at and not unseen:
            out.append(unescape(html[at:start]))
        if html.startswith("<!--", start):
            end = html.find("-->", start)
            at = end + 3 if end >= 0 else len(html)
            continue
        end = html.find(">", start)
        if end < 0:
            break
        tag, at = html[start + 1 : end], end + 1
        name = NAME.match(tag)
        name = name[0].lower() if name else ""
        if unseen:
            unseen = "" if name == f"/{unseen}" else unseen
        elif name in UNSEEN:
            unseen = name
        elif name == "a":
            link = HREF.search(tag)
            href = unescape(link[1] or link[2] or "") if link else ""
        elif name == "/a" and href:
            out.append(f" ({in_links(href)})")
            href = ""
        elif name == "li":
            out.append("- ")
        elif name in ("br", "/p", "/li", "/ul", "/ol", "/div", "/tr", "/h1", "/h2", "/h3"):
            out.append("\n")
    return "".join(out).strip()
