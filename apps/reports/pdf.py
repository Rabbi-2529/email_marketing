"""PDF reports in the company's own colours."""

import logging
from pathlib import Path

from django.conf import settings
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.errors import FPDFException

from apps.branding.palettes import light_tokens

# The first pair that exists is used. All of them have both Latin and Bangla letters, or are
# joined by one that has: the letters missing in one font come from the next.
FONTS = (
    ("C:/Windows/Fonts/Nirmala.ttf", "C:/Windows/Fonts/NirmalaB.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
     "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf",
     "/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
)  # fmt: skip
logging.getLogger("fontTools").setLevel(logging.ERROR)  # it lists every table it leaves out
WIDTH = 180  # A4 with 15 mm at both sides


def _rgb(colour):
    return tuple(int(colour[i : i + 2], 16) for i in (1, 3, 5))


class Paper(FPDF):
    def __init__(self, look, name, title, sub):
        super().__init__(format="A4")
        self.t = light_tokens(look.colours)
        self.name, self.logo = name, look.logo
        self.set_margins(15, 15)
        self.set_auto_page_break(True, 18)
        self.set_title(title)
        self._fonts()
        self.add_page()
        self._heading(title, sub)

    def _fonts(self):
        found = []
        for number, pair in enumerate((*settings.PDF_FONTS, *FONTS)):
            if all(Path(path).exists() for path in pair):
                family = f"f{number}"
                self.add_font(family, "", pair[0])
                self.add_font(family, "B", pair[1])
                found.append(family)
        self.family = found[0] if found else "helvetica"
        self.is_plain = not found
        self.set_fallback_fonts(found[1:], exact_match=False)
        if found:
            self.set_text_shaping(True)

    def ink(self, name):
        self.set_text_color(*_rgb(self.t[name]))

    def fill(self, name):
        self.set_fill_color(*_rgb(self.t[name]))

    def words(self, text, size=10, bold=False, colour="text", width=0, align="L", height=None,
              stay=False):  # fmt: skip
        """One line, cut short if it does not fit."""
        self.set_font(self.family, "B" if bold else "", size)
        self.ink(colour)
        if self.is_plain:  # without a real font only Latin letters exist
            text = text.encode("latin-1", "replace").decode("latin-1")
        room = (width or self.epw) - 2
        while text and self.get_string_width(text) > room:
            text = text.removesuffix("…")[:-1] + ("" if self.is_plain else "…")
            if text == "…":
                break
        place = {} if stay else {"new_x": XPos.LMARGIN, "new_y": YPos.NEXT}
        if stay:
            place = {"new_x": XPos.RIGHT, "new_y": YPos.TOP}
        self.cell(width, height or size * 0.55, text, align=align, **place)

    def _heading(self, title, sub):
        self.fill("side")
        self.rect(0, 0, self.w, 30, style="F")
        self.fill("main")
        self.rect(0, 30, self.w, 1.4, style="F")
        left = 15
        if self.logo:
            try:
                self.fill("plate")
                self.rect(15, 7, 16, 16, style="F", round_corners=True, corner_radius=2)
                self.image(self.logo.path, 16.5, 8.5, 13, 13, keep_aspect_ratio=True)
                left = 35
            except (OSError, ValueError, FPDFException):
                left = 15
        self.set_xy(left, 8)
        self.words(title, 16, True, "on-side", width=self.w - left - 15)
        self.set_x(left)
        self.words(f"{self.name}, {sub}", 10, False, "side-text", width=self.w - left - 15)
        self.set_y(40)

    def footer(self):
        self.set_y(-12)
        self.words(f"{self.name}, page {self.page_no()}", 8, colour="text-muted", align="C")

    def section(self, text, room=60):
        """A heading that never stays alone at the bottom of a page."""
        if self.will_page_break(room):
            self.add_page()
        self.ln(4)
        self.words(text, 12, True)
        self.ln(2)

    def tiles(self, tiles):
        """[(label, value, small text)] in rows of three."""
        wide, high = (WIDTH - 8) / 3, 21
        for number, (label, value, small) in enumerate(tiles):
            if number % 3 == 0:
                top = self.get_y() + (4 if number else 0)
            x = 15 + number % 3 * (wide + 4)
            self.fill("page")
            self.rect(x, top, wide, high, style="F", round_corners=True, corner_radius=2)
            for y, text, size, bold, colour in (
                (2.5, label, 9, False, "text-muted"),
                (7.5, value, 15, True, "text"),
                (15.5, small, 8, False, "text-muted"),
            ):
                self.set_xy(x + 2, top + y)
                self.words(text, size, bold, colour, width=wide - 4)
            self.set_xy(15, top + high)
        self.ln(2)

    def chart(self, chart):
        if chart.is_empty:
            return
        self.section(chart.title)
        left, top, wide, high = 27, self.get_y(), WIDTH - 12, 36
        self.set_draw_color(*_rgb(self.t["line"]))
        self.set_line_width(0.2)
        for at, text in chart.ticks:
            y = top + high * (1 - at / 100)
            self.line(left, y, left + wide, y)
            self.set_xy(15, y - 2)
            self.words(text, 7.5, colour="text-muted", width=11, align="R", height=4)
        slot = wide / len(chart.bars)
        thick = min(slot * 0.72, 9)
        self.fill("main-text")
        for number, bar in enumerate(chart.bars):
            tall = high * bar.height / 100
            x = left + slot * number + (slot - thick) / 2
            if tall:
                self.rect(x, top + high - tall, thick, tall, style="F")
        for number, bar in enumerate(chart.bars):
            if bar.named:
                self.set_xy(left + slot * number + slot / 2 - 11, top + high + 1)
                self.words(bar.label, 7.5, colour="text-muted", width=22, align="C", height=4)
        self.set_xy(15, top + high + 7)

    def table(self, heads, rows, widths):
        """The first column is text, the others are numbers."""

        def line(cells, bold, colour):
            for number, (text, width) in enumerate(zip(cells, widths, strict=True)):
                self.words(str(text), 8.5, bold, colour, width, "R" if number else "L", 7, True)
            self.ln(7)
            self.set_draw_color(*_rgb(self.t["line"]))
            self.line(15, self.get_y(), 15 + sum(widths), self.get_y())

        line(heads, True, "text-muted")
        for row in rows:
            if self.will_page_break(7):
                self.add_page()
                line(heads, True, "text-muted")
            line(row, False, "text")

    def done(self):
        return bytes(self.output())
