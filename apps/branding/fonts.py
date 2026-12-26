"""Fonts a company can choose. Each falls back to a system font that also covers Bangla."""

from dataclasses import dataclass

FALLBACK = '"Segoe UI",system-ui,-apple-system,Roboto,"Noto Sans Bengali",sans-serif'


@dataclass(frozen=True)
class Font:
    label: str
    family: str = ""

    @property
    def css(self):
        return f'"{self.family}",{FALLBACK}' if self.family else FALLBACK

    @property
    def url(self):
        if not self.family:
            return ""
        name = self.family.replace(" ", "+")
        return f"https://fonts.googleapis.com/css2?family={name}:wght@400;600;700&display=swap"


FONTS = {
    "system": Font("Standard"),
    "hind": Font("Hind Siliguri (Bangla and English)", "Hind Siliguri"),
    "plex": Font("IBM Plex Sans", "IBM Plex Sans"),
    "nunito": Font("Nunito Sans", "Nunito Sans"),
    "source": Font("Source Sans 3", "Source Sans 3"),
}
CORNERS = {"sharp": ("Sharp", "3px"), "soft": ("Soft", "10px"), "round": ("Round", "18px")}
