"""
The cells of a table that somebody uploads (docs/samples.md, "Many samples at once"), as texts: what that person sees in Excel, or would
type here. A file in which people see something else than what a program reads is refused, or read() tells what it is about. What the cells say
about samples is in tables.py.
"""
import csv
import io
import logging
import re
import zipfile
from collections.abc import Callable, Iterator
from datetime import datetime
from functools import partial
from itertools import islice
from typing import NamedTuple

import openpyxl
from openpyxl.utils import column_index_from_string

from .files import EXCEL, LARGEST

logger = logging.getLogger(__name__)

HEADINGS_IN = 10      # lines from the top: people write a title over a table
MOST = 50_000         # rows. The lab has 30 000 samples
MOST_EMPTY = 1_000    # one after the other: nothing comes after that, but for Excel a sheet can go on to its millionth line
ESCAPED = re.compile("_x([0-9A-Fa-f]{4})_")   # how Excel writes a letter that has no place in its file
# Nobody sees these letters, and with them a word is another one. The last ones are halves of a letter, which the database cannot keep
UNSEEN = dict.fromkeys([*map(ord, "\0\u00ad\u200b\u2060\ufeff"), *range(0xD800, 0xE000)])
WORDS = 5             # to show what became of the letters of a text
A_TAG = re.compile(rb"<(?:\w+:)?(row|mergeCell)\s([^<>]*)>")   # in the file that Excel makes of a sheet
A_LINE, IS_HIDDEN = re.compile(rb"""(?:^|\s)r=["'](\d{1,9})["']"""), re.compile(rb"""(?:^|\s)hidden=["'](?:1|true)["']""")
A_RANGE = re.compile(rb"""(?:^|\s)ref=["']([A-Z]{1,3})\d{1,9}:[A-Z]{1,3}(\d{1,9})["']""")


class Unreadable(Exception):
    """The text is for the person who uploaded the table."""


class NoCells(Unreadable):
    """A line that cannot be split into cells, at least not at this sign."""


class _Sheet(NamedTuple):
    """One of an Excel file, or all of a text."""
    lines: Iterator       # [a text]
    name: str = ""
    look: Callable = lambda: (set(), [])   # which lines are hidden, and which cells are merged (_look)


def read(kind, data, are_headings, notes=None):
    """
    (the headings, the rows) of the table in this file (files.opened): [a text], and one by one (its line, [a text]) of those that are not
    empty. `are_headings` says whether these texts are the headings of a table that we can use. In Excel that can be on any sheet.

    `notes` gets what people may want to know about it: the names of other "sheets" with such headings, the lines that are "hidden", and a few
    words when the file does not say how its "letters" are written.
    """
    problem, could_be_read, notes = None, False, {} if notes is None else notes
    notes.update(sheets=[], hidden=set(), letters=[])
    there = (_of_excel if kind == EXCEL else _of_text)(data, notes)
    for sheet in there:
        lines = enumerate(sheet.lines, 1)
        try:
            for number, line in islice(lines, HEADINGS_IN):
                if are_headings(line):
                    notes["hidden"], merged = sheet.look()
                    for cells, first_column, last_line in merged:
                        if last_line > number and first_column <= len(line):   # a title above the table can be merged
                            raise Unreadable(f"The cells {cells} are merged, and only the first of them says something. Unmerge them in Excel, and fill in every row.")
                    notes["sheets"] = [other.name for other in there if other.name and _has_headings(other, are_headings)]
                    return line, _filled(lines, None if kind == EXCEL else len(line))
            could_be_read = True
        except NoCells as error:
            problem = problem or error
    if problem and not could_be_read:
        raise problem
    return None, ()


def _has_headings(sheet, are_headings):
    try:
        return any(map(are_headings, islice(sheet.lines, HEADINGS_IN)))
    except Unreadable:   # it is not the one that we need
        return False


def _filled(lines, cells=None):
    """The lines that are not empty, with their numbers. In a text none of them can have more `cells` than there are headings."""
    count = empty = 0
    for number, line in lines:
        if not any(text.strip() for text in line):
            empty += 1
            if empty > MOST_EMPTY:
                return
            continue
        count, empty = count + 1, 0
        if cells and len(line) > cells:   # one comma too many, and all after it is in the wrong column
            raise Unreadable(f"Row {number} has more cells than there are headings. In a .csv file, a text with a comma in it has to be between quotation marks.")
        if count > MOST:
            raise Unreadable(f"The table has more than {MOST} rows. Please upload it in parts.")
        yield number, line


# CSV

def _of_text(data, notes):
    """The lines of it, with each of the signs that can be between two cells: only with the right one are there headings that we know."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:   # most of the time it is of Excel on Windows. On a Mac the same bytes are other letters
        text = data.decode("cp1252", "replace")
        notes["letters"] = [*islice(_with_other_letters(text), WORDS)]
    text = text.translate(UNSEEN)
    for between in ",;\t":
        # strict: a quotation mark that is never closed is an error. Else all the rest of the file can end up in one cell, without a word
        yield _Sheet(_lines(csv.reader(io.StringIO(text, newline=""), delimiter=between, strict=True)))


def _with_other_letters(text):
    """The words that are not only written with a to z, each once."""
    there = set()
    for found in re.finditer(r'[^\s,;"]+', text):
        if not found[0].isascii() and found[0] not in there:
            there.add(found[0])
            yield found[0]


def _lines(reader):
    number = 0
    try:
        for number, line in enumerate(reader, 1):
            yield line
    except csv.Error as error:
        raise NoCells(f"Line {number + 1} cannot be read. Is there a quotation mark too many, or one too few?") from error


# Excel

def _of_excel(data, _):
    """Each sheet that is not hidden."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            if sum(one.file_size for one in packed.infolist()) > LARGEST:
                raise Unreadable("There is more in the file than can be read.")
        for sheet in openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets:
            if sheet.sheet_state == "visible":
                sheet.reset_dimensions()   # some programs write down a wrong size
                yield _Sheet(_rows(sheet), sheet.title, partial(_look, sheet))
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


def _look(sheet):
    """
    The lines of a sheet that are hidden, and [("E3:E5", the first column, the last line)] of the cells that are merged. When openpyxl goes through a
    file line by line it does not tell that, so this looks at what Excel wrote.
    """
    hidden, merged, line, rest = set(), [], 0, b""
    try:
        with sheet._get_source() as source:
            while some := source.read(1_000_000):
                some = rest + some
                end = some.rfind(b"<")   # the last tag can go on after this
                for what, its in A_TAG.findall(some[:end]) if end > 0 else ():
                    if what == b"row":
                        line = int(found[1]) if (found := A_LINE.search(its)) else line + 1
                        if IS_HIDDEN.search(its):
                            hidden.add(line)
                    elif found := A_RANGE.search(its):
                        merged.append((found[0].decode().strip()[5:-1], column_index_from_string(found[1].decode()), int(found[2])))
                rest = some[end:] if end >= 0 else b""
    except Exception as error:
        raise _damaged(error) from error
    return hidden, merged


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
    return ESCAPED.sub(lambda found: chr(int(found[1], 16)), value).translate(UNSEEN) if isinstance(value, str) else str(value)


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
