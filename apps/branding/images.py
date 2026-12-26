from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps

MAX_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 25_000_000
FIT = (640, 240)


def clean_logo(upload):
    """Redraw the picture as a small PNG, which drops anything hidden in the original file.

    SVG is refused because it can carry scripts, and email apps do not show it.
    """
    if upload.size > MAX_BYTES:
        raise ValidationError("The logo must be smaller than 2 MB.")
    try:
        upload.seek(0)
        with Image.open(upload, formats=["PNG", "JPEG", "WEBP"]) as picture:
            if picture.width * picture.height > MAX_PIXELS:
                raise ValidationError("The logo is too large. 1200 pixels wide is plenty.")
            picture = ImageOps.exif_transpose(picture).convert("RGBA")
            picture.thumbnail(FIT)
            output = BytesIO()
            picture.save(output, "PNG", optimize=True)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValidationError("Use a PNG, JPG or WebP picture.") from error
    return ContentFile(output.getvalue(), name="logo.png")
