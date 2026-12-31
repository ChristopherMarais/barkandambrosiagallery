"""A table with new samples (adding.py): what each row makes, what is here already, what is wrong or looks like it, and Undo."""
import io
from datetime import date, datetime, timedelta

import openpyxl
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import adding, editing, loading, undoing
from .loading import Unusable
from .models import Event, Identification, Load, Name, Project, Sample, SwitchDay, Update, Vial
from .test_edit_tables import MAJOR, MINOR, TableCase
from .testing import make_sample, make_species

HEADINGS = "vialNumber,scientificName,individualCount,sex,country,locality,eventDate,recordedBy"
ROW = f"{MINOR},1,1 f,Freedonia,Old Mill,2017-06-14,\"Doe, Jane\""


class AddCase(TableCase):
    receive = staticmethod(adding.receive)

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        SwitchDay.objects.create()

    def table(self, *rows, headings=HEADINGS):
        return "\n".join((headings, *rows))

    def remarks(self, load, which):
        """Without the headings of the file."""
        return [(column.split(" (")[0], text, why) for column, text, why in super().remarks(load, which)]

    def new(self, load):
        """The samples that a table added, in its order."""
        return [self.said(Sample(pk=pk)) for pk in load.updates.filter(table=Update.BEETLE).order_by("pk").values_list("number", flat=True)]

    def where(self, load, which):
        return {one["why"]: [line for _, line in one["where"]] for one in load.report[which]["first"]}

    def wrong(self, *rows, headings=HEADINGS):
        """[(the column, the text in it, what is wrong with it, what it could be)] of a table that cannot be saved."""
        load = self.check(self.table(*rows, headings=headings))
        self.assertEqual((load.state, load.problem), (Load.State.FAILED, "Please correct the table, and upload it again."), load.report)
        self.assertFalse(load.updates.exists())
        return [(one["column"].split(" (")[0], one["text"], one["why"], one["instead"]) for one in load.report["errors"]["first"]]


class WhatARowMakesTests(AddCase):
    def test_a_vial_for_each_row(self):
        make_sample(40)
        load = self.save(self.table(f",{ROW}", f",{MAJOR},3,,,,,"))
        first, second = self.new(load)
        self.assertEqual([one.vial.number for one in (first, second)], [41, 42])
        event = first.vial.event
        self.assertEqual((event.country, event.locality, event.eventDate, event.first_day, event.recordedBy),
                         ("Freedonia", "Old Mill", "2017-06-14", date(2017, 6, 14), "Doe, Jane"))
        self.assertEqual((first.individualCount, first.sex, first.current.taxon.scientific_name, first.current.scientificName, first.current.name.name),
                         (1, "1 f", MINOR, MINOR, MINOR))
        self.assertEqual((second.individualCount, second.current.taxon.scientific_name, second.vial.event.country), (3, MAJOR, ""))
        self.assertEqual({(one.entered_by, one.entered_on) for one in (first, second)}, {(editing.name_of(self.by), timezone.localdate())})
        self.assertEqual([load.report[name] for name in ("rows", "samples", "vials", "pins", "into", "events", "public", "no_beetle")], [2, 2, 2, 0, 0, 2, 0, 0])
        self.assertEqual({(one.kind, one.by, one.why, one.table) for one in load.updates.all()},
                         {("added", self.by, "Table: samples.csv", "vial"), ("added", self.by, "Table: samples.csv", "beetle")})
        self.assertEqual(bytes(load.content), b"")

    def test_every_field_can_be_filled_in(self):
        """Each column that a form has is one here."""
        said = {"scientificName": MAJOR, "verbatimIdentification": "a", "typeStatus": "holotype", "identifiedBy": "Roe, Rick", "dateIdentified": "2018",
                "identificationReferences": "b", "identificationRemarks": "c", "individualCount": "3", "sex": "1 f, 2 m", "lifeStage": "adult",
                "occurrenceRemarks": "d", "associatedOccurrences": "e", "country": "Freedonia", "stateProvince": "North", "county": "Mudd", "locality": "Old Mill",
                "decimalLatitude": "29.65", "decimalLongitude": "-82,3", "geodeticDatum": "WGS84", "coordinateUncertaintyInMeters": "30", "verbatimCoordinates": "f",
                "verbatimCoordinateSystem": "g", "georeferenceProtocol": "h", "georeferenceSources": "i", "georeferenceRemarks": "j", "minimumElevationInMeters": "3",
                "maximumElevationInMeters": "12", "verbatimElevation": "k", "eventDate": "14 Jun 2017", "verbatimEventDate": "l", "recordedBy": "Doe, Jane",
                "associatedCollectors": "Roe, Rick", "samplingProtocol": "m", "samplingEffort": "n", "trapType": "o", "trapLure": "p", "trapSubstrate": "q",
                "fieldNotes": "r", "fieldNumber": "007", "associatedTaxa": "Pinus", "preparations": "ethanol", "storageLocation": "s", "rightsHolder": "t",
                "ownerInstitutionCode": "u", "institutionCode": "v", "collectionCode": "w", "labNotes": "x", "project": "Big one", "public": "yes", "vialNumber": "77"}
        self.assertEqual({*said}, {*adding.TO_FILL} - {"nameAsGiven"})
        load = self.save("{}\n{}".format(",".join(said), ",".join(f'"{text}"' for text in said.values())))
        [sample] = self.new(load)
        now = {column: value for thing in (sample.current, sample, sample.vial.event, sample.vial) for column, value in vars(thing).items()}
        self.assertEqual({column: now[column] for column in said if column in now and column != "eventDate"}, {
            column: text for column, text in said.items() if column in now and column != "eventDate"} | {
            "individualCount": 3, "decimalLatitude": 29.65, "decimalLongitude": -82.3, "coordinateUncertaintyInMeters": 30,
            "minimumElevationInMeters": 3, "maximumElevationInMeters": 12})
        self.assertEqual((sample.vial.event.eventDate, sample.vial.project.name, sample.vial.is_public, sample.vial.number), ("2017-06-14", "Big one", True, 77))
        self.assertEqual((load.report["public"], load.report["projects"]), (1, [sample.vial.project_id]))

    def test_the_check_saves_nothing_and_uses_up_no_record_number(self):
        before = make_sample(40)
        for _ in range(2):
            load = self.check(self.table(f",{ROW}", f",{ROW}"))
            self.assertEqual((load.state, load.report["samples"]), (Load.State.CHECKED, 2))
        self.assertEqual([table.objects.count() for table in (Sample, Vial, Event, Update, Name)], [1, 1, 1, 0, 0])
        self.assertEqual([one.pk for one in self.new(self.go_on(load))], [before.pk + 1, before.pk + 2])

    def test_a_check_does_not_say_which_numbers_they_get(self):
        make_sample(40)
        load = self.check(self.table(f",{ROW}", f"50,{ROW}"))
        self.assertEqual([(one["row"], one["number"], one["record"]) for one in load.report["new"]], [(2, None, None), (3, 50, None)])
        load = self.go_on(load)
        self.assertEqual([(one["row"], one["number"]) for one in load.report["new"]], [(2, 51), (3, 50)])
        self.assertEqual([one["record"] for one in load.report["new"]], [one.pk for one in self.new(load)])

    def test_a_line_for_each_new_sample(self):
        make_species("Novus sp. undetermined", genus="Novus", species="sp. undetermined")
        load = self.check(self.table(f",{ROW}", "pin,Unknownus dubius,,,,,,"))
        first, second = load.report["new"]
        self.assertEqual(first, {"row": 2, "number": None, "is_here": False, "is_pin": False, "with": None, "record": None, "species": MINOR, "is_known": True,
                                 "beetles": "1 beetle, 1 f", "place": "Old Mill, Freedonia", "when": "14 Jun 2017", "who": "Doe, Jane"})
        self.assertEqual((second["species"], second["is_known"], second["is_pin"]), ("Unknownus dubius", False, True))

    def test_an_excel_file(self):
        """Days and numbers in it are no texts, and people write a title over a table."""
        book = openpyxl.Workbook()
        for line in (["Trap catches"], [], ["Vial number", "Species", "Number of beetles", "Collected on", "Latitude", "Longitude", "Public: yes, no, or from which day on"],
                     [12, MINOR, 3, datetime(2017, 6, 14), 29.65161234567, -82.3, True]):
            book.active.append(line)
        out = io.BytesIO()
        book.save(out)
        load = self.go_on(self.check(out.getvalue(), "catches.xlsx"))
        [sample] = self.new(load)
        self.assertEqual((sample.vial.number, sample.individualCount, sample.vial.event.eventDate, sample.vial.event.coordinates, sample.vial.is_public),
                         (12, 3, "2017-06-14", (29.651612, -82.3), True))
        self.assertEqual(load.report["new"][0]["row"], 4)

    def test_the_genus_in_a_column_of_its_own(self):
        for headings, row in (("genus,specificEpithet,country", "Fictus,minor,X"), ("Genus,Species,Country", "Fictus,minor,X"),
                              ("genus,specificEpithet,scientificName,country", f"Fictus,minor,{MINOR},X"), ("genus,nameAsGiven,country", f"Fictus,{MINOR},X")):
            with self.subTest(headings):
                load = self.save(self.table(row, headings=headings))
                self.assertEqual(self.new(load)[0].current.taxon.scientific_name, MINOR)
                self.assertEqual(bool(load.report["read_only"]), "Name" in headings or "nameAs" in headings)   # then nothing is made of them
                undoing.undo(load.pk, self.by)
        load = self.save(self.table("Fictus,,X", headings="genus,specificEpithet,country"))
        self.assertEqual(self.new(load)[0].current.scientificName, "Fictus")

    def test_one_collecting_event_for_all_that_say_the_same(self):
        there = make_sample(40, country="Freedonia", locality="Old Mill", eventDate="2017-06-14", recordedBy="Doe, Jane")
        load = self.save(self.table(f",{ROW}", f",{ROW}", f",{MAJOR},1,,Sylvania,Old Mill,2018,", f",{MAJOR},2,,Sylvania,Old Mill,2018,"))
        events = [one.vial.event_id for one in self.new(load)]
        self.assertEqual(events[:2], [there.vial.event_id] * 2)
        self.assertEqual(len({*events}), 4 - 1)   # nobody knows on which day in 2018, or by whom, so those can be two
        self.assertEqual((load.report["events"], Event.objects.count()), (3, 3))

    def test_a_project_that_is_new(self):
        load = self.save(self.table(",Big one", ",big one", headings="vialNumber,project"))
        self.assertEqual([one.vial.project.name for one in self.new(load)], ["Big one"] * 2)
        self.assertEqual(self.remarks(load, "look_at")[0], ("Project", "Big one", "There is no project with this name yet."))

    def test_who_they_belong_to(self):
        """Like in the form for one: what most vials say, but nothing else than what is in the table."""
        for number, owner in ((1, "UF"), (2, "UF"), (3, "MSU")):
            make_sample(number, rightsHolder=owner, ownerInstitutionCode=f"{owner} lab")
        load = self.save(self.table(f"{MINOR},", f"{MAJOR},", f"{MINOR},msu", f"{MINOR},Other", f"{MAJOR},CLEAR", headings="scientificName,rightsHolder"))
        self.assertEqual([(one.vial.rightsHolder, one.vial.ownerInstitutionCode) for one in self.new(load)],
                         [("UF", "UF lab"), ("UF", "UF lab"), ("MSU", "MSU lab"), ("Other", ""), ("", "")])
        self.assertEqual(load.report["owner"], {"says": "UF; UF lab", "count": 2})

    def test_nothing_is_filled_in_when_nobody_wrote_it_before(self):
        self.assertEqual(self.save(self.table(f",{ROW}")).report["owner"], {"says": "", "count": 0})


class WhichVialTests(AddCase):
    def numbers(self, *texts):
        """Which vial each of these rows gets, each with another kind of beetle."""
        load = self.save(self.table(*(f"{text},{index}" for index, text in enumerate(texts, 1)), headings="vialNumber,individualCount"))
        return [one.vial.number for one in self.new(load)], [one.vial_id for one in self.new(load)]

    def test_a_new_one(self):
        make_sample(40)
        texts = ("", "new", "New", "new vial", "next", "Next free number", "the next free vial number", "NEW ONE", "new number")
        self.assertEqual(self.numbers(*texts)[0], [*range(41, 41 + len(texts))])

    def test_none(self):
        numbers, vials = self.numbers("pin", "Pinned", "on a pin", "slide", "none", "no", "No vial", "pins")
        self.assertEqual((numbers, len({*vials})), ([None] * 8, 8))

    def test_the_same_new_one(self):
        make_sample(40)
        self.assertEqual(self.numbers("new 1", "new 2", "New 1", "new1", "new vial 1", "new: trap 3", "new trap 3", "", "new #1")[0],
                         [41, 42, 41, 41, 41, 43, 43, 44, 41])

    def test_a_number(self):
        make_sample(40)
        load = self.save(self.table("50,1", "Vial 51,2", "50.0,3", "40,4", ",5", "vial_60,6", headings="vialNumber,individualCount"))
        self.assertEqual([one.vial.number for one in self.new(load)], [50, 51, 50, 40, 61, 60])
        self.assertEqual([load.report[name] for name in ("samples", "vials", "into")], [6, 4, 1])
        self.assertEqual([one["is_here"] for one in load.report["new"]], [False, False, False, True, False, False])

    def test_the_next_free_one_is_on_no_image(self):
        from beetlesgallery.beetles_app.testing import make_beetle
        make_sample(40)
        for number in (41, 43):
            make_beetle(depicts_specimen=f"Vial_{number}")
        self.assertEqual(self.numbers("", "", "")[0], [42, 44, 45])

    def test_what_is_no_number(self):
        wrong = self.wrong("A,1", "12-13,1", "UFFE 12,1", "0,1", "99999999,1", "Jun-17,1", "12.5,1", headings="vialNumber,individualCount")
        self.assertEqual({(column, why) for column, _, why, _ in wrong}, {("Vial number", adding.NOT_A_NUMBER)})
        self.assertEqual([(text, instead) for _, text, _, instead in wrong],
                         [("A", ["new A"]), ("12-13", []), ("UFFE 12", ["new UFFE 12"]), ("0", []), ("99999999", []), ("Jun-17", ["new Jun-17"]), ("12.5", [])])

    def test_what_is_said_about_a_vial_is_said_once(self):
        load = self.save(self.table(f"new 1,{MINOR},1,,Freedonia,Old Mill,2017-06-14,", f"new 1,{MAJOR},2,,,,,", "new 1,Fictus,3,,,,14 Jun 2017,\"Doe, Jane\""))
        samples = self.new(load)
        self.assertEqual(len({one.vial_id for one in samples}), 1)
        event = samples[2].vial.event
        self.assertEqual((event.country, event.eventDate, event.recordedBy), ("Freedonia", "2017-06-14", "Doe, Jane"))
        self.assertEqual([one["with"] for one in load.report["new"]], [None, 2, 2])

    def test_two_rows_that_do_not_agree(self):
        self.assertEqual(self.wrong("7,X,1,,Freedonia,,,", "7,Y,1,,Sylvania,,,"),
                         [("Country", "Sylvania", "Row 2 says something else about the same vial: “Freedonia”.", [])])

    def test_the_same_in_other_words(self):
        self.save(self.table("7,1,USA,6/14/2017,\"Doe, Jane\",yes", "7,2,United States,14 June 2017,Jane Doe,Yes", "7,3,usa,2017-06-14,,",
                             headings="vialNumber,individualCount,country,eventDate,recordedBy,public"))

    def test_a_row_that_says_nothing_about_a_beetle(self):
        """It can be about the vial, or have only a number that nobody used."""
        load = self.save(self.table("7,,,,Freedonia,,,", f"7,{MINOR},1,,,,,", "8,,,,,,,", ",,,,,,,", "new 5,,,,,,,", "9,,,,Sylvania,,,", "9,,,,Sylvania,Mudd,,"))
        self.assertEqual([(one.vial.number, one.current and one.current.scientificName, one.vial.event.country) for one in self.new(load)],
                         [(7, MINOR, "Freedonia"), (9, None, "Sylvania")])
        self.assertEqual((load.report["samples"], load.report["no_beetle"], load.report["rows"]), (2, 4, 6))


class IntoAVialTests(AddCase):
    """A vial that is here gets another beetle. What the table says about the vial has to be the same."""

    def test_another_beetle(self):
        there = make_sample(12, species=MINOR, country="United States", locality="Old Mill", eventDate="2017-06-14", decimalLatitude=29.65, decimalLongitude=-82.3,
                            recordedBy="Doe, Jane", project="Big one")
        load = self.save(self.table(f"12,{MAJOR},2,USA,old mill,6/14/2017,29.65,-82.30,Jane Doe,big one,yes",
                                    headings="vialNumber,scientificName,individualCount,country,locality,eventDate,decimalLatitude,decimalLongitude,recordedBy,project,public"))
        [new] = self.new(load)
        self.assertEqual((new.vial_id, new.current.taxon.scientific_name), (there.vial_id, MAJOR))
        self.assertEqual([load.report[name] for name in ("samples", "vials", "into", "events", "public")], [1, 0, 1, 0, 1])
        self.assertEqual({one.table for one in load.updates.all()}, {Update.BEETLE})
        self.assertEqual(load.report["look_at"]["count"], 0)

    def test_that_says_something_else(self):
        make_sample(12, species=MINOR, country="Freedonia", public=False)
        load = self.check(self.table(f"12,{MAJOR},Sylvania,Old Mill,yes", headings="vialNumber,scientificName,country,locality,public"))
        self.assertEqual({(one["column"], one["text"], one["why"], one["now"]) for one in load.report["errors"]["first"]}, {
            ("Country", "Sylvania", adding.IS_HERE, "Freedonia"), ("Place (locality)", "Old Mill", adding.IS_HERE, ""), ("Public", "yes", adding.IS_HERE, "no")})

    def test_a_row_that_only_edits_the_vial_is_not_left_out_without_a_word(self):
        make_sample(12, species=MINOR, country="Freedonia")
        self.assertEqual(self.wrong("12,,,,Sylvania,,,"), [("Country", "Sylvania", adding.IS_HERE, [])])

    def test_an_empty_vial(self):
        """All that was in it is somewhere else now."""
        sample = make_sample(12, species=MINOR, country="Freedonia")
        editing.move(sample.pk, editing.NEXT, self.by)
        [new] = self.new(self.save(self.table(f"12,{MAJOR},,,Freedonia,,,")))
        self.assertEqual(new.vial.number, 12)

    def test_what_is_in_it_already(self):
        """People write the number of a vial into their file when it has one. Each beetle in it can only be one of the rows."""
        there = make_sample(12, species=MINOR, individualCount=3, sex="3 f")
        other = make_sample(12, species=MAJOR)
        load = self.save(self.table("12,fictus MINOR,,,,,,", f"12,{MINOR},3,3 f,,,,", f"12,{MAJOR},,,,,,", f"12,{MINOR},4,,,,,"))
        self.assertEqual(load.report["left_out"], {"count": 2, "first": [[3, there.pk], [4, other.pk]]})
        self.assertEqual([(one.current.scientificName, one.individualCount) for one in self.new(load)], [("fictus MINOR", None), (MINOR, 4)])

    def test_what_was_removed_is_not_in_it(self):
        editing.remove(make_sample(12, species=MINOR, individualCount=3).pk, "Lost", self.by)
        load = self.save(self.table(f"12,{MINOR},3,,,,,"))
        self.assertEqual((len(self.new(load)), load.report["left_out"]["count"], load.report["look_at"]["count"]), (1, 0, 0))


class TheSameFileAgainTests(AddCase):
    ROWS = (f",{ROW}", f",{ROW}", f"new 1,{MAJOR},2,,Freedonia,Old Mill,2018,", f"new 1,{MINOR},,,,,,", f"pin,{MINOR},,,,,,", f"70,{MINOR},5,,,,,")

    def test_nothing_is_added_twice(self):
        first = self.new(self.save(self.table(*self.ROWS)))
        load = self.check(self.table(*self.ROWS))
        self.assertEqual((load.state, load.report["samples"], load.report["new"]), (Load.State.CHECKED, 0, []))
        self.assertEqual(load.report["left_out"], {"count": 6, "first": [[line, one.pk] for line, one in enumerate(first, 2)]})
        self.assertEqual((load.report["look_at"]["count"], load.report["questions"]), (0, []))
        self.go_on(load)
        self.assertEqual(Sample.objects.count(), 6)

    def test_with_more_rows(self):
        self.save(self.table(*self.ROWS))
        load = self.save(self.table(*self.ROWS, f",{ROW}", f",{MAJOR},9,,,,,"))
        self.assertEqual((load.report["left_out"]["count"], load.report["samples"], load.report["questions"]), (6, 2, []))
        self.assertEqual(self.where(load, "look_at"), {"Row 2 says exactly the same.": [8], "This is still empty.": [9]})

    def test_the_same_once_more_in_a_vial(self):
        make_sample(12, species=MAJOR)
        self.save(self.table(f"12,{MINOR},3,,,,,"))
        load = self.save(self.table(f"12,{MINOR},3,,,,,", f"12,{MINOR},3,,,,,"))
        self.assertEqual((load.report["left_out"]["count"], load.report["samples"], self.where(load, "look_at")), (1, 1, {"Row 2 says exactly the same.": [3]}))

    def test_what_was_saved_in_another_vial_can_be_new_in_this_one(self):
        make_sample(12, species=MAJOR)
        [first] = self.new(self.save(self.table(f",{MINOR},3,,,,,")))
        self.assertNotEqual(first.vial.number, 12)
        load = self.save(self.table(f"12,{MINOR},3,,,,,"), new="new")
        self.assertEqual((load.report["left_out"]["count"], [one.vial.number for one in self.new(load)]), (0, [12]))

    def test_in_another_order_and_written_another_way(self):
        self.save(self.table(*self.ROWS))
        rows = [row.replace("2017-06-14", "6/14/2017").replace("Old Mill", "old  mill") for row in self.ROWS[::-1]]
        self.assertEqual(self.check(self.table(*rows)).report["samples"], 0)

    def test_with_the_numbers_that_they_got(self):
        """Also when somebody corrected a vial here in between: the file still says what it said."""
        samples = self.new(self.save(self.table(*self.ROWS)))
        editing.save_vial(samples[2].vial_id, {"country": ("Freedonia", "Sylvania")}, self.other)
        rows = [f"{sample.vial.number or 'pin'},{row.split(',', 1)[1]}" for sample, row in zip(samples, self.ROWS)]
        load = self.save(self.table(*rows, f",{ROW}", f"{samples[0].vial.number},{MAJOR},7,,,,,"))
        self.assertEqual((load.state, load.report["left_out"]["count"], load.report["samples"]), (Load.State.LOADED, 6, 2), load.report)
        self.assertEqual([one.vial.number for one in self.new(load)], [74, samples[0].vial.number])

    def test_a_beetle_more_in_a_vial_that_has_no_number_there(self):
        samples = self.new(self.save(self.table(*self.ROWS)))
        number = samples[2].vial.number
        self.assertEqual(self.wrong(*self.ROWS, f"new 1,{MINOR},9,,,,,"),
                         [("Vial number", "new", f"Other rows of this vial are saved already, as vial {number}. Write that number here.", [number])])
        load = self.save(self.table(*self.ROWS, f"{number},{MINOR},9,,,,,"))
        self.assertEqual([one.vial.number for one in self.new(load)], [number])

    def test_a_row_below_it_that_writes_it_another_way(self):
        """The first row about a vial counts, so what people add below it makes no other vial of it. 6/7/2017 can be 7 June, but 6 July too."""
        [first] = self.new(self.save(self.table(f"new 1,{MINOR},1,,,,2017-06-07,")))
        self.assertIn(("Vial number", "new", f"Other rows of this vial are saved already, as vial {first.vial.number}. Write that number here.", [first.vial.number]),
                      self.wrong(f"new 1,{MINOR},1,,,,2017-06-07,", f"new 1,{MAJOR},1,,,,6/7/2017,"))

    def test_a_beetle_more_in_a_vial_that_became_a_pin(self):
        [sample] = self.new(self.save(self.table(f"new 1,{MINOR},1,,,,,")))
        editing.move(sample.pk, None, self.by)
        self.assertEqual(self.wrong(f"new 1,{MINOR},1,,,,,", f"new 1,{MAJOR},1,,,,,"),
                         [("Vial number", "new", f"Other rows of this one are saved already, as record {sample.pk}. Open that, and use “Add a beetle”.", [])])

    def test_two_people_at_the_same_time(self):
        first, self.by = self.check(self.table(*self.ROWS)), self.other
        load = self.check(self.table(*self.ROWS))
        self.go_on(first)
        self.assertEqual(loading.say_yes(load.pk, {}, self.other), 0)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.report["samples"], Sample.objects.count()), (Load.State.CHECKED, 0, 6))   # it has to be looked at again
        self.assertEqual([one["key"] for one in load.report["questions"]], ["seen"])


class CorrectedInTheFileTests(AddCase):
    """Who corrects a mistake in the file, and uploads it again, would have the same beetle here twice."""

    def ask(self, load):
        self.assertEqual(load.state, Load.State.CHECKED, load.problem)
        return [(one["key"], one["count"], one["where"]) for one in load.report["questions"]]

    def test_some_of_the_rows(self):
        before = self.save(self.table(f",{ROW}", f",{MAJOR},2,,,,,", ",Fictus,3,,,,,"))
        load = self.check(self.table(f",{ROW}", f",{MAJOR},4,,,,,", ",Fictus,3,,,,,"), name="other.csv")
        wrong = self.new(before)[1]
        self.assertEqual(self.ask(load), [("new", 1, [["record", wrong.pk]])])
        self.assertEqual(load.report["questions"][0]["table"]["pk"], before.pk)
        self.assertEqual(loading.say_yes(load.pk, {}, self.by), 1)
        self.assertEqual(self.go_on(load, new="new").report["samples"], 1)

    def test_all_of_the_rows(self):
        """Then nothing is the same any more. But it is the same file, and a moment ago."""
        rows = [f",{MINOR},{count},,Freedonia,Old Mill,2017-06-14," for count in range(1, 7)]
        before = self.save(self.table(*rows))
        corrected = [row.replace("2017-06-14", "2018-06-14") for row in rows]
        self.assertEqual(self.ask(self.check(self.table(*corrected))), [("new", 6, [["record", one.pk] for one in self.new(before)[:5]])])
        self.assertEqual(len(self.ask(self.check(self.table(*corrected), name="other.csv"))), 1)
        for place, asked in (("New Mill,2018-06-14,", 1), ("New Mill,2018-06-14,Somebody", 0)):   # a third field is different: that is something else
            self.assertEqual(len(self.ask(self.check(self.table(*(row.replace("Old Mill,2017-06-14,", place) for row in rows))))), asked)
        self.assertEqual(self.ask(self.check(self.table(*(f",{MAJOR},{count},,X,Y,2019-06-14," for count in range(1, 7))))), [])   # other beetles
        Load.objects.filter(pk=before.pk).update(state_since=timezone.now() - timedelta(days=31))
        self.assertEqual(self.ask(self.check(self.table(*corrected))), [])

    def test_a_few_that_are_alike_are_no_correction(self):
        """The next catches from the same place can have a beetle that is like one of last time."""
        self.save(self.table(f",{MINOR},1,,Freedonia,Old Mill,2017-06-14,"))
        for rows, asked in ((1, 1), (2, 1), (3, 0)):
            self.assertEqual(len(self.ask(self.check(self.table(*(f",{MINOR},1,,Freedonia,Old Mill,2018-06-{day},Somebody" for day in range(11, 11 + rows)))))), asked)

    def test_not_when_the_first_table_is_undone(self):
        before = self.save(self.table(f",{ROW}", f",{MAJOR},2,,,,,"))
        load = self.check(self.table(f",{ROW}", f",{MAJOR},4,,,,,"))
        self.assertEqual(len(self.ask(load)), 1)
        undoing.undo(before.pk, self.by)
        self.assertEqual(loading.say_yes(load.pk, {"new": "new"}, self.by), 0)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.report["samples"], [one["key"] for one in load.report["questions"]]), (Load.State.CHECKED, 2, ["seen"]))
        self.assertEqual({one["record"] for one in load.report["new"]}, {None})   # nothing is saved
        self.assertEqual(self.go_on(load, seen="yes").report["samples"], 2)
        self.assertEqual(Sample.objects.count(), 2)

    def test_a_list_that_only_gets_longer(self):
        rows = [f",{MINOR},{count},,,,," for count in range(1, 9)]
        for end in (2, 5, 8):
            self.assertEqual(self.save(self.table(*rows[:end])).report["questions"], [])
        self.assertEqual(Sample.objects.count(), 8)


class SinceTheCheckTests(AddCase):
    def test_somebody_else_took_the_number(self):
        load = self.check(self.table(f"50,{ROW}"))
        make_sample(50, species=MAJOR)
        loading.say_yes(load.pk, {}, self.by)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual(load.state, Load.State.FAILED)   # what the row says about the vial is not what is there now
        self.assertIn(adding.IS_HERE, self.where(load, "errors"))

    def test_somebody_else_made_the_vial(self):
        load = self.check(self.table(f"50,{MINOR},1,,,,,"))
        make_sample(50, species=MAJOR)
        self.assertEqual(loading.say_yes(load.pk, {}, self.by), 0)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, [one["key"] for one in load.report["questions"]], load.report["into"]), (Load.State.CHECKED, ["seen"], 1))
        self.assertEqual(self.go_on(load, seen="yes").report["into"], 1)

    def test_the_next_free_numbers_are_those_of_the_moment(self):
        load = self.check(self.table(f",{ROW}"))
        make_sample(50)
        self.assertEqual(self.new(self.go_on(load))[0].vial.number, 51)

    def test_before_the_switch_day(self):
        load = self.check(self.table(f",{ROW}"))
        SwitchDay.objects.all().delete()
        self.assertRaisesMessage(Unusable, adding.CLOSED, adding.receive, "x.csv", b"", self.by)
        loading.say_yes(load.pk, {}, self.by)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem, Sample.objects.count()), (Load.State.FAILED, adding.CLOSED, 0))


class WhatIsWrongTests(AddCase):
    def failed(self, data, name="samples.csv"):
        load = self.check(data, name)
        self.assertEqual(load.state, Load.State.FAILED)
        return load.problem

    def test_a_file_that_is_no_table_with_new_samples(self):
        self.assertEqual(self.failed("a,b\n1,2"), adding.NO_HEADINGS)
        self.assertEqual(self.failed("Species\nFictus"), adding.NO_HEADINGS)   # one that we know can be a title
        self.assertEqual(self.failed(HEADINGS), "There are no rows under the headings.")
        self.assertEqual(self.failed("uffeID,scientificName,country,editedByUser,dateLastModified\n1,a,b,c,d"), adding.THE_LABS_OWN)
        self.assertEqual(self.failed("country,Country,sex\na,b,c"), "The columns “country” and “Country” are about the same. Keep one of them.")
        self.assertIn("in a column without a heading", self.failed("country,sex,\na,b,c"))
        self.assertIn("Row 2 has more cells than there are headings.", self.failed("country,sex\na,b,c"))

    def test_samples_that_are_here_already(self):
        """A table to edit samples with, uploaded in the wrong place: that is said once."""
        samples = [make_sample(number, species=MINOR) for number in (12, 13)]
        load = self.check(self.downloaded(), "samples.xlsx")
        self.assertEqual((load.state, load.report["errors"]["different"], load.report["errors"]["count"]), (Load.State.FAILED, 1, 2))
        self.assertEqual(self.remarks(load, "errors"), [("Record number", "", adding.WITH_A_RECORD)])
        self.assertEqual(Sample.objects.count(), len(samples))

    def test_what_the_forms_do_not_take(self):
        wrong = self.wrong(f",{MINOR},0,,,,31 Feb 2017,", f",{MINOR},some,,,,2999,", ",#N/A,1,,,,,")
        self.assertEqual({(column, text) for column, text, _, _ in wrong},
                         {("Number of beetles", "0"), ("Collected on", "31 Feb 2017"), ("Number of beetles", "some"), ("Collected on", "2999"), ("Species", "#N/A")})

    def test_nothing_is_saved_when_one_row_is_wrong(self):
        self.wrong(f",{ROW}", f",{MINOR},some,,,,,")
        self.assertEqual([table.objects.count() for table in (Sample, Vial, Event, Update, Identification, Name)], [0] * 6)

    def test_half_a_place_on_earth(self):
        self.assertEqual(self.wrong("X,29.65,", "X,,-82", headings="scientificName,decimalLatitude,decimalLongitude"),
                         [("Latitude", "29.65", "The longitude is missing. The two belong together.", []), ("Longitude", "-82", "The latitude is missing. The two belong together.", [])])

    def test_what_is_not_used_is_said(self):
        load = self.check(self.table("X,1,Fictinae,x,2020-01-01,", "Y,2,,,,", headings="scientificName,individualCount,subfamily,color,enteredOn,shape"))
        self.assertEqual((load.report["not_known"], load.report["read_only"]), (["color"], [["Subfamily", 1], ["Entered on", 1]]))


class WorthALookTests(AddCase):
    def look(self, *rows, headings=HEADINGS):
        load = self.check(self.table(*rows, headings=headings))
        self.assertEqual(load.state, Load.State.CHECKED, load.report)
        return load, self.where(load, "look_at")

    def test_what_is_still_empty(self):
        load, _ = self.look(",,,2 f,,,,", f",{MINOR},1,,Freedonia,,2017,\"Doe, Jane\"")
        said = {one["column"].split(" (")[0]: (one["where"], one["instead"]) for one in load.report["look_at"]["first"] if one["why"] == "This is still empty."}
        self.assertEqual(said, {name: ([["row", 2]], instead) for name, instead in (
            ("Country", []), ("Collected on", []), ("Collected by", []), ("Species", []), ("Number of beetles", [2]))})
        load, _ = self.look(f"{MINOR},1", headings="nameAsGiven,individualCount")
        self.assertEqual([one["column"].split(" (")[0] for one in load.report["look_at"]["first"]], ["Country", "Collected on", "Collected by"])   # the species is said

    def test_what_a_form_asks(self):
        make_sample(1, country="Norway")
        _, said = self.look(",Fictus nimor,600,,Norwya,,,")
        self.assertEqual(said["This name is not in our species list."], [2])
        self.assertEqual(said["We do not know this country."], [2])
        self.assertEqual(said["More than 500 in one vial is rare."], [2])

    def test_identified_before_it_was_collected(self):
        make_sample(12, species=MAJOR, eventDate="2018")
        _, said = self.look(f",{MINOR},2017-06-14,2016", f"12,{MINOR},,2017", f",{MINOR},2017-06-14,2017-07", f"12,{MINOR},,2018",
                            headings="vialNumber,scientificName,eventDate,dateIdentified")
        self.assertEqual({why: rows for why, rows in said.items() if "before" in why},
                         {"That is before it was collected: 14 Jun 2017.": [2], "That is before it was collected: 2018.": [3]})

    def test_a_name_that_is_not_in_our_list_is_told_once(self):
        """After that it waits for a decision (name_views.py), unless no sample has it any more."""
        why, row = "This name is not in our species list.", ",Novus ignotus,2,,,,,"
        for count, no_more in enumerate((lambda load, pk: undoing.undo(load.pk, self.by), lambda load, pk: editing.remove(pk, "Lost", self.by),
                                         lambda load, pk: editing.identify_again(pk, {"scientificName": MINOR}, self.by, name=Name(name=MINOR))), 3):
            self.assertEqual(self.look(row)[1][why], [2])
            load = self.save(self.table(f",Novus ignotus,{count},,,,,"))
            self.assertNotIn(why, self.look(row)[1])
            no_more(load, self.new(load)[0].pk)
        self.assertEqual(self.look(row)[1][why], [2])

    def test_rows_that_say_the_same(self):
        _, said = self.look(f",{ROW}", f",{MAJOR},1,,,,,", f",{ROW}", f",{ROW}")
        self.assertEqual(said["Row 2 says exactly the same."], [4, 5])

    def test_the_same_species_twice_in_a_vial(self):
        make_sample(12, species=MINOR)
        _, said = self.look(f"new 1,{MAJOR},1,,,,,", f"new 1,{MAJOR},2,,,,,", f"12,{MINOR},9,,,,,", f"new 1,{MINOR},2,,,,,")
        self.assertEqual((said["This species is in the vial twice."], said["This species is in the vial already."]), ([3], [4]))

    def test_the_same_beetle_from_the_same_event(self):
        there = make_sample(12, species=MINOR, individualCount=1, sex="1 f", country="Freedonia", locality="Old Mill", eventDate="2017-06-14", recordedBy="Doe, Jane")
        Identification.objects.update(name=Name.objects.create(name=MINOR))
        _, said = self.look(f",{ROW}", f",{ROW.replace(',1,', ',2,')}")
        self.assertEqual(said["The same is in vial 12 already."], [2])
        _, said = self.look(f",{ROW.replace(',1,', ',2,')},a", f",{ROW.replace(',1,', ',2,')},b", headings=f"{HEADINGS},occurrenceRemarks")
        self.assertEqual([why for why in said if "already" in why], [])   # two vials from one event often say the same, and these are both new
        editing.remove(there.pk, "Lost", self.by)
        self.assertNotIn("The same is in vial 12 already.", self.look(f",{ROW}")[1])

    def test_numbers(self):
        make_sample(40)
        _, said = self.look("41,1", "45,2", "145,3", "246,4", "247,5", headings="vialNumber,individualCount")
        self.assertEqual([(why, where) for why, where in said.items() if "number before" in why], [("The number before it is 145.", [5])])

    def test_a_number_that_was_on_another_vial(self):
        there = make_sample(40)
        editing.save_vial(there.vial_id, {"number": (40, None)}, self.by)
        self.assertEqual(self.look("40,1", headings="vialNumber,individualCount")[1]["Another vial had this number before."], [2])

    def test_a_number_that_is_on_images_of_something_else(self):
        from beetlesgallery.beetles_app.testing import make_beetle
        make_beetle(depicts_specimen="Vial_40", taxon=make_species(MAJOR))
        boss = get_user_model().objects.create_superuser("boss", password="pw")
        self.by = boss
        said = self.look(f"40,{MINOR},1,,,,,")[1]
        self.assertEqual(said[f"Images of a vial with this number show {MAJOR}."], [2])
        self.assertNotIn(f"Images of a vial with this number show {MAJOR}.", self.look(f"40,{MAJOR},1,,,,,")[1])

    def test_a_cell_that_somebody_dragged_down(self):
        load, said = self.look(",1,1 f,Plot 1,2017", ",1,2 f,Plot 2,2017", ",1,3 f,Plot 3,2017", ",1,1 f,Plot 3,2017", ",2,1 f,Plot 4,2017",
                               headings="vialNumber,individualCount,sex,locality,eventDate")
        dragged = {one["column"].split(" (")[0]: (one["text"], one["count"], [line for _, line in one["where"]]) for one in load.report["look_at"]["first"] if "goes up by one" in one["why"]}
        self.assertEqual(dragged, {"Sex": ("1 f … 3 f", 3, [2, 3, 4]), "Place": ("Plot 1 … Plot 3", 3, [2, 3, 4])})

    def test_what_only_looks_like_that(self):
        """People do count their catches, and the rows of a cell that is dragged down are directly under each other."""
        _, said = self.look("1,F 1,Plot 1", "1,F 2,", "1,F 3,Plot 2", "1,F 4,Plot 3", headings="individualCount,fieldNumber,locality")
        self.assertEqual([why for why in said if "goes up by one" in why], [])

    def test_a_word_that_is_written_another_way_than_in_the_other_rows(self):
        rows = [f",{count},Old Mill,Freedonia" for count in range(1, 5)]
        load, _ = self.look(*rows, ",9,Old Mil,Freedonia", headings="vialNumber,individualCount,locality,country")
        self.assertIn(("Place", "Old Mil", "Other rows say it another way."), self.remarks(load, "look_at"))
        self.assertIn(["Old Mill"], [one["instead"] for one in load.report["look_at"]["first"]])
        for number in range(3):   # when it is here already, the form asks about it
            make_sample(number + 1, country="Freedonia", locality="Old Mill")
        load, _ = self.look(*rows, ",9,Old Mil,Freedonia", headings="vialNumber,individualCount,locality,country")
        self.assertEqual([why for column, _, why in self.remarks(load, "look_at") if column == "Place"], ["Others wrote it another way."])


class UndoTests(AddCase):
    COUNTED = (Sample, Vial, Event, Identification, Project)

    def counts(self):
        """Of what is there. What was written down about the samples that are gone stays, but not under their ids (test_locked_history.py)."""
        return [*(table.objects.count() for table in self.COUNTED), Update.objects.filter(table__in=Update.HERE).count()]

    def test_all_of_it_is_gone(self):
        make_sample(40, species=MINOR, country="Freedonia", locality="Old Mill", eventDate="2017-06-14", recordedBy="Doe, Jane")
        before = self.counts()
        table = self.table(f",{ROW},Big one", f"new 1,{MAJOR},2,,,,,,", f"new 1,{MINOR},2,,,,,,", f"40,{MAJOR},1,,,,,,", f"pin,{MAJOR},1,,,,,,", headings=f"{HEADINGS},project")
        load = self.save(table)
        self.assertEqual([one.vial.number for one in self.new(load)], [41, 42, 42, 40, None])
        self.assertFalse(editing.can_go_back())
        said = undoing.undo(load.pk, self.other)
        self.assertEqual(self.counts(), before)
        self.assertEqual((said["vials"], said["beetles"], said["stays"]["samples"], said["removed"]["samples"]), (3, 5, 0, 0))
        load.refresh_from_db()
        self.assertEqual((load.state, load.report["undone"]), (Load.State.UNDONE, said))
        self.assertTrue(editing.can_go_back())
        self.assertIsNone(undoing.undo(load.pk, self.by))
        self.assertEqual([one.vial.number for one in self.new(self.save(table))], [43, 44, 44, 40, None])   # the same file makes the same again

    def test_what_somebody_has_updated_since_stays(self):
        first, second, third, pin = make_sample(40), *([None] * 3)
        load = self.save(self.table(f",{MINOR},1,,,,,", f",{MINOR},2,,,,,", f"new 1,{MINOR},3,,,,,", f"new 1,{MAJOR},3,,,,,", f",{MINOR},5,,,,,", f"40,{MINOR},6,,,,,",
                                    f"40,{MAJOR},7,,,,,", f"pin,{MINOR},8,,,,,"))
        first, second, third, fourth, fifth, sixth, seventh, pin = self.new(load)
        editing.save_vial(first.vial_id, {"country": ("", "Freedonia")}, self.other)
        editing.save_beetle(third.pk, {"sex": ("", "1 f")}, self.other)
        editing.add(editing.new_beetle(fifth.pk), {"individualCount": (None, 9)}, self.other)
        editing.save_beetle(sixth.pk, {"sex": ("", "1 f")}, self.other)
        editing.save_beetle(pin.pk, {"sex": ("", "1 f")}, self.other)
        said = undoing.undo(load.pk, self.by)
        self.assertEqual({*Sample.objects.values_list("pk", flat=True)} & {one.pk for one in (first, second, third, fourth, fifth, sixth, seventh, pin)},
                         {one.pk for one in (first, third, fourth, fifth, sixth, pin)})
        self.assertEqual((said["vials"], said["beetles"]), (1, 2))
        self.assertEqual(sorted(said["stays"]["first"], key=str), sorted([["vial", number] for number in (40, first.vial.number, third.vial.number, fifth.vial.number)]
                                                                         + [["record", pin.pk]], key=str))

    def test_an_undone_table_with_edits_does_not_count(self):
        from . import tables
        load = self.save(self.table(f",{MINOR},1,,,,,"))
        [sample] = self.new(load)
        edits = tables.receive("edits.csv", f"catalogNumber,sex\n{sample.pk},1 f".encode(), self.by)
        loading.check(edits.pk)
        loading.say_yes(edits.pk, {}, self.by)
        loading.bring_in(edits.pk)
        self.assertEqual(self.said(sample).sex, "1 f")
        undoing.undo(edits.pk, self.by)
        self.assertEqual(undoing.undo(load.pk, self.by)["beetles"], 1)
        self.assertEqual(self.counts(), [0] * 6)

    def test_moved_to_another_vial(self):
        load = self.save(self.table(f",{MINOR},1,,,,,", f",{MAJOR},1,,,,,"))
        first, second = self.new(load)
        editing.move(first.pk, second.vial.number, self.other)
        said = undoing.undo(load.pk, self.by)
        self.assertEqual((said["vials"], said["beetles"], said["stays"]["first"]), (0, 0, [["vial", second.vial.number]]))

    def test_a_beetle_in_the_vial_that_no_update_is_about(self):
        [first] = self.new(self.save(self.table(f",{MINOR},1,,,,,")))
        Sample.objects.create(vial=first.vial)
        self.assertEqual(undoing.undo(Load.objects.get().pk, self.by)["stays"]["first"], [["vial", first.vial.number]])
        self.assertEqual(Sample.objects.count(), 2)


class ManyTests(AddCase):
    def test_not_a_question_to_the_database_for_each_row(self):
        make_sample(1, species=MINOR, country="Freedonia", rightsHolder="UF")
        rows = [f"{'' if one % 3 else 5000 + one},{MINOR if one % 2 else MAJOR},{one % 7 + 1},,Freedonia,Plot {one % 40},2017-06-{one % 28 + 1:02},\"Doe, Jane\"" for one in range(600)]
        asked = []
        for some in (rows[:300], rows):
            load = self.check(self.table(*some))
            with CaptureQueriesContext(connection, ) as queries:
                self.go_on(load)
            asked.append(len(queries))
            undoing.undo(load.pk, self.by)
        self.assertLess(asked[0], 130)
        self.assertLess(asked[1] - asked[0], 25)
        self.assertEqual(Sample.objects.count(), 1)
