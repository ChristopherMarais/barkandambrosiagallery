"""The cells of a table that somebody uploads, as texts (sheets.py)."""
import csv
import io
import zipfile
from datetime import datetime, time
from unittest import mock

import xlsxwriter
from django.test import SimpleTestCase

from . import sheets
from .files import EXCEL, TEXT


def excel(*named, **formats):
    """An Excel file with these sheets: (its name, its lines). A cell can be (a value, the format it is shown in)."""
    out = io.BytesIO()
    with xlsxwriter.Workbook(out) as book:
        for name, lines in named:
            sheet = book.add_worksheet(name)
            if name == "Hidden":
                sheet.hide()
            else:   # the active one is never hidden
                sheet.activate()
                sheet.set_first_sheet()
            for at, line in enumerate(lines):
                for column, value in enumerate(line):
                    value, form = value if isinstance(value, tuple) else (value, None)
                    if isinstance(value, (datetime, time)):
                        sheet.write_datetime(at, column, value, book.add_format({"num_format": form}))
                    elif value is not None:
                        sheet.write(at, column, value, form and book.add_format({"num_format": form}))
    return out.getvalue()


def are_headings(line):
    return "number" in line


def read(kind, data):
    headings, rows = sheets.read(kind, data, are_headings)
    return headings, list(rows)


class TextTests(SimpleTestCase):
    def test_whatever_is_between_two_cells(self):
        for between in ",;\t":
            data = between.join(["number", "place", "remark"]) + "\n" + between.join(["1", '"Old Mill, or; so"', ""]) + "\r\n"
            self.assertEqual(read(TEXT, data.encode()), (["number", "place", "remark"], [(2, ["1", "Old Mill, or; so", ""])]), between)

    def test_the_letters_of_windows(self):
        text = "number,place\n1,M\u00fcller Ridge\n"
        for letters in ("utf-8", "cp1252"):
            self.assertEqual(read(TEXT, text.encode(letters))[1], [(2, ["1", "M\u00fcller Ridge"])], letters)

    def test_the_line_is_the_one_that_excel_shows(self):
        """A title, an empty line, and a text of two lines: that is one row."""
        data = 'sep=,\nOur samples\n\nnumber,place\n1,"Old\nMill"\n,\n , \n2,Pond\n'
        self.assertEqual(read(TEXT, data.encode()), (["number", "place"], [(5, ["1", "Old\nMill"]), (8, ["2", "Pond"])]))

    def test_no_table_that_we_know(self):
        for data in (b"a,b\n1,2\n", b"\n" * 20 + b"number,place\n1,Pond\n"):
            self.assertEqual(read(TEXT, data), (None, []))

    def test_a_quotation_mark_that_is_never_closed(self):
        """Whatever the longest cell is that Python reads: other pages of the site change that for all of us."""
        self.addCleanup(csv.field_size_limit, csv.field_size_limit())
        for longest in (131_072, 2 ** 27):
            csv.field_size_limit(longest)
            for between in ",;\t":
                for rest in ("", "3,Creek\n", "3,a very long rest of the file\n" * 5000, '3,"Creek"\n4,Hill\n'):
                    data = f'number,place\n1,Pond\n2,"Old Mill\n{rest}'.replace(",", between)
                    with self.subTest(longest=longest, between=between, rest=rest[:20]), self.assertRaisesMessage(
                            sheets.Unreadable, "Line 3 cannot be read. Is there a quotation mark too many, or one too few?"):
                        read(TEXT, data.encode())

    def test_quotation_marks_in_a_text(self):
        for written, said in (('"Old ""Mill"""', 'Old "Mill"'), ('Old "Mill"', 'Old "Mill"'), ('5" of rain', '5" of rain'), ('""', "")):
            self.assertEqual(read(TEXT, f"number,place\n1,{written}\n".encode())[1], [(2, ["1", said])], written)
        with self.assertRaisesMessage(sheets.Unreadable, "Line 2 cannot be read."):   # is the comma in the text, or not?
            read(TEXT, b'number,place\n1,"Old" Mill, or so\n')

    def test_a_line_that_is_only_right_with_the_next_sign(self):
        """With a comma between the cells, the first of these is not a line at all."""
        quoted = '"number";"place, or so"\n"1";"Old, Mill"\n'
        self.assertEqual(read(TEXT, quoted.encode()), (["number", "place, or so"], [(2, ["1", "Old, Mill"])]))
        self.assertEqual(read(TEXT, quoted.replace("number", "nothing").encode()), (None, []))   # headings that we do not know
        with self.assertRaisesMessage(sheets.Unreadable, "Line 1 cannot be read."):
            read(TEXT, b'"Our samples\nnumber,place\n1,Pond\n')

    def test_too_many_rows(self):
        with mock.patch.object(sheets, "MOST", 2):
            self.assertEqual(len(read(TEXT, b"number\n1\n2\n")[1]), 2)
            with self.assertRaisesMessage(sheets.Unreadable, "more than 2 rows"):
                read(TEXT, b"number\n1\n2\n3\n")

    def test_after_very_many_empty_lines_nothing_comes(self):
        for empty, found in ((sheets.MOST_EMPTY, 2), (sheets.MOST_EMPTY + 1, 1)):
            self.assertEqual(len(read(TEXT, b"number\n1\n" + b"\n" * empty + b"2\n")[1]), found, empty)


class ExcelTests(SimpleTestCase):
    def cell(self, value, form=None):
        """What a cell with this value says."""
        [(_, [_, said])] = read(EXCEL, excel(("Samples", [["number", "said"], [1, (value, form)]])))[1]
        return said

    def test_a_cell_says_what_people_see(self):
        day = datetime(2017, 6, 4)
        for value, form, said in (
                ("Old Mill", None, "Old Mill"), (12, None, "12"), (12.0, None, "12"), (29.6516, None, "29.6516"), (0.1 + 0.2, None, "0.3"), (-82, None, "-82"),
                (True, None, "yes"), (False, None, "no"), ("a\r\nb", None, "a\r\nb"), (time(14, 3), "hh:mm", "14:03:00"),
                (day, "mm-dd-yy", "2017-06-04"), (day, "d.m.yyyy", "2017-06-04"), (day, '[$-409]d-mmm-yy;@', "2017-06-04"), (day, 'yyyy"d"', "2017"),
                (day, "mmm-yy", "2017-06"), (day, "mmmm yyyy", "2017-06"), (day, "yyyy", "2017"), (day, "d-mmm", "4 Jun"),
                (day, "yyyy-mm-dd hh:mm", "2017-06-04"), (datetime(2017, 6, 4, 14, 3), "yyyy-mm-dd hh:mm", "2017-06-04 14:03")):
            with self.subTest(value=value, form=form):
                self.assertEqual(self.cell(value, form), said)

    def test_a_formula_is_what_it_gives(self):
        out = io.BytesIO()
        with xlsxwriter.Workbook(out) as book:
            sheet = book.add_worksheet()
            sheet.write_row(0, 0, ["number", "sum", "wrong"])
            sheet.write_number(1, 0, 1)
            sheet.write_formula(1, 1, "=1+1", None, 2)
            sheet.write_formula(1, 2, "=1/0", None, "#DIV/0!")
        self.assertEqual(read(EXCEL, out.getvalue())[1], [(2, ["1", "2", "#DIV/0!"])])

    def test_the_sheet_with_the_headings(self):
        table = [["Our samples"], [], ["number", "place"], [1, "Pond"], [], [2]]
        for before in ((), ("Notes", [["read me"]]), ("Hidden", [["number", "place"], [9, "old"]])):
            with self.subTest(before=before):
                data = excel(*[before] if before else [], ("Ours", table), ("Samples", [["number"], [7]]))
                self.assertEqual(read(EXCEL, data), (["number", "place"], [(4, ["1", "Pond"]), (6, ["2"])]))

    def test_a_file_that_is_not_as_it_should_be(self):
        data, out = excel(("Samples", [["number", "place"], [1, "Pond"]])), io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as there, zipfile.ZipFile(out, "w") as broken:
            for name in there.namelist():
                broken.writestr(name, there.read(name)[:-40] if name.endswith("sheet1.xml") else there.read(name))
        for label, broken in (("cut", data[:-200]), ("a sheet that stops", out.getvalue())):
            with self.subTest(label), self.assertLogs(sheets.logger, "WARNING"), self.assertRaisesMessage(sheets.Unreadable, "save it again as .xlsx"):
                read(EXCEL, broken)
        with mock.patch.object(sheets, "LARGEST", 100), self.assertRaisesMessage(sheets.Unreadable, "more in the file than can be read"):
            read(EXCEL, data)
