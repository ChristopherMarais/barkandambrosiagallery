"""
What somebody uploads on Samples, Data (docs/samples.md): which kind of file it is, and what is in its zip. That is seen from what is in
the file and not from its name, because people rename files, and programs give the same kind of file many names.
"""
import codecs
import gzip
import io
import zipfile
import zlib

from . import dump

SQLITE, DUMP, EXCEL, TEXT = "sqlite", "dump", "excel", "text"
COPIES = (SQLITE, DUMP)   # of the lab's database. The others are tables
LARGEST = 200_000_000     # bytes, when it is out of its zip. A dump of the lab has a tenth of that
KNOWN = (".sql", ".sqlite", ".sqlite3", ".db", ".xlsx", ".csv", ".tsv", ".txt")
WHAT_TO_CHOOSE = "Choose a copy of the lab's database (.sql or .sqlite) or a table (.xlsx or .csv)."
A_TABLE = "Choose a table (.xlsx or .csv)."
OTHER_TABLES = "This kind of table cannot be read here. Save it as .xlsx first."


class Unknown(Exception):
    """The file cannot be used. The `text` is for the person who uploaded it."""

    def __init__(self, text):
        super().__init__(text)
        self.text = text


def opened(data, what_to_choose=WHAT_TO_CHOOSE):
    """(which kind of file it is, its bytes). `what_to_choose` is said about a file that is none of them."""
    for _ in range(3):   # a zip can have another one in it
        if data.startswith(b"\x1f\x8b"):
            data = _unpacked(lambda packed=data: gzip.GzipFile(fileobj=io.BytesIO(packed)))
        elif data.startswith((b"PK\3\4", b"PK\5\6")):   # the second one is empty
            with _as_zip(data) as packed:
                names = packed.namelist()
                if "xl/workbook.xml" in names:
                    return EXCEL, data
                if any(name in names for name in ("xl/workbook.bin", "mimetype", "Index/Document.iwa")):
                    raise Unknown(OTHER_TABLES)
                one = _the_one(packed)
                data = _unpacked(lambda: packed.open(one))
    if data.startswith(b"SQLite format 3\0"):
        return SQLITE, data
    if data.startswith(b"\xd0\xcf\x11\xe0"):   # Excel, until 2007
        raise Unknown(OTHER_TABLES)
    data = _as_utf8(data)
    if not data.strip():
        raise Unknown("The file is empty.")
    if b"\0" in data[:10_000]:
        raise Unknown(f"This kind of file cannot be read here. {what_to_choose}")
    return (DUMP if dump.looks_like_one(data) else TEXT), data


def _as_utf8(data):
    """Without the mark at its start that says how it is written. PowerShell writes a dump in UTF-16, and Excel its "Unicode text"."""
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8):]
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace").encode("utf-8", "replace")
    return data


def _as_zip(data):
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise Unknown("The zip file is damaged. Please make it again.") from error


def _the_one(packed):
    """The file in a zip that it is about. A Mac puts some of its own next to it."""
    there = [one for one in packed.infolist() if not one.is_dir() and not one.filename.startswith("__MACOSX/")
             and not one.filename.rsplit("/", 1)[-1].startswith(".")]
    known = [one for one in there if one.filename.lower().endswith((*KNOWN, ".gz", ".zip"))] or there
    if len(known) != 1:
        raise Unknown("There is nothing in the zip file." if not known else "There is more than one file in the zip file. Please upload one at a time.")
    if known[0].flag_bits & 1:
        raise Unknown("The zip file has a password. Please make one without it.")
    return known[0]


def _unpacked(start):
    """What is in it, but not more than we can use: a small zip can become very large."""
    try:
        with start() as packed:
            data = packed.read(LARGEST + 1)
    except (OSError, EOFError, zlib.error, zipfile.BadZipFile, NotImplementedError, RuntimeError) as error:
        raise Unknown("The zip file is damaged. Please make it again.") from error
    if len(data) > LARGEST:
        raise Unknown("There is more in the file than can be loaded.")
    return data
