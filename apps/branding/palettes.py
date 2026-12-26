"""The colour engine. This is the only file that holds colour values.

A palette is four colours. Everything else (hover states, text on each surface, dark mode)
is worked out from them, and text is adjusted until it is readable. So a company can pick
a pale yellow brand colour and still get readable buttons and links.
"""

from dataclasses import dataclass
from functools import lru_cache

WHITE = "#ffffff"
BLACK = "#000000"
INK = "#1b2230"
READABLE = 4.5  # WCAG AA for normal text
VISIBLE = 3.0  # WCAG AA for field outlines


@dataclass(frozen=True)
class Palette:
    side: str
    main: str
    soft: str
    page: str


PALETTES = {
    "postal": ("Postal", Palette("#14213d", "#c2410c", "#fdebe1", "#f6f7fa")),
    "lagoon": ("Lagoon", Palette("#0b3b40", "#0f766e", "#ddf3ef", "#f4f9f8")),
    "orchard": ("Orchard", Palette("#23351f", "#a15c07", "#fbefd3", "#f8f8f2")),
    "plum": ("Plum", Palette("#3b1535", "#b0246b", "#fbe4ef", "#faf6f9")),
    "graphite": ("Graphite", Palette("#1f2328", "#1d5fbf", "#e2ecfb", "#f5f6f8")),
}
DEFAULT = "postal"

STATUS_LIGHT = {
    "ok": "#17653a",
    "ok-soft": "#def3e5",
    "warn": "#7a4b00",
    "warn-soft": "#fdf0cf",
    "bad": "#a3221c",
    "bad-soft": "#fde6e4",
    "shade": "rgba(12, 18, 32, 0.5)",
    "shadow": "rgba(12, 18, 32, 0.16)",
    "plate": WHITE,
}
STATUS_DARK = {
    "ok": "#8fdcae",
    "ok-soft": "#163a26",
    "warn": "#f3cd7c",
    "warn-soft": "#43320f",
    "bad": "#ffb0a8",
    "bad-soft": "#4d1f1c",
    "shade": "rgba(0, 0, 0, 0.6)",
    "shadow": "rgba(0, 0, 0, 0.5)",
    "plate": WHITE,
}


def _rgb(colour):
    return tuple(int(colour[i : i + 2], 16) for i in (1, 3, 5))


def luminance(colour):
    channels = [c / 255 for c in _rgb(colour)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(one, two):
    light, dark = sorted((luminance(one), luminance(two)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def mix(colour, other, amount):
    """`amount` of `other` stirred into `colour`: 0 keeps it, 1 replaces it."""
    pairs = zip(_rgb(colour), _rgb(other), strict=True)
    return "#" + "".join(f"{round(a + (b - a) * amount):02x}" for a, b in pairs)


def text_on(background):
    """White where it reads well, else ink, else pure black, which then always does."""
    for colour in (WHITE, INK):
        if contrast(colour, background) >= READABLE:
            return colour
    return BLACK


def readable(colour, backgrounds, toward, target=READABLE):
    """The nearest shade of `colour` that is readable on every background."""
    for step in range(21):
        shade = mix(colour, toward, step / 20)
        if all(contrast(shade, background) >= target for background in backgrounds):
            return shade
    return toward


def _sidebar(side):
    on_side = text_on(side)
    away = BLACK if on_side == WHITE else WHITE
    active = mix(side, on_side, 0.1)
    if contrast(on_side, active) < READABLE:
        active = mix(side, away, 0.12)
    return {
        "side": side,
        "side-active": active,
        "side-text": readable(mix(on_side, side, 0.22), [side, active], on_side),
        "on-side": on_side,
    }


def _main(main):
    on_main = text_on(main)
    return {
        "main": main,
        "main-hover": mix(main, BLACK if on_main == WHITE else WHITE, 0.14),
        "on-main": on_main,
    }


@lru_cache(maxsize=256)
def light_tokens(palette):
    surfaces = [palette.page, WHITE]
    return {
        **_sidebar(palette.side),
        **_main(palette.main),
        "main-text": readable(palette.main, [*surfaces, palette.soft], BLACK),
        "soft": palette.soft,
        "on-soft": readable(mix(palette.main, BLACK, 0.4), [palette.soft], BLACK),
        "page": palette.page,
        "card": WHITE,
        "line": mix(palette.page, INK, 0.1),
        "field-line": readable("#98a0b0", surfaces, BLACK, VISIBLE),
        "text": INK,
        "text-muted": readable("#5b6475", surfaces, BLACK),
        **STATUS_LIGHT,
    }


@lru_cache(maxsize=256)
def dark_tokens(palette):
    page = mix("#0f1217", palette.side, 0.12)
    card = mix("#191d24", palette.side, 0.12)
    soft = mix(card, palette.main, 0.22)
    surfaces = [page, card]
    return {
        **_sidebar(mix("#090b0f", palette.side, 0.25)),
        **_main(palette.main),
        "main-text": readable(palette.main, [*surfaces, soft], WHITE),
        "soft": soft,
        "on-soft": readable(mix(palette.main, WHITE, 0.55), [soft], WHITE),
        "page": page,
        "card": card,
        "line": mix(card, WHITE, 0.12),
        "field-line": readable("#6b7484", surfaces, WHITE, VISIBLE),
        "text": "#e8ebf1",
        "text-muted": readable("#a0a8b7", surfaces, WHITE),
        **STATUS_DARK,
    }


def problems(palette):
    """Choices no adjustment can rescue: the panel puts dark text straight onto these two."""
    found = {}
    for name in ("page", "soft"):
        if contrast(INK, getattr(palette, name)) < 7:
            found[name] = "Choose a lighter colour, so dark text on it stays easy to read."
    return found


def theme_css(palette, font, radius):
    def block(tokens, scheme):
        return f"color-scheme:{scheme};" + "".join(f"--{k}:{v};" for k, v in tokens.items())

    light = block(light_tokens(palette), "light")
    dark = block(dark_tokens(palette), "dark")
    return (
        f":root{{--font:{font};--radius:{radius}}}"
        f":root,.always-light{{{light}}}"
        f':root[data-theme="dark"]{{{dark}}}'
        f'@media (prefers-color-scheme:dark){{:root[data-theme="system"]{{{dark}}}}}'
    )
