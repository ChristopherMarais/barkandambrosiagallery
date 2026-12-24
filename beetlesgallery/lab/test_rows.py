"""The lab's own rows (rows.py): what comes out is what went in, however they are packed."""
import json
from datetime import UTC, datetime

from django.test import TestCase

from .models import PackedRows
from .rows import TOGETHER, Row, all_rows, put_rows, rows_with

GONE = datetime(2026, 5, 2, 10, 0, 0, 123456, tzinfo=UTC)


class RowsTests(TestCase):
    def assertHas(self, table, *rows):
        """These rows and no others, in this order. Written out, because for Python 12 and 12.0 are the same."""
        self.assertEqual(repr(list(all_rows(table))), repr(list(rows)))
        self.assertEqual(repr(sorted(rows_with(table, [row.number for row in rows]).items())), repr([(row.number, row) for row in rows]))

    def test_what_comes_out_is_what_went_in(self):
        row = Row(7, {
            "whole": 12, "with a dot": 12.0, "text": "12", "nothing": "", "zero": 0, "zero with a dot": 0.0, "below zero": -82.3,
            "small": 0.0001, "tiny": 1e-07, "exact": 29.653815000000002, "large": 2 ** 63, "letters": "\u00e9 \u6797 \U0001f332",
            "lines": "two\r\nlines\tand \\ \" ' /", "spaces": "  a  b ", "looks like nothing": "null", "a day": "0000-00-00 00:00:00"})
        put_rows("resources", [row])
        self.assertHas("resources", row)
        self.assertNotIn("not filled in", rows_with("resources", [7])[7].values)

    def test_a_block_is_filled_bit_by_bit(self):
        one, two, three = (Row(number, {"locality": f"Place {number}"}) for number in (1, 2, 3))
        put_rows("resources", [three])
        put_rows("resources", [one])
        self.assertHas("resources", one, three)
        put_rows("resources", [two, corrected := Row(3, {"locality": "There"})])
        self.assertHas("resources", one, two, corrected)
        self.assertEqual(PackedRows.objects.count(), 1)

    def test_a_row_that_is_gone_and_comes_back(self):
        one, two = Row(1, {"locality": "Here"}), Row(2, {"locality": "There"})
        put_rows("resources", [one, two])
        put_rows("resources", [two._replace(gone_since=GONE)])
        self.assertHas("resources", one, Row(2, {"locality": "There"}, GONE))
        put_rows("resources", [two])
        self.assertHas("resources", one, two)

    def test_numbers_far_apart(self):
        numbers = [0, 1, TOGETHER - 1, TOGETHER, 10 * TOGETHER, 2 ** 31 - 1]
        rows = {number: Row(number, {"locality": f"Place {number}"}) for number in numbers}
        put_rows("resources", [rows[number] for number in reversed(numbers)])
        self.assertHas("resources", *rows.values())
        self.assertEqual(rows_with("resources", [TOGETHER, TOGETHER + 1, 12345678]), {TOGETHER: rows[TOGETHER]})   # without its neighbours
        blocks = PackedRows.objects.order_by("block").values_list("block", flat=True)
        self.assertEqual(list(blocks), [0, 1, 10, 42949672])   # what was packed before has to be found by the same numbers later

    def test_each_table_has_its_own(self):
        sample, name = Row(1, {"locality": "Here"}), Row(1, {"scientificName": "Madeupus exemplum"})
        put_rows("resources", [sample])
        put_rows("taxa", [name])
        self.assertHas("resources", sample)
        self.assertHas("taxa", name)
        self.assertHas("projects")

    def test_nothing_to_do(self):
        put_rows("resources", iter(()))
        self.assertEqual((rows_with("resources", iter(())), list(all_rows("resources"))), ({}, []))

    def test_putting_rows_in_while_going_through_them(self):
        """That is how a load marks the ones that are gone (loading.compare)."""
        rows = [Row(number, {"locality": f"Place {number}"}) for number in range(3 * TOGETHER)]
        put_rows("resources", rows)
        seen = []
        for row in all_rows("resources"):
            seen.append(row)
            put_rows("resources", [row._replace(gone_since=GONE), Row(row.number + 1000, {})])
        self.assertEqual(seen, rows)
        self.assertEqual(sum(row.gone_since == GONE for row in all_rows("resources")), len(rows))

    def test_they_take_little_room_and_few_queries(self):
        rows = [Row(number, {"locality": f"Place {number}", "country": "Freedonia", "recordedBy": "Doe, Jane", "eventDate": "2017-06-14"})
                for number in range(10 * TOGETHER)]
        with self.assertNumQueries(2):   # what is there already, and then all of it
            put_rows("resources", rows)
        packed = PackedRows.objects.values_list("content", flat=True)
        self.assertEqual(len(packed), 10)
        self.assertLess(sum(map(len, packed)) * 5, len(json.dumps([row.values for row in rows])))
        with self.assertNumQueries(1):
            self.assertEqual(len(rows_with("resources", range(5, 10 * TOGETHER, 7))), 71)
