"""The pages for many new samples (adding.py): who may open them, and the way from an empty table to samples with numbers, and back."""
import io
import re
from unittest import mock

import openpyxl
from django.contrib.messages import get_messages
from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_BULK, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.models import AreaGrant

from . import adding, editing, loading, table
from .cells import GIVEN, SPECIES, VIAL
from .models import Load, Sample, Update, Vial
from .test_light_pages import words
from .test_table_pages import TablePageCase
from .testing import Form, lab_file, make_sample, make_species, person

State = Load.State
HEADINGS = "vialNumber,scientificName,individualCount,sex,country,locality,eventDate,recordedBy"
WHERE = 'Freedonia,Old Mill,14 Jun 2017,"Doe, Jane"'


class AddPageCase(TablePageCase):
    def setUp(self):
        super().setUp()
        make_species("Fictus minor", scientific_name_authority="Doe, 1900")
        make_species("Fictus major", scientific_name_authority="Roe, 1910")
        editing.start(self.superuser)

    def add(self, *rows, headings=HEADINGS, name="catches.csv"):
        """Upload a table with new samples in the window for those. The page that comes then."""
        return self.page_of(self.upload("\n".join((headings, *rows)), name, adds="yes"))

    def lines(self, page):
        """The table with new samples, as people read it: [[the text of each cell]]."""
        html = page.content.decode().split('data-testid="adds-all"')[1]
        return [[words(cell) for cell in re.findall(r"<td.*?</td>", row, re.S)] for row in re.findall(r"<tr>\s*<td.*?</tr>", html, re.S)]

    def part(self, page, name):
        """What stands in the element with this data-testid, or None."""
        found = re.search(rf'<(\w+)[^>]*data-testid="{name}"[^>]*>(.*?)</\1>', page.content.decode(), re.S)
        return found and words(found[2])


class WhoMayTests(AddPageCase):
    def test_who_may_open_the_pages(self):
        self.add(f",Fictus minor,1,,{WHERE}")
        load = Load.objects.get()
        pages = [load.page, reverse("samples_edits_state", args=[load.pk]), reverse("samples_empty_table")]
        self.client.logout()
        for page in pages:
            self.assertRedirectsToLogin(self.client.get(page))
        for user in (self.user, self.staff, person("editor", SAMPLES_EDIT), person("loader", SAMPLES_LOAD), person("down", SAMPLES_DOWNLOAD)):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 403, (user, page))
            self.assertEqual(self.client.post(load.page, {"do": "save"}).status_code, 403)
        for user in (self.by, self.superuser):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 200, (user, page))
        self.assertFalse(Sample.objects.exists())

    def test_who_may_not_edit_does_not_add_either(self):
        AreaGrant.objects.create(user=self.by, area=SAMPLES_EDIT, allowed=False)
        answer = self.upload(f"{HEADINGS}\n,Fictus minor,1,,{WHERE}", adds="yes")
        self.assertEqual(answer.status_code, 403)
        self.client.force_login(person("loader", SAMPLES_LOAD))
        answer = self.upload(f"{HEADINGS}\n,Fictus minor,1,,{WHERE}", adds="yes")
        self.assertEqual((answer.status_code, answer.json()["error"]),
                         (400, "This is a table. To edit samples with it, ask an administrator for “Edit many samples”."))
        self.assertFalse(Load.objects.exists())

    def test_the_lists_of_earlier_tables(self):
        for kind, name in ((Load.Kind.NEW, "catches.xlsx"), (Load.Kind.TABLE, "edits.xlsx")):
            Load.objects.create(kind=kind, file_name=name, state=State.LOADED, by=self.superuser)
        Load.objects.create(kind=Load.Kind.NEW, file_name="mine.xlsx", state=State.CHECKED, by=self.by)
        Load.objects.create(kind=Load.Kind.NEW, file_name="theirs.xlsx", state=State.CHECKED, by=self.superuser)
        page = self.client.get(reverse("samples_data")).content.decode()
        adds, edits = (re.search(rf'data-testid="{what}-before".*?</ul>', page, re.S)[0] for what in ("add-many", "edit-many"))
        self.assertEqual([name in adds for name in ("catches.xlsx", "mine.xlsx", "theirs.xlsx", "edits.xlsx")], [True, False, False, False])
        self.assertEqual([name in edits for name in ("catches.xlsx", "edits.xlsx")], [False, True])
        self.assertEqual(re.findall(r"<strong>(.*?)</strong>: (.*?)</p>", page), [("mine.xlsx", "waiting for you.")])   # at the top: only ones own


class SwitchDayTests(TablePageCase):
    def test_not_before_that_day(self):
        """Until then the lab gives the numbers."""
        page = self.client.get(reverse("samples_data"))
        self.assertNotContains(page, 'data-testid="open-add-many"')
        self.assertContains(page, '<p class="page-intro max-w-2xl">Edit many samples at once.</p>', html=True)
        answer = self.upload(f"{HEADINGS}\n,Fictus minor,1,,{WHERE}", adds="yes")
        self.assertEqual((answer.status_code, answer.json()["error"]), (400, adding.CLOSED))
        self.assertFalse(Load.objects.exists())
        editing.start(self.superuser)
        page = self.client.get(reverse("samples_data"))
        self.assertContains(page, 'data-testid="open-add-many"')
        self.assertContains(page, '<p class="page-intro max-w-2xl">Add or edit many samples at once.</p>', html=True)

    def test_what_the_page_says_to_each(self):
        said = {}
        for day in ("before", "after"):
            for who, switches in (("bulk", [SAMPLES_BULK]), ("load", [SAMPLES_LOAD]), ("both", [SAMPLES_LOAD, SAMPLES_BULK])):
                self.client.force_login(person(f"{who} {day}", *switches))
                said[who, day] = words(re.search(r'<p class="page-intro.*?</p>', self.client.get(reverse("samples_data")).content.decode(), re.S)[0])
            editing.start(self.superuser)
        self.assertEqual(said, {
            ("bulk", "before"): "Edit many samples at once.", ("load", "before"): "Load the samples, or download them.",
            ("both", "before"): "Load the samples, edit many of them at once, or download them.",
            ("bulk", "after"): "Add or edit many samples at once.", ("load", "after"): "Download the samples.",
            ("both", "after"): "Add or edit many samples at once, or download them."})


class EmptyTableTests(AddPageCase):
    def book(self):
        answer = self.client.get(reverse("samples_empty_table"))
        self.assertEqual(answer["Content-Disposition"], 'attachment; filename="new_samples.xlsx"')
        return openpyxl.load_workbook(io.BytesIO(b"".join(answer.streaming_content)))

    def test_it_has_all_that_can_be_filled_in(self):
        sheet = self.book()["Samples"]
        headings = [cell.value for cell in sheet[1]]
        self.assertEqual(headings[:5], [VIAL, SPECIES, "individualCount", "sex", "identifiedBy"])
        self.assertEqual({*headings}, {*adding.TO_FILL} - {GIVEN})
        self.assertEqual((len(headings), sheet.max_row, sheet.freeze_panes), (len({*headings}), 1, "B2"))

    def test_excel_says_what_belongs_in_each_column(self):
        sheet = self.book()["Samples"]
        told = {sheet.cell(1, area.min_col).value: rule.prompt for rule in sheet.data_validations.dataValidation for area in rule.sqref.ranges}
        self.assertEqual({*told}, {cell.value for cell in sheet[1]})
        self.assertEqual(told["recordedBy"], "Collected by\nFor example: Doe, Jane")
        self.assertEqual(told["country"], "Country")
        self.assertIn("next free number", told[VIAL])
        for column, text in told.items():
            self.assertLess(len(text), 256, column)   # Excel takes no more

    def test_excel_leaves_a_text_as_it_is(self):
        """ "1-2" is a day for Excel, and "007" is 7. But a day can be one, so that it does not matter how people write it."""
        sheet = self.book()["Samples"]
        ways = {}
        for letter, column in sheet.column_dimensions.items():
            for number in range(column.min, column.max + 1):
                ways[sheet.cell(1, number).value] = column.number_format
        self.assertEqual({column for column, way in ways.items() if way != "@"}, {
            VIAL, SPECIES, "individualCount", "eventDate", "dateIdentified", "decimalLatitude", "decimalLongitude", "minimumElevationInMeters",
            "maximumElevationInMeters", "coordinateUncertaintyInMeters", "public", "project"})

    def test_filled_in_and_uploaded(self):
        book = self.book()
        sheet = book["Samples"]
        place = {cell.value: cell.column for cell in sheet[1]}
        for column, value in {SPECIES: "Fictus minor", "individualCount": 3, "locality": "Old Mill", "country": "Freedonia", "eventDate": "14 Jun 2017",
                              "recordedBy": "Doe, Jane"}.items():
            sheet.cell(2, place[column]).value = value
        out = io.BytesIO()
        book.save(out)
        page = self.page_of(self.upload(out.getvalue(), "new_samples.xlsx", adds="yes"))
        self.assertEqual(self.lines(page), [["Row 2", "Vial: New", "Fictus minor 3 beetles", "Old Mill, Freedonia", "14 Jun 2017", "Collector: Doe, Jane"]])

    def test_empty_as_it_is(self):
        data = b"".join(self.client.get(reverse("samples_empty_table")).streaming_content)
        self.assertContains(self.page_of(self.upload(data, "new_samples.xlsx", adds="yes")), "There are no rows under the headings.")

    def test_the_window_explains_every_column(self):
        page = self.client.get(reverse("samples_data")).content.decode()
        [guide] = re.findall(r'<details[^>]*data-testid="columns-to-add">(.*?)</details>', page, re.S)
        told = re.findall(r"<li><code>(\w+)</code>: (.*?)</li>", guide)
        self.assertEqual([column for column, _ in told if column not in ("4711", "pin")], [column for _, its in adding.columns_in_words() for column, *_ in its])
        self.assertEqual({column for column, _ in told} - {"4711", "pin"}, {*adding.TO_FILL} - {GIVEN, VIAL})
        for word in ("<code>new 1</code>", "<code>pin</code>", "The beetles", "Collecting event", "This vial"):
            self.assertIn(word, guide)
        self.assertIn(f'href="{reverse("samples_empty_table")}"', page)


class FromTableToVialsTests(AddPageCase):
    def test_the_whole_way_and_back(self):
        make_sample(40, public=False)
        page = self.add(f",Fictus minor,1,1 f,{WHERE}", f"new 1,Fictus major,2,,{WHERE}", "new 1,Unheardof dubius,3,,,,,", f"pin,Fictus major,1,,{WHERE}",
                        "40,Fictus minor,5,,,,,", f"70,,,,{WHERE}")
        for text in ("Check before saving</h1>", "<strong>catches.csv</strong> is not saved yet.", 'data-testid="save"', "You can undo it later."):
            self.assertContains(page, text)
        self.assertEqual(self.part(page, "adds-summary"),
                         "6 new samples in 3 new vials, on 1 pin or slide and in 1 vial that is here already, from 1 collecting event.")
        self.assertEqual(self.lines(page), [
            ["Row 2", "Vial: New", "Fictus minor 1 beetle, 1 f", "Old Mill, Freedonia", "14 Jun 2017", "Collector: Doe, Jane"],
            ["Row 3", "Vial: New", "Fictus major 2 beetles", "Old Mill, Freedonia", "14 Jun 2017", "Collector: Doe, Jane"],
            ["Row 4", "Vial: With row 3", "Unheardof dubius not in our list 3 beetles", "Old Mill, Freedonia", "14 Jun 2017", "Collector: Doe, Jane"],
            ["Row 5", "Vial: None", "Fictus major 1 beetle", "Old Mill, Freedonia", "14 Jun 2017", "Collector: Doe, Jane"],
            ["Row 6", "Vial: 40", "Fictus minor 5 beetles", "", "", ""],
            ["Row 7", "Vial: 70", "Not identified", "Old Mill, Freedonia", "14 Jun 2017", "Collector: Doe, Jane"]])
        self.assertNotContains(page, 'data-testid="in-browse"')
        self.assertEqual(Sample.objects.count(), 1)

        page = self.press("save")
        for text in ("Saved</h1>", "<strong>catches.csv</strong>, saved by bulk on ", 'data-testid="undo"', "Write the new numbers on the vials: 71 and 72."):
            self.assertContains(page, text)
        self.assertNotContains(page, 'data-testid="save"')
        records = [*Sample.objects.order_by("pk").values_list("pk", flat=True)][1:]
        self.assertEqual([line[1] for line in self.lines(page)], ["Vial: 71", "Vial: 72", "Vial: 72", f"Vial: Record {records[3]}", "Vial: 40", "Vial: 70"])
        self.assertEqual({*Vial.objects.values_list("number", flat=True)}, {40, 70, 71, 72, None})

        page = self.press("undo")
        self.assertContains(page, "<strong>catches.csv</strong> was undone by bulk on ")
        self.assertEqual(self.part(page, "undone"), "6 samples are gone again.")
        for gone in ("adds-summary", "adds-all", "undo", "in-browse"):
            self.assertNotContains(page, f'data-testid="{gone}"')
        self.assertEqual([*Vial.objects.values_list("number", flat=True)], [40])

    def test_the_samples_of_a_table_in_browse(self):
        """There people can also download them, with the numbers that they got."""
        make_sample(40)
        self.add(f",Fictus minor,1,1 f,{WHERE}", "40,Fictus major,2,,,,,", f"pin,Fictus major,1,,{WHERE}")
        page = self.press("save")
        load = Load.objects.get()
        address = re.search(r'<a href="([^"]*)"[^>]*data-testid="in-browse"', page.content.decode())[1].replace("&amp;", "&")
        self.assertEqual(address, f"{reverse('samples')}?table={load.pk}&sort=oldest")
        page = self.client.get(address)
        first, new = Sample.objects.first(), [*load.updates.filter(table=Update.BEETLE).order_by("pk").values_list("number", flat=True)]
        self.assertEqual([int(one) for one in re.findall(r'data-record="(\d+)"', page.content.decode())], [new[1], new[0], new[2]])   # 40, 41, a pin
        self.assertContains(page, "Saved with: catches.csv")
        self.assertContains(page, f'<input type="hidden" name="table" value="{load.pk}">')
        out = io.BytesIO(b"".join(self.client.get(reverse("samples_table") + f"?table={load.pk}").streaming_content))
        self.assertEqual({row[1] for row in openpyxl.load_workbook(out)["Samples"].iter_rows(min_row=2, values_only=True)}, {*new})
        editing.add(editing.new_beetle(new[0]), {"individualCount": (None, 9)}, self.user)   # somebody puts another one in the new vial
        self.assertEqual({int(one) for one in re.findall(r'data-record="(\d+)"', self.client.get(address).content.decode())}, {*new})
        # Who adds nothing is not told what others upload: for them the filter is not there
        self.client.force_login(person("reader", SAMPLES_BROWSE, SAMPLES_PRIVATE))
        page = self.client.get(address)
        self.assertNotContains(page, "catches.csv")
        self.assertEqual({int(one) for one in re.findall(r'data-record="(\d+)"', page.content.decode())}, {first.pk, *new, Sample.objects.last().pk})

    def test_the_samples_that_a_table_edited_in_browse(self):
        first, second, _ = (make_sample(number, country="Norwya") for number in (12, 13, 14))
        make_sample(12)
        page = self.page_of(self.upload(f"catalogNumber,country,sex\n{first.pk},Norway,\n{second.pk},,f"))
        page = self.press("save")
        self.assertContains(page, f'<a href="{reverse("samples")}?table={Load.objects.get().pk}"')
        page = self.client.get(reverse("samples") + f"?table={Load.objects.get().pk}")
        self.assertEqual(self.part(page, "samples-found"), "3 samples in 2 vials")
        copy = Load.objects.create(kind=Load.Kind.COPY, file_name="lab.sql", state=State.LOADED)
        Update.objects.create(load=copy, table=Update.BEETLE, number=first.pk, kind=Update.Kind.UPDATED)
        page = self.client.get(reverse("samples") + f"?table={copy.pk}")   # a copy of the lab's database is no table
        self.assertNotContains(page, "lab.sql")
        self.assertContains(page, 'data-testid="samples-none"')

    def test_what_is_wrong(self):
        page = self.add(",Fictus minor,many,,Freedonia,Old Mill,30 Feb 2017,", ",Fictus minor,1,,,,,")
        for text in ("Nothing is saved</h1>", "Please correct the table, and upload it again.", 'data-testid="errors"', "“many”", "row 2", "There is no such day.",
                     f'href="{reverse("samples_data")}#add"'):
            self.assertContains(page, text)
        for button in ("save", "discard", "undo"):
            self.assertNotContains(page, f'value="{button}"')
        self.assertNotContains(page, 'data-testid="adds-all"')
        for data, problem in (("Name,Age\nx,12", adding.NO_HEADINGS), ("uffeID,country,editedByUser,dateLastModified\n1,Norway,x,y", adding.THE_LABS_OWN)):
            self.assertEqual(self.part(self.page_of(self.upload(data, adds="yes")), "edits-problem"), problem)
        self.assertFalse(Sample.objects.exists())

    def test_what_is_not_used(self):
        self.add(*(f",Fictus minor,{count},,{WHERE}" for count in range(1, 8)))
        self.press("save")
        records = [*Sample.objects.order_by("pk").values_list("pk", flat=True)]
        rows = [f",Fictus minor,{count},,{WHERE},x,Fictini" for count in range(1, 9)]
        page = self.add(*rows, "99,,,,,,,,,", headings=f"{HEADINGS},Shelf,tribe")
        said = self.part(page, "left-out")
        self.assertIn("7 rows are here already: " + ", ".join(f"row {row} (record {record})" for row, record in zip(range(2, 7), records)) + " and others", said)
        self.assertIn("1 row says nothing about a beetle No such column here: “Shelf” Filled in here by itself: Tribe (8)", said)
        self.assertEqual([line[0] for line in self.lines(page)], ["Row 9"])

    def test_a_table_with_nothing_new(self):
        self.add(f",Fictus minor,1,,{WHERE}")
        self.press("save")
        page = self.add(f",Fictus minor,1,,{WHERE}")
        self.assertContains(page, "<strong>catches.csv</strong> says nothing new.")
        self.assertNotContains(page, 'data-testid="save"')
        self.assertContains(self.press("discard"), "was discarded on")

    def test_who_they_belong_to_and_who_can_see_them(self):
        for number in range(1, 4):
            make_sample(number, rightsHolder="The lab", ownerInstitutionCode="FREE")
        page = self.add(f",Fictus minor,1,,{WHERE},yes", f",Fictus minor,2,,{WHERE},", headings=f"{HEADINGS},public")
        self.assertEqual(self.part(page, "owner"), "Owner: The lab; FREE")
        self.assertEqual(self.part(page, "edits-public"), "1 sample becomes public, for everybody with “Browse samples”.")
        self.assertEqual(self.part(self.press("save"), "edits-public"), "1 sample became public, for everybody with “Browse samples”.")

    def test_more_than_the_page_lists(self):
        with mock.patch.object(adding, "LISTED", 3):
            page = self.add(*(f",Fictus minor,{count},,{WHERE}" for count in range(1, 6)))
        self.assertEqual(len(self.lines(page)), 3)
        self.assertContains(page, "These are the first 3 of 5.")

    def test_a_busy_table_asks_for_its_state(self):
        load = Load.objects.create(kind=Load.Kind.NEW, file_name="x.xlsx", state=State.CHECKING, by=self.by)
        self.assertContains(self.client.get(load.page), f'data-ask="{reverse("samples_edits_state", args=[load.pk])}"')
        self.assertEqual(self.client.get(reverse("samples_edits_state", args=[load.pk])).json(), {"state": "checking", "takes_long": False})

    def test_what_stays_when_it_is_undone(self):
        self.add(f",Fictus minor,1,,{WHERE}", f",Fictus major,1,,{WHERE}")
        self.press("save")
        first = Vial.objects.order_by("number").first()
        editing.save_vial(first.pk, {"labNotes": ("", "x")}, self.superuser)
        page = self.press("undo")
        self.assertEqual(self.part(page, "undone"), "1 sample is gone again. 1 stays, because somebody has updated it since: vial 1")
        self.assertEqual([*Vial.objects.values_list("number", flat=True)], [1])


class QuestionTests(AddPageCase):
    def test_rows_that_look_like_corrections(self):
        rows = [f",Fictus minor,{count},,{WHERE}" for count in range(1, 5)]
        self.add(*rows)
        self.press("save")
        first, wrong = Load.objects.get(), Sample.objects.order_by("pk").last()
        page = self.add(*rows[:3], f",Fictus minor,4,,{WHERE.replace('14 Jun', '15 Jun')}")
        self.assertContains(page, f'<strong>Did you correct <a href="{first.page}"')
        self.assertContains(page, "1 of its samples is not in this table: ")
        self.assertContains(page, f'<a href="{reverse("samples_record", args=[wrong.pk])}"')
        form = Form(page, "edits-form")
        self.assertNotIn("new", form.values)   # nobody has said it yet
        self.assertContains(page, '<input type="checkbox" name="new" value="new" form="edits-form" required')
        page = self.press("save")
        self.assertContains(page, "Nothing is saved yet. Say first that these are new samples.")
        self.assertEqual(Load.objects.first().state, State.CHECKED)
        self.assertContains(self.press("save", new="new"), "saved by bulk on ")
        self.assertEqual(Sample.objects.count(), 5)

    def test_something_else_came_in_between(self):
        """Somebody made the vial after the check. So the row says something else than what the page has shown."""
        self.add(f"70,Fictus minor,1,,{WHERE}")
        make_sample(70, species="Fictus major", public=False, country="Freedonia", locality="Old Mill", eventDate="2017-06-14", recordedBy="Doe, Jane")
        page = self.press("save")
        self.assertContains(page, "Something was updated since you looked at this. Please look at it once more.")
        self.assertContains(page, '<input type="hidden" name="seen" value="yes" form="edits-form">')
        self.assertEqual((Load.objects.get().state, self.part(page, "adds-summary")), (State.CHECKED, "1 new sample in 1 vial that is here already."))
        answer = self.client.post(Load.objects.get().page, {"do": "save"})   # from a page that was open before that
        self.assertEqual([str(one) for one in get_messages(answer.wsgi_request)], ["Nothing is saved yet. Something was updated since you looked at it."])
        self.assertContains(self.press("save", seen="yes"), "saved by bulk on ")
        self.assertEqual(Sample.objects.filter(vial__number=70).count(), 2)

    def test_answers_that_are_none(self):
        rows = [f",Fictus minor,{count},,{WHERE}" for count in range(1, 5)]
        self.add(*rows)
        self.press("save")
        self.add(*rows[:3], f",Fictus minor,4,,{WHERE.replace('14 Jun', '15 Jun')}")
        for answer in ("yes", "", "all"):
            self.press("save", new=answer)
            self.assertEqual(Load.objects.first().state, State.CHECKED)


class WhichFileTests(AddPageCase):
    def test_each_window_says_where_the_other_kind_goes(self):
        sample = make_sample(12, country="Norway")
        page = self.page_of(self.upload(f"catalogNumber,country\n{sample.pk},Sweden", adds="yes"))
        self.assertContains(page, "For samples that are here already there is “Edit many samples”.")
        page = self.page_of(self.upload(f"{HEADINGS}\n,Fictus minor,1,,{WHERE}"))
        self.assertContains(page, "This row has no vial number. For new samples there is “Add many samples”.")
        page = self.page_of(self.upload("scientificName,country\nFictus minor,Norway"))
        self.assertContains(page, "For new samples there is “Add many samples”.")
        copy = lab_file({"resources": [{"uffeID": 1}]})
        self.client.force_login(person("both", SAMPLES_LOAD, SAMPLES_BULK))
        self.assertEqual(self.upload(copy, "lab.sqlite", adds="yes").json()["error"], loading.ENDED)

    def test_the_download_has_nothing_that_the_empty_table_does_not_explain(self):
        """Who copies rows from the one to the other finds the same headings."""
        self.assertLess({*adding.columns_to_fill_in()}, {*table.COLUMNS})
