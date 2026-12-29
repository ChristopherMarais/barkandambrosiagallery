"""Undo of a table with new samples (undoing.py): the numbers that its vials had, and what somebody has updated since."""
import re

from django.urls import reverse

from . import editing, loading, shown, tables, undoing
from .models import Load, Sample, Update, Vial
from .test_add_table_pages import WHERE, AddPageCase
from .test_add_tables import AddCase
from .test_edit_tables import MAJOR, MINOR
from .testing import make_sample


class NumbersTests(AddCase):
    """People write the numbers on the vials. So after Undo nothing else gets them."""

    def numbers(self, load):
        return [sample.vial.number for sample in self.new(load)]

    def test_no_other_vial_gets_them(self):
        make_sample(40)
        load = self.save(self.table(f",{MINOR},1,,,,,", f"44,{MINOR},2,,,,,", f",{MINOR},3,,,,,", f"pin,{MINOR},4,,,,,", f"40,{MINOR},5,,,,,"))
        self.assertEqual(self.numbers(load), [45, 44, 46, None, 40])
        self.assertEqual(load.report["numbers"], [[45, 46]])   # these were given here
        said = undoing.undo(load.pk, self.by)
        self.assertEqual((said["numbers"], said["given"]), ([[44, 46]], [[45, 46]]))
        self.assertEqual([*Vial.objects.values_list("number", flat=True)], [40])
        for wanted in (41, 42, 43, 47, 48):
            sample = editing.new_vial()
            editing.add(sample, {}, self.other)
            self.assertEqual(sample.vial.number, wanted)
        self.assertEqual(self.numbers(self.save(self.table(*(f",{MAJOR},{count},,,,," for count in range(1, 4))))), [49, 50, 51])

    def test_who_wrote_them_on_the_vials_writes_them_into_the_table(self):
        load = self.save(self.table(f",{MINOR},1,,Norwya,,,", f",{MINOR},2,,Norwya,,,"))
        undoing.undo(load.pk, self.by)
        editing.add(editing.new_vial(), {}, self.other)   # somebody else, in the meantime
        again = self.check(self.table(f"1,{MINOR},1,,Norway,,,", f"2,{MINOR},2,,Norway,,,"))
        self.assertEqual((again.report["questions"], {why for _, _, why in self.remarks(again, "look_at")}), ([], {"This is still empty."}))
        self.assertEqual(self.numbers(self.go_on(again)), [1, 2])

    def test_a_typing_mistake_does_not_count_for_ever(self):
        make_sample(40)
        undoing.undo(self.save(self.table(f"9999999,{MINOR},1,,,,,")).pk, self.by)
        self.assertEqual(editing.highest(), 40)
        self.assertEqual(self.numbers(self.save(self.table(f",{MINOR},1,,,,,"))), [41])

    def test_more_than_one_table(self):
        make_sample(40)
        for count in (2, 3):
            undoing.undo(self.save(self.table(*(f",{MINOR},{number},,,,," for number in range(1, count + 1)))).pk, self.by)
        self.assertEqual(self.numbers(self.save(self.table(f",{MAJOR},1,,,,,"))), [46])   # after 41 and 42, and 43 to 45

    def test_many_at_once(self):
        """No question to the database for each number that is not free."""
        Load.objects.create(kind=Load.Kind.NEW, file_name="x.csv", state=Load.State.UNDONE, report={"undone": {"numbers": [[1, 30_000]]}})
        with self.assertNumQueries(4):
            self.assertEqual(editing._next(None), 30_001)


class WhatStaysTests(AddCase):
    def there(self):
        return {*Sample.objects.values_list("pk", flat=True)}

    def test_the_table_is_saved_as_long_as_something_stays(self):
        table = self.table(*(f",{MINOR},{count},,Freedonia,Old Mill,2017-06-14," for count in range(1, 6)))
        load = self.save(table)
        new = self.new(load)
        editing.save_beetle(new[2].pk, {"sex": ("", "1 f")}, self.other)
        self.assertEqual(undoing.what_can_go(load).count, (4, 1))
        said = undoing.undo(load.pk, self.by)
        self.assertEqual((said["vials"], said["beetles"], said["stays"]), (4, 4, {"samples": 1, "count": 1, "first": [["vial", 3]]}))
        self.assertEqual(self.there(), {new[2].pk})
        load.refresh_from_db()
        self.assertEqual((load.state, load.report["undone"]), (Load.State.LOADED, said))
        self.assertEqual(undoing.what_can_go(load).count, (0, 1))
        again = self.check(table)   # what stays is here, so the table does not add it once more
        self.assertEqual((again.report["samples"], again.report["left_out"]["count"]), (4, 1))

    def test_a_correction_of_the_file_is_still_asked_about(self):
        rows = [f",{MINOR},{count},,Freedonia,Old Mill,2017-06-14,Somebody" for count in range(1, 6)]
        load = self.save(self.table(*rows))
        editing.save_vial(self.new(load)[0].vial_id, {"country": ("Freedonia", "Sylvania")}, self.other)   # so for all from that event
        self.assertEqual(undoing.undo(load.pk, self.by)["beetles"], 0)
        [question] = self.check(self.table(*(row.replace("Old Mill", "New Mill") for row in rows))).report["questions"]
        self.assertEqual((question["key"], question["count"]), ("new", 5))

    def test_the_rest_can_be_removed_and_put_back(self):
        table = self.table(f",{MINOR},1,,,,,", f"new 1,{MINOR},2,,,,,", f"new 1,{MAJOR},3,,,,,", f"40,{MINOR},4,,,,,")
        make_sample(40)
        load = self.save(table)
        first, second, third, fourth = self.new(load)
        editing.save_beetle(second.pk, {"sex": ("", "1 f")}, self.other)
        editing.save_beetle(fourth.pk, {"sex": ("", "2 f")}, self.other)
        said = undoing.undo(load.pk, self.by, rest=True)
        self.assertEqual((said["beetles"], said["stays"], said["removed"]), (
            1, {"samples": 0, "count": 0, "first": []}, {"samples": 3, "count": 2, "first": [["vial", 40], ["vial", 42]]}))
        load.refresh_from_db()
        self.assertEqual(load.state, Load.State.UNDONE)
        self.assertEqual({*Sample.objects.exclude(gone_since=None).values_list("pk", flat=True)}, {second.pk, third.pk, fourth.pk})
        self.assertNotIn(first.pk, self.there())
        self.assertEqual({(one.by, one.why) for one in Update.objects.filter(kind=Update.Kind.GONE)}, {(self.by, "Undone: samples.csv")})
        self.assertTrue(editing.put_back(second.pk, self.other))
        self.assertEqual(self.said(second).sex, "1 f")

    def test_after_that_the_same_file_makes_them_again(self):
        table = self.table(f",{MINOR},1,,,,,", f",{MINOR},2,,,,,")
        load = self.save(table)
        editing.save_beetle(self.new(load)[0].pk, {"sex": ("", "1 f")}, self.other)
        undoing.undo(load.pk, self.by, rest=True)
        again = self.save(table)
        self.assertEqual((again.report["samples"], again.report["left_out"]["count"], again.report["questions"]), (2, 0, []))

    def test_first_some_of_it_and_then_the_rest(self):
        load = self.save(self.table(*(f",{MINOR},{count},,,,," for count in range(1, 6))))
        editing.save_beetle(self.new(load)[2].pk, {"sex": ("", "1 f")}, self.other)
        undoing.undo(load.pk, self.by)
        said = undoing.undo(load.pk, self.other, rest=True)
        self.assertEqual((said["by"], said["vials"], said["beetles"], said["numbers"], said["removed"]["samples"]), ("other", 4, 4, [[1, 2], [4, 5]], 1))
        load.refresh_from_db()
        self.assertEqual(load.state, Load.State.UNDONE)

    def test_the_table_with_edits_is_undone_first(self):
        """In whatever order somebody undoes two tables: in the end nothing of them is left."""
        load = self.save(self.table(*(f",{MINOR},{count},,Freedonia,Old Mill,2017-06-14," for count in range(1, 6))))
        edits = tables.receive("edits.csv", "\n".join(("catalogNumber,country", *(f"{one.pk},Norway" for one in self.new(load)))).encode(), self.other)
        loading.check(edits.pk)
        self.go_on(edits)
        self.assertEqual(undoing.undo(load.pk, self.by)["stays"]["samples"], 5)
        self.assertEqual(undoing.undo(edits.pk, self.by)["stays"]["count"], 0)
        load.refresh_from_db()
        self.assertEqual(undoing.what_can_go(load).count, (5, 0))
        self.assertEqual(undoing.undo(load.pk, self.by)["beetles"], 5)
        self.assertFalse(Sample.objects.exists())

    def test_what_somebody_removed_already_does_not_stay(self):
        load = self.save(self.table(f",{MINOR},1,,,,,", f",{MINOR},2,,,,,"))
        first, second = self.new(load)
        editing.remove(first.pk, "Entered twice", self.other)
        self.assertEqual(undoing.what_can_go(load).count, (1, 0))
        self.assertEqual(undoing.undo(load.pk, self.by)["stays"]["samples"], 0)
        load.refresh_from_db()
        self.assertEqual(load.state, Load.State.UNDONE)
        self.assertEqual(self.there(), {first.pk})   # it can still be put back

    def test_a_vial_stays_for_a_beetle_that_can_be_put_back(self):
        """It came with another table, and both that table and what somebody updated about it are undone."""
        load = self.save(self.table(f"12,{MINOR},1,,,,,"))
        with_another = self.save(self.table(f"12,{MAJOR},2,,,,,"))
        [another] = self.new(with_another)
        edits = tables.receive("edits.csv", f"catalogNumber,lifeStage\n{another.pk},adult".encode(), self.other)
        loading.check(edits.pk)
        self.go_on(edits)
        self.assertEqual(undoing.undo(with_another.pk, self.by, rest=True)["removed"]["samples"], 1)
        undoing.undo(edits.pk, self.by)
        self.assertEqual(undoing.undo(load.pk, self.by)["stays"]["samples"], 1)
        self.assertTrue(editing.put_back(another.pk, self.by))
        self.assertEqual(self.said(another).vial.number, 12)


class PageTests(AddPageCase):
    def button(self, page):
        """(What the button says, what it asks before it does it, what it does)"""
        found = re.search(r'<button name="do" value="(\w+)"[^>]*onclick="return confirm\(\'([^"]*)\'\)"[^>]*>(.*?)</button>', page.content.decode(), re.S)
        return found and (" ".join(re.sub(r"<[^>]*>", " ", found[3]).split()), found[2], found[1])

    def add_some(self, count):
        self.add(*(f",Fictus minor,{number},,{WHERE}" for number in range(1, count + 1)))
        return self.press("save")

    def test_the_numbers_of_new_vials(self):
        page = self.add_some(3)
        self.assertIn("Write the new numbers on the vials: 1 to 3.", self.part(page, "adds-summary"))
        page = self.press("undo")
        self.assertEqual(self.part(page, "undone-numbers"), "The vial numbers 1 to 3 are not given again. If they are on the vials already, "
                                                            "write them into “vialNumber” before you upload the table again.")

    def test_no_word_about_numbers_that_the_table_gave(self):
        self.add(f"12,Fictus minor,1,,{WHERE}")
        self.assertNotContains(self.press("save"), "Write the new numbers")
        self.assertNotContains(self.press("undo"), 'data-testid="undone-numbers"')

    def test_nobody_updated_anything(self):
        page = self.add_some(2)
        self.assertEqual(self.button(page), ("Undo", "Take these samples out again?", "undo"))
        page = self.press("undo")
        self.assertEqual(self.part(page, "undone"), "2 samples are gone again.")
        self.assertIsNone(self.button(page))

    def test_some_stay(self):
        page = self.add_some(3)
        first = Vial.objects.order_by("number").first()
        editing.save_vial(first.pk, {"labNotes": ("", "x")}, self.superuser)
        page = self.client.get(Load.objects.get().page)
        self.assertEqual(self.button(page), ("Undo", "Take these samples out again? 1 of them stays, because somebody has updated it since.", "undo"))
        page = self.press("undo")
        self.assertContains(page, "Saved</h1>")
        self.assertEqual(self.part(page, "undone"), "2 samples are gone again. 1 stays, because somebody has updated it since: vial 1")
        self.assertIn("The vial numbers 2 and 3 are not given again.", self.part(page, "undone-numbers"))
        self.assertEqual(self.button(page), ("Remove 1 sample", "Remove what somebody has updated since? You can put each sample back.", "rest"))
        self.assertNotContains(page, 'data-testid="adds-all"')   # two of the three are not there any more
        self.assertContains(page, 'data-testid="in-browse"')
        page = self.press("rest")
        self.assertContains(page, "Undone</h1>")
        self.assertEqual(self.part(page, "undone"), "2 samples are gone again. 1 sample is removed, and can be put back: vial 1")
        self.assertIsNone(self.button(page))
        self.assertNotContains(page, 'data-testid="in-browse"')
        self.assertContains(self.client.get(reverse("samples_vial", args=[1])), "Put back")

    def test_nothing_can_be_taken_out(self):
        self.add_some(3)
        first = Vial.objects.order_by("number").first()
        editing.save_vial(first.pk, {"country": ("Freedonia", "Norway")}, self.superuser)   # it is the same event for all three
        page = self.client.get(Load.objects.get().page)
        self.assertEqual(self.button(page), ("Remove 3 samples", "Remove what somebody has updated since? You can put each sample back.", "rest"))
        page = self.press("rest")
        self.assertEqual(self.part(page, "undone"), "3 samples are removed, and can be put back: vial 1, vial 2, vial 3")
        self.assertNotContains(page, 'data-testid="undone-numbers"')   # the vials are still there, with their numbers

    def test_the_question_about_a_corrected_table_says_what_to_do(self):
        self.add_some(4)
        page = self.add(*(f",Fictus minor,{number},,{WHERE.replace('14 Jun', '15 Jun')}" for number in range(1, 5)))
        self.assertIn("Did you correct catches.csv? Then undo that table first. Or use “Edit many samples”: with that the vials keep their numbers.",
                      self.part(page, "are-new"))


class InWordsTests(AddCase):
    def test_numbers(self):
        for numbers, ranges, words in (((), [], ""), ((7,), [[7, 7]], "7"), ((3, 1, 2), [[1, 3]], "1 to 3"), ((1, 2, 5), [[1, 2], [5, 5]], "1, 2 and 5"),
                                       ((9, 1, 2, 3, 20, 21), [[1, 3], [9, 9], [20, 21]], "1 to 3, 9, 20 and 21")):
            self.assertEqual((shown.in_ranges(numbers), shown.ranges_in_words(shown.in_ranges(numbers))), (ranges, words))
        self.assertEqual(shown.ranges_in_words(shown.in_ranges(range(1, 100, 2))), "1, 3, 5, 7, 9, 11, 13, 15, 17, 19 and others")
