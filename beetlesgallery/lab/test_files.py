"""What somebody uploads on Samples, Data: which kind of file it is (files.py)."""
import gzip
import io
import struct
import zipfile
from unittest import mock

from django.test import SimpleTestCase
from openpyxl import Workbook

from . import files
from .files import DUMP, EXCEL, SQLITE, TEXT
from .testing import lab_file

A_DUMP = "-- made up\nCREATE TABLE `resources` (`uffeID` int);\nINSERT INTO `resources` VALUES (1);\n".encode()
A_TABLE = "catalogNumber,sex\n1,1 f\n".encode()


def zipped(**named):
    """A zip with these files. A name has _ for its dot."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as there:
        for name, data in named.items():
            there.writestr(name.replace("_", ".", 1), data)
    return out.getvalue()


def workbook():
    out = io.BytesIO()
    Workbook().save(out)
    return out.getvalue()


class OpenedTests(SimpleTestCase):
    def assertUnknown(self, data, problem):
        with self.assertRaisesMessage(files.Unknown, problem):
            files.opened(data)

    def test_each_kind(self):
        copy, excel = lab_file({"resources": [{"uffeID": 1}]}), workbook()
        for label, data, kind, out in (
                ("sqlite", copy, SQLITE, copy), ("a dump", A_DUMP, DUMP, A_DUMP), ("excel", excel, EXCEL, excel), ("csv", A_TABLE, TEXT, A_TABLE),
                ("gz", gzip.compress(A_DUMP), DUMP, A_DUMP), ("zip", zipped(dump_sql=A_DUMP), DUMP, A_DUMP), ("a copy in a zip", zipped(lab_sqlite=copy), SQLITE, copy),
                ("excel in a zip", zipped(samples_xlsx=excel), EXCEL, excel), ("a table in a zip", zipped(samples_csv=A_TABLE), TEXT, A_TABLE),
                ("a gz in a zip", zipped(dump_gz=gzip.compress(A_DUMP)), DUMP, A_DUMP), ("any name", zipped(backup_2026=A_DUMP), DUMP, A_DUMP),
                ("with a readme", zipped(dump_sql=A_DUMP, README_md=b"how it was made"), DUMP, A_DUMP)):
            with self.subTest(label):
                self.assertEqual(files.opened(data), (kind, out))

    def test_how_it_is_written(self):
        """PowerShell writes a dump in UTF-16, and Excel puts a mark in front of a CSV file."""
        text = "catalogNumber,locality\n1,M\u00fcller Ridge\n"
        for letters in ("utf-8", "utf-8-sig", "utf-16"):
            self.assertEqual(files.opened(text.encode(letters)), (TEXT, text.encode()), letters)
        self.assertEqual(files.opened(A_DUMP.decode().encode("utf-16")), (DUMP, A_DUMP))
        self.assertEqual(files.opened(text.encode("cp1252")), (TEXT, text.encode("cp1252")))   # tables.py knows what to do with that

    def test_a_zip_made_on_a_mac(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as there:
            for name, data in (("lab/", b""), ("lab/dump.sql", A_DUMP), ("__MACOSX/lab/._dump.sql", b"\0\5\x16"), ("lab/.DS_Store", b"\0\0\0\1")):
                there.writestr(name, data)
        self.assertEqual(files.opened(out.getvalue()), (DUMP, A_DUMP))

    def test_what_cannot_be_used(self):
        whole = zipped(dump_sql=A_DUMP * 100)
        with_password = bytearray(zipped(dump_sql=A_DUMP))
        for mark, place in ((b"PK\3\4", 6), (b"PK\1\2", 8)):   # where a zip says so, both times
            at = with_password.index(mark) + place
            with_password[at:at + 2] = struct.pack("<H", 1)
        for label, data, problem in (
                ("nothing", b"", "The file is empty."), ("only spaces", b" \r\n\t", "The file is empty."), ("a picture", b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR", files.WHAT_TO_CHOOSE),
                ("excel before 2007", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, files.OTHER_TABLES), ("excel in its other way", zipped(**{"xl/workbook_bin": b"x"}), files.OTHER_TABLES),
                ("libreoffice", zipped(mimetype=b"application/vnd.oasis.opendocument.spreadsheet"), files.OTHER_TABLES),
                ("two files", zipped(one_sql=A_DUMP, two_sql=A_DUMP), "There is more than one file in the zip file."), ("an empty zip", zipped(), "There is nothing in the zip file."),
                ("half a zip", whole[:len(whole) // 2], "The zip file is damaged."), ("half a gz", gzip.compress(A_DUMP * 100)[:40], "The zip file is damaged."),
                ("with a password", bytes(with_password), "The zip file has a password.")):
            with self.subTest(label):
                self.assertUnknown(data, problem)

    def test_a_small_zip_can_become_very_large(self):
        with mock.patch.object(files, "LARGEST", 1000):
            for data in (zipped(dump_sql=A_DUMP * 100), gzip.compress(A_DUMP * 100)):
                self.assertLess(len(data), 1000)
                self.assertUnknown(data, "There is more in the file than can be loaded.")
