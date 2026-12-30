"""
What somebody sees in Excel, and what a program reads in the same file, are not always the same. Such a table is refused, or the page says how
it was read (sheets.py, cells.py).
"""
import io
import time
from unittest import mock
from zipfile import ZipFile

import xlsxwriter
from django.db import connection
from django.test.utils import CaptureQueriesContext

from .files import EXCEL, TEXT
from .models import Load, Sample
from .sheets import Unreadable, read
from .test_add_table_pages import WHERE, AddPageCase
from .test_add_tables import AddCase
from .test_edit_tables import MAJOR, MINOR, TableCase
from .testing import make_sample

COLUMNS = ["vialNumber", "scientificName", "individualCount", "country", "locality", "eventDate", "recordedBy"]


def book(*sheets, merged=(), hidden=()):
    """An Excel file with these sheets, (its name, its lines). In the last one, some ranges of cells are `merged` and some lines are `hidden`."""
    out = io.BytesIO()
    with xlsxwriter.Workbook(out) as made:
        for name, lines in sheets:
            sheet = made.add_worksheet(name)
            for number, line in enumerate(lines):
                sheet.write_row(number, 0, line)
        for cells, text in merged:
            sheet.merge_range(cells, text)
        for line in hidden:
            sheet.set_row(line - 1, None, None, {"hidden": True})
    return out.getvalue()


def rows(count, place="Old Mill"):
    return [["", MINOR if one % 2 else MAJOR, one, "Freedonia", place, "2017-06-14", "Doe, Jane"] for one in range(1, count + 1)]


class ExcelTests(AddCase):
    def problem(self, data):
        load = self.check(data, name="catches.xlsx")
        self.assertEqual(load.state, Load.State.FAILED)
        return load.problem

    def test_merged_cells(self):
        """People see the place next to all three rows. In the file only the first one has it."""
        for cells, text in (("E3:E5", "Old Mill"), ("A3:A5", ""), ("B8:G8", "That is all"), ("E3:F3", "x")):
            self.assertEqual(self.problem(book(("Catches", [COLUMNS, *rows(5)]), merged=[(cells, text)])),
                             f"The cells {cells} are merged, and only the first of them says something. Unmerge them in Excel, and fill in every row.")

    def test_a_title_can_be_merged(self):
        load = self.check(book(("Catches", [["Our catches"], [], COLUMNS, *rows(2)]), merged=[("A1:G1", "Our catches")]))
        self.assertEqual((load.state, load.report["samples"]), (Load.State.CHECKED, 2))

    def test_merged_cells_beside_the_table(self):
        lines = [COLUMNS, *rows(5)]
        self.assertEqual(self.check(book(("Catches", lines), merged=[("I3:J5", "")])).state, Load.State.CHECKED)
        self.assertIn("Row 3: “Ask Jane” is in a column without a heading.", self.problem(book(("Catches", lines), merged=[("I3:J5", "Ask Jane")])))

    def test_hidden_rows(self):
        load = self.check(book(("Catches", [["Our catches"], COLUMNS, *rows(4)]), hidden=(1, 4, 5, 9)))
        self.assertEqual((load.report["samples"], load.report["hidden"]), (4, 2))
        self.assertEqual(self.check(book(("Catches", [COLUMNS, *rows(2)]))).report["hidden"], 0)

    def test_more_than_one_sheet_with_samples(self):
        load = self.check(book(("Read me", [["Hello"]]), ("May", [COLUMNS, *rows(2)]), ("June", [["Later"], COLUMNS, *rows(3)]), ("Notes", [["x", "y"], [1, 2]])))
        self.assertEqual((load.report["samples"], load.report["sheets"]), (2, ["June"]))
        self.assertEqual(self.check(book(("May", [COLUMNS, *rows(2)]))).report["sheets"], [])

    def test_letters_that_nobody_sees(self):
        self.assertEqual(self.check(book(("Catches", [COLUMNS, *rows(1, "Old\u200b Mill\x00\ufeff")]))).report["new"][0]["place"], "Old Mill, Freedonia")

    def test_the_same_goes_for_edits(self):
        """Which file it is does not matter for how it is read."""
        lines = [["number", "place"], [1, "Pond"], [2, "Creek"], [3, "Hill"]]
        notes = {}
        self.assertEqual(len([*read(EXCEL, book(("One", lines), ("Two", lines), hidden=(3,)), lambda line: "number" in line, notes)[1]]), 3)
        self.assertEqual(notes, {"sheets": ["Two"], "hidden": set(), "letters": []})   # what is hidden is on the other sheet
        with self.assertRaisesMessage(Unreadable, "The cells B2:B4 are merged"):
            read(EXCEL, book(("One", lines), merged=[("B2:B4", "x")]), lambda line: "number" in line)


class NoWayOutTests(AddCase):
    def test_a_letter_that_the_database_cannot_keep(self):
        """Excel writes these in its own way: _x0000_ is nothing, and _xD83D_ half of a smiley."""
        out, lines = io.BytesIO(), [COLUMNS, ["", "Fictus novus_x0000_", 1, "Nor_xD83D_way", "_x0000_", "", ""]]
        with ZipFile(io.BytesIO(book(("Catches", lines)))) as made, ZipFile(out, "w") as again:
            for name in made.namelist():
                again.writestr(name, made.read(name).replace(b"_x005F_x", b"_x"))   # that is how a program writes "_x" itself
        load = self.check(out.getvalue())
        self.assertEqual((load.state, load.report["new"][0]["place"], load.report["new"][0]["species"]), (Load.State.CHECKED, "Norway", "Fictus novus"))

    def test_whatever_goes_wrong_the_page_says_so(self):
        """Nobody waits for a check that has stopped."""
        cannot_be_saved = mock.patch.object(Load, "move", wraps=Load.move, side_effect=[ValueError, mock.DEFAULT])
        with cannot_be_saved, self.assertLogs("beetlesgallery.lab.loading", "ERROR"):
            load = self.check(self.table(f",{MINOR},1,,,,,"))
        self.assertEqual((load.state, load.problem), (Load.State.FAILED, "The check stopped with an error."))


class TextTests(AddCase):
    def test_a_row_with_more_cells_than_headings(self):
        """"Doe, Jane" without quotation marks, or a decimal comma: then all that comes after it is in the wrong column."""
        headings = "scientificName,individualCount,recordedBy,associatedCollectors,fieldNotes"
        self.assertEqual(self.check(self.table(f"{MINOR},1,Doe,Jane,", headings=headings)).state, Load.State.CHECKED)   # that is as many as there are
        for rest in ("Doe, Jane,,", "Doe, Jane,,,", "Doe, Jane,Roe,rain,wind"):
            load = self.check(self.table(f"{MAJOR},1,x,,", f"{MINOR},1,{rest}", headings=headings))
            self.assertEqual((load.state, load.problem), (
                Load.State.FAILED, "Row 3 has more cells than there are headings. In a .csv file, a text with a comma in it has to be between quotation marks."), rest)

    def test_empty_cells_at_the_end_of_the_headings_are_cells_too(self):
        self.assertEqual(read(TEXT, b"number,place,,\n1,Pond,,\n,,,,,\n2,Creek\n", lambda line: "number" in line)[0], ["number", "place", "", ""])
        load = self.check(self.table(f"{MINOR},1,,", ",,,,,,,", headings="scientificName,individualCount,,"))
        self.assertEqual((load.state, load.report["samples"]), (Load.State.CHECKED, 1))

    def test_letters_that_nobody_sees(self):
        load = self.check(self.table(f",{MINOR},1,,Freedonia,Old\u200b Mill\ufeff,,"))
        self.assertEqual(load.report["new"][0]["place"], "Old Mill, Freedonia")

    def test_letters_of_another_computer(self):
        """A file that does not say how its letters are written can be read wrongly. So people see the words that this is about."""
        text = self.table(f"{MINOR},1,R\u00edo Claro,M\u00fcller", f"{MINOR},2,R\u00edo Claro,x", headings="scientificName,individualCount,locality,recordedBy")
        for letters, words in (("utf-8", []), ("utf-8-sig", []), ("utf-16", []), ("cp1252", ["R\u00edo", "M\u00fcller"]), ("mac_roman", ["R\u2019o", "M\u0178ller"])):
            self.assertEqual(self.check(text.encode(letters)).report["letters"], words, letters)
        many = self.table(*(f"{MINOR},{one},Sm\u00f8rk{chr(96 + one)},x" for one in range(1, 9)), headings="scientificName,individualCount,locality,recordedBy")
        self.assertEqual(self.check(many.encode("cp1252")).report["letters"], [f"Sm\u00f8rk{one}" for one in "abcde"])


class WordsInCellsTests(AddCase):
    def test_ditto_marks(self):
        why = "Write it out in every row."
        for text in ('""""', "''", "\u201d", "\u3003", "ditto", "Ditto.", "dito", "idem", "same", "Same as above", "as above", "see above"):
            self.assertIn(("Place", text.replace('""""', '"'), why, []), self.wrong(f",{MINOR},1,,Freedonia,Old Mill,,", f",{MINOR},2,,Freedonia,{text},,"), text)
        load = self.check(self.table(f",{MINOR},1,,Freedonia,Same old mill,,", f",{MINOR},2,,Freedonia,Ditton,,"))
        self.assertEqual(load.state, Load.State.CHECKED)

    def test_clear_is_a_word_too(self):
        """The weather can be clear."""
        load = self.save(self.table(f"{MINOR},1,Clear,clear,CLEAR", headings="scientificName,individualCount,fieldNotes,trapType,labNotes"))
        [sample] = self.new(load)
        self.assertEqual((sample.vial.event.fieldNotes, sample.vial.event.trapType, sample.vial.labNotes), ("Clear", "clear", ""))


class ClearInEditsTests(TableCase):
    def test_only_in_capitals(self):
        first, second = make_sample(12, fieldNotes="rain"), make_sample(13, fieldNotes="rain")
        load = self.save(f"catalogNumber,fieldNotes\n{first.pk},Clear\n{second.pk},CLEAR")
        self.assertEqual([self.said(one).vial.event.fieldNotes for one in (first, second)], ["Clear", ""])
        self.assertEqual(self.remarks(load, "look_at"), [("Field notes", "Clear", "This is saved as a word. To empty the field, write CLEAR.")])

    def test_in_a_field_that_is_empty(self):
        sample = make_sample(12)
        self.assertEqual(self.save(f"catalogNumber,fieldNotes\n{sample.pk},CLEAR").report["changes"]["different"], 0)
        self.save(f"catalogNumber,fieldNotes\n{sample.pk},clear")
        self.assertEqual(self.said(sample).vial.event.fieldNotes, "clear")

    def test_ditto_marks(self):
        sample = make_sample(12)
        load = self.check(f"catalogNumber,country\n{sample.pk},ditto")
        self.assertEqual((load.state, self.remarks(load, "errors")), (Load.State.FAILED, [("Country", "ditto", "Write it out in every row.")]))


class WhichVialTests(AddCase):
    def numbers(self, *texts):
        return [one.vial.number for one in self.new(self.save(self.table(*(f"{text},{MINOR},{count},,,,," for count, text in enumerate(texts, 1)))))]

    def test_each_pin_is_one(self):
        self.assertEqual(self.numbers("pin", "pin", "new pin", "New slide", "a pin", "slides", "on a slide", "none"), [None] * 8)
        self.assertEqual(Sample.objects.values("vial").distinct().count(), 8)

    def test_each_tube_is_one(self):
        self.assertEqual(self.numbers("new tube", "new tube", "new vial", "a new vial", "new vials"), [1, 2, 3, 4, 5])

    def test_the_same_new_one(self):
        self.assertEqual(self.numbers("new A", "new b", "new a", "new trap 3", "new ab", "new trap 3", "new tube 7", "new vial 7", "new 7"), [1, 2, 1, 3, 4, 3, 5, 5, 5])

    def test_a_number_that_somebody_may_want_for_it(self):
        """"new 1" only says which rows are about the same vial. The labels in the lab go up to some number, and who writes one above that means it."""
        make_sample(40)
        load = self.check(self.table(*(f"{vial},{MINOR},{count},,,,," for count, vial in enumerate(("new 41", "new 41", "new 40", "new trap 99", "new 007"), 1))))
        self.assertEqual([one for one in self.remarks(load, "look_at") if one[0] == "Vial number"],
                         [("Vial number", "new 41", "It gets the next free number. For a new vial with number 41 itself, write only 41.")])

    def test_as_many_as_there_are_rows(self):
        """Who counts the new vials of a long table gets above the numbers that there are."""
        make_sample(3)
        load = self.check(self.table(*(f"new {number},{MINOR},{number},,,,," for number in range(1, 11))))
        self.assertNotIn("Vial number", [column for column, _, _ in self.remarks(load, "look_at")])

    def test_a_pin_with_a_number(self):
        """Which pin that is, nobody can see here. So it cannot be the same one as in another row, or next month."""
        for text in ("pin 1", "Pin1", "slide #2", "new pin 3", "pin A"):
            self.assertEqual(self.wrong(f"{text},{MINOR},1,,,,,"), [("Vial number", text, "Pins and slides have no number here. Write “pin” in every row for one.", ["pin"])], text)

    def test_the_same_as_above(self):
        self.assertEqual(self.wrong(f"new 1,{MINOR},1,,,,,", f"same,{MAJOR},1,,,,,"),
                         [("Vial number", "same", "Leave it empty for a new vial. For a new one that more rows are about, write “new 1” in each of them.", [])])

    def test_thousands_of_new_ones(self):
        """The highest number so far is looked up once, and not for each of them."""
        make_sample(3)
        asked = []
        for count in (5, 60):
            data = self.table(*(f"new {number},{MINOR},1,,,,," for number in range(101, 101 + count)))
            with CaptureQueriesContext(connection) as these:
                self.check(data)
            asked.append(len(these))
        self.assertLess(asked[1], asked[0] + 5)

    def test_a_number_that_no_vial_can_have(self):
        load = self.check(self.table(f"new {'9' * 40},{MINOR},1,,,,,"))   # so it is a label like all others
        self.assertNotIn("Vial number", [column for column, _, _ in self.remarks(load, "look_at")])

    def test_a_long_text(self):
        started = time.perf_counter()
        for text in (f"new{'-' * 30_000}", "pin " * 7000, "9" * 5000, f"new {'9' * 5000}"):
            [found] = self.wrong(f"{text},{MINOR},1,,,,,")
            self.assertEqual(found[2], "This is not the number of a vial. Leave it empty for a new vial, or write “pin” for a beetle without one.")
        self.assertLess(time.perf_counter() - started, 5)

    def test_new_with_something_else(self):
        for text in ("new jar", "new (see notes)", "new vial please"):
            self.assertEqual(self.wrong(f"{text},{MINOR},1,,,,,"), [
                ("Vial number", text, "Leave it empty for a new vial. For a new one that more rows are about, write “new 1” in each of them.", [])], text)


class PageTests(AddPageCase):
    def test_what_the_page_says_about_the_file(self):
        lines = [["", "Fictus minor", one, "Freedonia", "Old Mill", "14 Jun 2017", "Doe, Jane"] for one in range(1, 5)]
        page = self.page_of(self.upload(book(("June", [COLUMNS, *lines]), ("May", [COLUMNS, *lines]), hidden=(3,)), "catches.xlsx", adds="yes"))
        self.assertIsNone(self.part(page, "hidden-rows"))   # that is on the second sheet
        self.assertEqual(self.part(page, "other-sheets"), "Only one sheet is read. Not this one: “May”")
        page = self.page_of(self.upload(book(("June", [COLUMNS, *lines]), hidden=(3, 4)), "catches.xlsx", adds="yes"))
        self.assertEqual(self.part(page, "hidden-rows"), "2 rows are hidden in Excel. They are read like all others.")
        self.assertNotContains(page, "other-sheets")

    def test_letters_of_another_computer(self):
        text = "\n".join((",".join(COLUMNS), ",Fictus minor,1," + WHERE.replace("Old Mill", "R\u00edo Claro")))
        self.assertNotContains(self.page_of(self.upload(text, adds="yes")), 'data-testid="letters"')
        page = self.page_of(self.upload(text.encode("mac_roman"), adds="yes"))
        self.assertEqual(self.part(page, "letters"), "Are these words right: “R\u2019o”? The file does not say how its letters are written. If they are wrong, save it as .xlsx and upload that.")
        self.assertNotContains(self.press("save"), 'data-testid="letters"')
