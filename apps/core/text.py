from django.utils.html import format_html


def plain_email(title, text):
    """The simplest HTML version of a short system email."""
    return str(
        format_html(
            '<!doctype html><html><head><meta charset="utf-8"><title>{0}</title></head>'
            '<body style="font-family:Arial,sans-serif;font-size:16px;line-height:1.5">'
            "<p>{1}</p></body></html>",
            title,
            text,
        )
    )
