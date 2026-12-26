"""Column charts, worked out here and drawn by ui/chart.html and pdf.py alike.

One chart shows one measure, so no second colour is ever needed and any brand colour works.
"""

from dataclasses import dataclass
from math import ceil, floor, log10

MOST_LABELS = 7


@dataclass
class Bar:
    label: str
    value: float
    text: str
    height: float  # percent of the plot
    named: bool  # whether its label is written under the axis
    late: bool  # in the right half, so its note opens to the left


@dataclass
class Chart:
    title: str
    headline: str
    bars: list
    ticks: list  # [(percent from the bottom, text)]
    summary: str  # read aloud instead of the picture

    @property
    def is_empty(self):
        return not any(bar.value for bar in self.bars)


def round_up(value):
    """The next friendly number: 1, 2, 5, 10, 20, 50..."""
    if value <= 0:
        return 1
    size = 10 ** floor(log10(value))
    return next(step * size for step in (1, 2, 5, 10) if step * size >= value)


def columns(title, points, *, headline="", percent=False, show=None):
    """`points` is [(label, value)]."""
    show = show or ((lambda v: f"{v:.1f}%") if percent else (lambda v: f"{v:,.0f}"))
    top = round_up(max((value for _, value in points), default=0))
    if percent:
        top = min(top, 100)
    elif top < 2:
        top = 2  # half an email makes no sense on the scale
    step = ceil(len(points) / MOST_LABELS) or 1
    bars = [
        Bar(
            label, value, show(value), round(100 * value / top, 2),
            named=number % step == 0, late=number >= len(points) / 2,
        )
        for number, (label, value) in enumerate(points)
    ]  # fmt: skip
    ends = {0: 0, 50: top / 2, 100: top}
    short = (lambda v: f"{v:g}%") if percent else (lambda v: _short(v))
    best = max(bars, key=lambda bar: bar.value, default=None)
    summary = f"{title}. Highest: {best.text} on {best.label}." if best and best.value else title
    return Chart(title, headline, bars, [(at, short(v)) for at, v in ends.items()], summary)


def _short(value):
    for size, letter in ((1_000_000, "M"), (1000, "k")):
        if value >= size:
            return f"{value / size:g}{letter}"
    return f"{value:g}"
