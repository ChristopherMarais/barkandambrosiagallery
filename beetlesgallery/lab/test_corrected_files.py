"""Who corrects a table in the file and uploads that again would have every beetle here twice. So the page asks (adding.look_for_corrections)."""
from datetime import timedelta

from django.utils import timezone

from . import adding
from .models import Load
from .test_add_tables import AddCase
from .test_edit_tables import MAJOR, MINOR


class CorrectedFileTests(AddCase):
    def catches(self, rows=6, year=2016, place="Old Mill"):
        return self.table(*(f",{MINOR if row % 2 else MAJOR},{row},,Freedonia,{place},{year}-06-14,Somebody" for row in range(1, rows + 1)))

    def is_asked(self, data, name, days=0, by=None):
        """Whether the page asks when this comes so many days after the first table."""
        Load.objects.filter(state=Load.State.LOADED).update(state_since=timezone.now() - timedelta(days=days))
        self.by, before = by or self.by, self.by
        load = self.check(data, name=name)
        self.by = before
        return [one["key"] for one in load.report["questions"]] == ["new"]

    def test_the_same_file_under_another_name(self):
        self.go_on(self.check(self.catches(rows=4), name="catches.csv"))
        better = self.catches(rows=4, year=2017)
        for name in ("catches.csv", "catches (1).csv", "Catches(2).xlsx", "catches - Copy.csv", "catches - Copy (3).csv", "catches_corrected.csv", "catches v2.csv", "catches_final.csv"):
            self.assertTrue(self.is_asked(better, name), name)
            self.assertTrue(self.is_asked(better, name, days=20), name)
        self.assertFalse(self.is_asked(better, "catches.csv", days=40))
        for name in ("other.csv", "catches2.csv", "my catches.csv"):   # this can be the next one, and four that are alike say nothing
            self.assertFalse(self.is_asked(better, name), name)

    def test_nearly_all_of_it_under_any_name(self):
        self.go_on(self.check(self.catches(rows=10), name="catches.csv"))
        better = self.catches(rows=10, year=2017)
        self.assertTrue(self.is_asked(better, "june.csv", days=20))
        self.assertFalse(self.is_asked(better, "june.csv", by=self.other))   # somebody else has catches of their own
        self.assertFalse(self.is_asked(better, "june.csv", days=40))
        self.assertTrue(self.is_asked(self.catches(rows=8, year=2017), "june.csv"))
        self.assertFalse(self.is_asked(self.catches(rows=7, year=2017), "june.csv"))    # these are only 7 of the 10
        self.assertFalse(self.is_asked(self.catches(rows=13, year=2017), "june.csv"))   # and here 3 of the 13 are new
        self.assertFalse(self.is_asked(self.catches(rows=10, year=2017, place="Elsewhere").replace("Somebody", "Somebody else"), "june.csv"))

    def test_the_bare_name(self):
        for name in ("Catches.csv", "catches.XLSX", "catches (12).csv", "catches (1) (1).csv", "catches - Copy (2).csv", "catches_corrected_v3.csv", "catches_ _(1).csv",
                     "catches final (1).csv", "catches"):
            self.assertEqual(adding.bare_name(name), "catches", name)
        for name in ("catches 2.csv", "catches2.csv", "catches 2026-06.csv", "copy.csv", "(1).csv", ".csv"):
            self.assertNotEqual(adding.bare_name(name), "catches", name)
        self.assertNotEqual(adding.bare_name("copy.csv"), adding.bare_name("final.csv"))
