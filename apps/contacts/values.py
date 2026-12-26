"""Turning typed or imported text into the value a custom field stores."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .models import CustomField

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y")
TEXT_LIMIT = 500


def as_text(value):
    """A spreadsheet cell as people see it: 1712345678.0 is a phone number, not a decimal."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.date().isoformat()
    # A null byte cannot be stored by PostgreSQL.
    return str(value).replace("\x00", "").strip()


def parse_value(kind, raw):
    """The value to store. Raises ValueError with a readable reason."""
    text = as_text(raw)
    if not text:
        return None
    if kind == CustomField.Kind.NUMBER:
        try:
            number = Decimal(text.replace(",", ""))
        except InvalidOperation:
            raise ValueError("is not a number") from None
        if not number.is_finite() or abs(number) >= 10**15:
            raise ValueError("is not a usable number")
        return int(number) if number == number.to_integral_value() else float(number)
    if kind == CustomField.Kind.DATE:
        for pattern in DATE_FORMATS:
            try:
                found = datetime.strptime(text, pattern).date()
            except ValueError:
                continue
            if found.year >= 1900:
                return found.isoformat()
        raise ValueError("is not a date like 31/12/2026")
    return text[:TEXT_LIMIT]


def show_value(kind, value):
    if value in (None, ""):
        return ""
    if kind == CustomField.Kind.DATE:
        try:
            return date.fromisoformat(value).strftime("%d %b %Y")
        except (TypeError, ValueError):
            return str(value)
    return str(value)
