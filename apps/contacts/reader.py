"""Reading CSV and Excel files row by row, without loading them whole."""

import codecs
import csv
import io
import zipfile

from openpyxl import load_workbook

from .values import as_text

MAX_BYTES = 30 * 1024 * 1024
MAX_UNPACKED = 150 * 1024 * 1024
MAX_TEXTS = 25 * 1024 * 1024  # Excel keeps all texts in one part, which is read as a whole
MAX_ROWS = 300_000
MAX_COLUMNS = 60


class FileProblem(Exception):
    """The message is written for the person importing."""


def check_file(upload):
    """Returns csv or xlsx, going by what is inside rather than by the name."""
    if upload.size > MAX_BYTES:
        raise FileProblem("The file is larger than 30 MB. Split it into smaller files.")
    upload.seek(0)
    start = upload.read(8)
    upload.seek(0)
    if start.startswith(b"PK"):
        try:
            with zipfile.ZipFile(upload) as archive:
                size = sum(item.file_size for item in archive.infolist())
                names = archive.namelist()
                texts = sum(
                    i.file_size for i in archive.infolist() if "sharedStrings" in i.filename
                )
        except zipfile.BadZipFile:
            raise FileProblem("This Excel file is damaged. Save it again and retry.") from None
        finally:
            upload.seek(0)
        if "xl/workbook.xml" not in names:
            raise FileProblem("Use a CSV or Excel (.xlsx) file.")
        if size > MAX_UNPACKED or texts > MAX_TEXTS:
            raise FileProblem("This Excel file is too large. Save it as CSV, or split it up.")
        return "xlsx"
    if start.startswith(b"\xd0\xcf\x11\xe0"):
        raise FileProblem("This is an old Excel file. Save it as .xlsx or CSV first.")
    if b"\x00" in upload.read(4096).replace(b"\xff\xfe", b""):
        upload.seek(0)
        raise FileProblem("Use a CSV or Excel (.xlsx) file. Save the CSV as UTF-8.")
    upload.seek(0)
    return "csv"


def rows(file, kind):
    """Every row as a list of cells, the heading first. Empty rows come through as []."""
    source = _excel(file) if kind == "xlsx" else _csv(file)
    for number, cells in enumerate(source):
        if number > MAX_ROWS:
            raise FileProblem(f"The file has more than {MAX_ROWS:,} rows. Split it up.")
        cells = list(cells[:MAX_COLUMNS])
        yield cells if any(as_text(cell) for cell in cells) else []


def _excel(file):
    file.seek(0)
    try:
        book = load_workbook(file, read_only=True, data_only=True)
        sheet = book.worksheets[0]
        # Some programs record a wrong size, which would cut the file short.
        sheet.reset_dimensions()
        yield from sheet.iter_rows(values_only=True)
    except FileProblem:
        raise
    except Exception as error:  # openpyxl raises many kinds for damaged files
        raise FileProblem("This Excel file could not be read. Save it again and retry.") from error


def _csv(file):
    file.seek(0)
    encoding = _encoding(file)
    file.seek(0)
    text = io.TextIOWrapper(file, encoding=encoding, errors="replace", newline="")
    try:
        sample = text.read(8192)
        text.seek(0)
        first_line = sample.split("\n", 1)[0]
        delimiter = max(",;\t|", key=first_line.count)
        yield from csv.reader(text, delimiter=delimiter)
    except csv.Error as error:
        raise FileProblem("This CSV file could not be read. Save it again and retry.") from error
    finally:
        if not file.closed:
            text.detach()  # leave the file open for whoever opened it


def _encoding(file):
    """UTF-8 if the whole file is, else what Excel on Windows writes."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        while chunk := file.read(1 << 20):
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return "cp1252"
    return "utf-8-sig"
