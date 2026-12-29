"""
The cells of a table that somebody uploads (docs/samples.md, "Many samples at once"), as texts: what that person sees in Excel, or would
type here. What they say about samples is in tables.py.
"""
import csv
import io
import logging
import re
import zipfile
from datetime import datetime
from itertools import islice

import openpyxl

from .files import EXCEL, LARGEST

logger = logging.getLogger(__name__)

HEADINGS_IN = 10      # lines from the top: people write a title over a table
MOST = 50_000         # rows. The lab has 30 000 samples
MOST_EMPTY = 1_000    # one after the other: nothing comes after that, but for Excel a sheet can go on to its millionth line
ESCAPED = re.compile("_x([0-9A-Fa-f]{4})_")   # how Excel writes a letter that has no place in its file


class Unreadable(Exception):
    """The text is for the person who uploaded the table."""


class NoCells(Unreadable):
    """A line that cannot be split into cells, at least not at this sign."""


def read(kind, data, are_headings):
    """
    (the headings, the rows) of the table in this file (files.opened): [a text], and one by one (its line, [a text]) of those that are not
    empty. `are_headings` says whether these texts are the headings of a table that we can use. In Excel that can be on any sheet.
    """
    problem, could_be_read = None, False
    for lines in (_of_excel if kind == EXCEL else _of_text)(data):
        lines = enumerate(lines, 1)
        try:
            for _, line in islice(lines, HEADINGS_IN):
                if are_headings(line):
                    return line, _filled(lines)
            could_be_read = True
        except NoCells as error:
            problem = problem or error
    if problem and not could_be_read:
        raise problem
    return None, ()


def _filled(lines):
    count = empty = 0
    for number, line in lines:
        if not any(text.strip() for text in line):
            empty += 1
            if empty > MOST_EMPTY:
                return
            continue
        count, empty = count + 1, 0
        if count > MOST:
            raise Unreadable(f"The table has more than {MOST} rows. Please upload it in parts.")
        yield number, line


# CSV

def _of_text(data):
    """The lines of it, with each of the signs that can be between two cells: only with the right one are there headings that we know."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:   # Excel on Windows, when it does not say "UTF-8"
        text = data.decode("cp1252", "replace")
    for between in ",;\t":
        # strict: a quotation mark that is never closed is an error. Else all the rest of the file can end up in one cell, without a word
        yield _lines(csv.reader(io.StringIO(text, newline=""), delimiter=between, strict=True))


def _lines(reader):
    number = 0
    try:
        for number, line in enumerate(reader, 1):
            yield line
    except csv.Error as error:
        raise NoCells(f"Line {number + 1} cannot be read. Is there a quotation mark too many, or one too few?") from error


# Excel

def _of_excel(data):
    """The lines of each sheet that is not hidden."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            if sum(one.file_size for one in packed.infolist()) > LARGEST:
                raise Unreadable("There is more in the file than can be read.")
        for sheet in openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets:
            if sheet.sheet_state == "visible":
                sheet.reset_dimensions()   # some programs write down a wrong size
                yield _rows(sheet)
    except Unreadable:
        raise
    except Exception as error:   # openpyxl has no error of its own for a file that is not as it should be
        raise _damaged(error) from error


def _rows(sheet):
    try:
        for row in sheet.iter_rows():
            yield [_as_text(cell) for cell in row]
    except Exception as error:
        raise _damaged(error) from error


def _damaged(error):
    logger.warning("An Excel file could not be read", exc_info=error)
    return Unreadable("This Excel file cannot be read. Open it in Excel and save it again as .xlsx, or as .csv.")


def _as_text(cell):
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return format(value, ".15g")   # Excel shows no more than that of 0.30000000000000004
    if isinstance(value, datetime):
        return _as_day(value, cell.number_format)
    return ESCAPED.sub(lambda found: chr(int(found[1], 16)), value) if isinstance(value, str) else str(value)


def _as_day(when, how):
    """
    As much of a day as Excel shows (`how` it does that is "mmm-yy", for example). Who types "Jun 2017" there gets the first of June, and
    "14 Jun" becomes one of this year: neither of them has said that.
    """
    how = re.sub(r'\[.*?\]|".*?"|\\.', "", how).casefold()
    if "h" in how and (when.hour or when.minute):
        return f"{when:%Y-%m-%d %H:%M}"
    if "y" not in how:
        return f"{when.day} {when:%b}"
    return f"{when:%Y-%m-%d}" if "d" in how else f"{when:%Y-%m}" if "m" in how else f"{when:%Y}"
