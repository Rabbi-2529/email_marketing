from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .models import Picture

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
WIDEST = 1200  # twice the width of an email, so it is sharp on good screens
MOST = 2000


def add_picture(upload):
    """Redraw the picture at a sensible size. That also drops anything hidden in the file,
    such as where a photo was taken."""
    if Picture.objects.count() >= MOST:
        raise ValidationError(f"You have {MOST:,} pictures already.")
    if upload.size > MAX_BYTES:
        raise ValidationError("The picture must be smaller than 8 MB.")
    try:
        upload.seek(0)
        with Image.open(upload, formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValidationError("The picture is too large. 1200 pixels wide is plenty.")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            image.thumbnail((WIDEST, WIDEST * 3))
            output = BytesIO()
            if image.getextrema()[3][0] == 255:
                extension = "jpg"
                image.convert("RGB").save(output, "JPEG", quality=84, optimize=True)
            else:
                extension = "png"
                image.save(output, "PNG", optimize=True)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValidationError("Use a PNG, JPG or WebP picture.") from error
    picture = Picture(name=upload.name[:120])
    picture.extension = extension
    picture.file = ContentFile(output.getvalue(), name="picture")
    picture.save()
    return picture


def countdown_png(left, back, ink):
    """The time left, drawn. Emails cannot run a clock, so this is drawn at each opening."""
    minutes = max(int(left.total_seconds()) // 60, 0)
    numbers = (minutes // 1440, minutes // 60 % 24, minutes % 60)
    image = Image.new("RGB", (720, 180), back)
    draw = ImageDraw.Draw(image)
    big, small = ImageFont.load_default(88), ImageFont.load_default(28)
    for index, (number, name) in enumerate(zip(numbers, ("DAYS", "HOURS", "MINUTES"), strict=True)):
        x = 120 + index * 240
        draw.text((x, 68), f"{number:02}", ink, big, anchor="mm")
        draw.text((x, 145), name, ink, small, anchor="mm")
        if index:
            draw.text((x - 120, 62), ":", ink, big, anchor="mm")
    output = BytesIO()
    image.save(output, "PNG", optimize=True)
    return output.getvalue()
