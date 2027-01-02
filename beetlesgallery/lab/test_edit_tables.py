"""A table with many edits (tables.py): what counts as one, what is wrong, and what is saved."""
import io
from datetime import date, timedelta

import openpyxl
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_PRIVATE

from . import loading, noticing, table, tables
from .locking import unlocked
from .models import LONG_AGO, Load, Sample, SwitchDay, Update
from .testing import make_sample, make_species, person
from .visible import read, visible_samples, with_everything

MINOR, MAJOR = "Fictus minor", "Fictus major"


class TableCase(TestCase):
    receive = staticmethod(tables.receive)

    @classmethod
    def setUpTestData(cls):
        cls.by, cls.other = (person(name, SAMPLES_BROWSE, SAMPLES_PRIVATE, SAMPLES_EDIT) for name in ("editor", "other"))
        make_species(MINOR, scientific_name_authority="Doe, 1900")
        make_species(MAJOR, scientific_name_authority="Roe, 1910")
        make_species("Fictus sp. undetermined", genus="Fictus", species="sp. undetermined")

    def check(self, data, name="samples.csv"):
        """The Load of a table, checked: a text (CSV) or the bytes of a file."""
        load = self.receive(name, data.encode() if isinstance(data, str) else data, self.by)
        loading.check(load.pk)
        load.refresh_from_db()
        return load

    def save(self, data, **answers):
        """The same, and saved."""
        load = self.check(data)
        self.assertEqual((load.state, load.problem), (Load.State.CHECKED, ""), load.report)
        return self.go_on(load, **answers)

    def go_on(self, load, **answers):
        self.assertEqual(loading.say_yes(load.pk, answers, self.by), 0, load.report)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem), (Load.State.LOADED, ""), load.report)
        return load

    def downloaded(self, change=lambda cells: None, when=None):
        """What somebody gets from “Download”, after they changed it in Excel: change({(the record, the column): its cell}). As bytes."""
        out, samples = io.BytesIO(), visible_samples(self.by).order_by("pk")
        table.write_table(out, samples, samples.count(), "https://example.org/", when or timezone.now())
        book = openpyxl.load_workbook(out)
        headings, *rows = book["Samples"].iter_rows()
        columns = [cell.value for cell in headings]
        record = columns.index("catalogNumber")
        change({(row[record].value, column): cell for row in rows for column, cell in zip(columns, row)})
        out = io.BytesIO()
        book.save(out)
        return out.getvalue()

    def said(self, sample):
        """A sample as it is now, with everything."""
        return next(read(with_everything(visible_samples(self.by, removed=True).filter(pk=sample.pk))))

    def remarks(self, load, which):
        """[(the column, the text in it, what is said about it)]"""
        return [(one["column"], one["text"], one["why"]) for one in load.report[which]["first"]]

    def changes(self, load):
        return [(one["field"], one["was"], one["became"], one["count"]) for one in load.report["changes"]["first"]]


class WhatIsAnEditTests(TableCase):
    def test_a_table_as_it_was_downloaded_changes_nothing(self):
        """With something in every field, also what Excel or a program could turn round."""
        full = {"country": "Freedonia", "stateProvince": "North", "county": "Mudd", "locality": "Old Mill", "decimalLatitude": 29.65161234567,
                "decimalLongitude": -82.3, "geodeticDatum": "WGS84", "coordinateUncertaintyInMeters": 30, "minimumElevationInMeters": -3,
                "maximumElevationInMeters": 12, "eventDate": "2017-06-14/2017-06-28", "recordedBy": "Doe, Jane", "fieldNotes": "Two\nlines <r>",
                "fieldNumber": "007", "associatedTaxa": "Pinus", "preparations": "ethanol", "labNotes": "=1+1", "public_from": date(2999, 1, 2),
                "individualCount": 3, "sex": "1 f, 2 m", "occurrenceRemarks": " x ", "identifiedBy": "Roe, Rick", "dateIdentified": "2018-07",
                "scientificName": "F. minor", "entered_by": "Doe, Jane", "entered_on": date(2020, 2, 3), "project": "Big one"}
        make_sample(12, species=MINOR, **full)
        make_sample(None, species="Fictus sp. undetermined", public=False)
        make_sample(13, locality="Old\u00ad Mill", labNotes="\ufeffa\u200bb")   # letters that nobody sees: they do not come back
        load = self.check(self.downloaded())
        self.assertEqual((load.state, load.problem), (Load.State.CHECKED, ""))
        report = load.report
        self.assertEqual((report["rows"], report["empty"], report["not_known"], report["read_only"], report["fields"]), (3, 0, [], [], []))
        for which in ("errors", "stays", "older", "look_at"):
            self.assertEqual(report[which]["count"], 0, report[which])
        self.assertEqual(tables.json.loads(tables.gzip.decompress(load.content)), [])

    def test_one_cell(self):
        sample = make_sample(12, species=MINOR, country="Norwya", locality="Old Mill", sex="f")
        make_sample(13, species=MINOR, country="Norwya")

        def change(cells):
            cells[sample.pk, "country"].value = "Norway"
        load = self.save(self.downloaded(change))
        now = self.said(sample)
        self.assertEqual((now.vial.event.country, now.vial.event.locality, now.sex), ("Norway", "Old Mill", "f"))
        self.assertEqual(self.changes(load), [("Country", "Norwya", "Norway", 1)])
        self.assertEqual(load.report["changes"]["first"][0]["where"], [["vial", 12]])
        self.assertEqual([load.report[name] for name in ("vials", "beetles", "samples", "again", "corrected", "public")], [1, 0, 1, 0, 0, 0])
        update = Update.objects.get()
        self.assertEqual((update.table, update.number, update.values, update.by, update.load, update.why),
                         (Update.VIAL, sample.vial_id, {"country": ["Norwya", "Norway"]}, self.by, load, "Table: samples.csv"))
        self.assertEqual(bytes(load.content), b"")

    def test_the_check_saves_nothing(self):
        sample = make_sample(12, country="Norwya")
        load = self.check(f"catalogNumber,country\n{sample.pk},Norway")
        self.assertEqual(load.state, Load.State.CHECKED)
        self.assertEqual(self.changes(load), [("Country", "Norwya", "Norway", 1)])
        self.assertEqual(self.said(sample).vial.event.country, "Norwya")
        self.assertFalse(Update.objects.exists())

    def test_an_empty_cell_changes_nothing_and_clear_empties_it(self):
        first, second = make_sample(12, country="Norway", sex="f", labNotes="x"), make_sample(13, country="Norway", sex="f")
        load = self.save(f"catalogNumber,country,sex,labNotes\n{first.pk},,CLEAR,CLEAR\n{second.pk},CLEAR,,CLEAR")
        self.assertEqual([(one.vial.event.country, one.sex, one.vial.labNotes) for one in map(self.said, (first, second))], [("Norway", "", ""), ("", "f", "")])
        self.assertEqual(load.report["empty"], 2)

    def test_every_field_can_be_edited(self):
        sample = make_sample(12, species=MINOR, public=False)
        wanted = {"country": "Freedonia", "stateProvince": "North", "county": "Mudd", "locality": "Old Mill", "decimalLatitude": "29.65",
                  "decimalLongitude": "-82,3", "geodeticDatum": "WGS84", "coordinateUncertaintyInMeters": "30", "verbatimCoordinates": "a", "verbatimCoordinateSystem": "b",
                  "georeferenceProtocol": "c", "georeferenceSources": "d", "georeferenceRemarks": "e", "minimumElevationInMeters": "3", "maximumElevationInMeters": "12",
                  "verbatimElevation": "f", "eventDate": "14 Jun 2017", "verbatimEventDate": "g", "recordedBy": "Doe, Jane", "associatedCollectors": "Roe, Rick",
                  "samplingProtocol": "h", "samplingEffort": "i", "trapType": "j", "trapLure": "k", "trapSubstrate": "l", "fieldNotes": "m", "fieldNumber": "007",
                  "associatedTaxa": "Pinus", "preparations": "ethanol", "storageLocation": "n", "rightsHolder": "o", "ownerInstitutionCode": "p",
                  "institutionCode": "q", "collectionCode": "r", "labNotes": "s", "project": "Big one", "public": "yes", "individualCount": "3", "sex": "1 f, 2 m",
                  "lifeStage": "adult", "occurrenceRemarks": "t", "associatedOccurrences": "u", "nameAsGiven": MAJOR, "verbatimIdentification": "v",
                  "typeStatus": "w", "identifiedBy": "Poe, Pat", "dateIdentified": "Jul 2018", "identificationReferences": "x", "identificationRemarks": "y"}
        left = table.COLUMNS.keys() - wanted.keys() - tables.ONLY_TO_READ - tables.NO_EDIT
        self.assertEqual(left, {"vialNumber", "scientificName"})   # nothing else is forgotten
        headings, cells = ",".join(wanted), ",".join(f'"{value}"' for value in wanted.values())
        load = self.save(f"catalogNumber,{headings}\n{sample.pk},{cells}")
        now = table.row_of(self.said(sample))
        as_it_is = {"decimalLatitude": 29.65, "decimalLongitude": -82.3, "coordinateUncertaintyInMeters": 30, "minimumElevationInMeters": 3,
                    "maximumElevationInMeters": 12, "individualCount": 3, "eventDate": "2017-06-14", "dateIdentified": "2018-07"}
        self.assertEqual({name: now[name] for name in wanted}, wanted | as_it_is)
        self.assertEqual(now["scientificName"], f"{MAJOR} Roe, 1910")
        self.assertEqual((load.report["vials"], load.report["beetles"], load.report["again"], load.report["public"]), (1, 1, 1, 1))

    def test_a_cell_that_says_the_same_another_way(self):
        sample = make_sample(12, species=MINOR, eventDate="2017-06-14", fieldNumber="007", decimalLatitude=29.65, decimalLongitude=-82.32,
                             labNotes="123456789012", occurrenceRemarks="a\nb", associatedTaxa="Pinus", public_from=LONG_AGO)
        for column, texts in {"eventDate": ("6/14/2017", "14 Jun 2017", "2017-06-14 00:00:00"), "fieldNumber": ("7", "007"), "decimalLatitude": ("29,65", "29.650"),
                              "labNotes": ("1.23457E+11",), "occurrenceRemarks": ("a\r\nb",), "public": ("yes", "Yes", "TRUE"),
                              "scientificName": (MINOR, f"{MINOR} Doe, 1900", "FICTUS MINOR"), "vialNumber": ("12", "Vial 12", "012", "12.0"), "removedOn": ("CLEAR",)}.items():
            for text in texts:
                with self.subTest(column, text=text):
                    load = self.check(f'catalogNumber,{column}\n{sample.pk},"{text}"')
                    self.assertEqual((load.state, load.report["fields"], load.report["read_only"]), (Load.State.CHECKED, [], []), load.report)

    def test_the_first_letters_of_a_very_long_text(self):
        """Excel has no room for more of them."""
        sample = make_sample(12, fieldNotes="long " * 9_000)
        load = self.check(self.downloaded())
        self.assertEqual((load.state, load.report["fields"]), (Load.State.CHECKED, []))
        self.assertEqual(len(self.said(sample).vial.event.fieldNotes), 45_000)

    def test_by_the_number_of_the_vial(self):
        first, second = make_sample(12, sex="f"), make_sample(12, sex="f")
        load = self.save("vialNumber,country,sex\n12,Norway,f")
        self.assertEqual((self.said(first).vial.event.country, load.report["samples"]), ("Norway", 2))
        load = self.check("vialNumber,sex\n12,m")
        self.assertEqual(load.state, Load.State.FAILED)
        self.assertEqual(self.remarks(load, "errors"), [
            ("Sex", "m", "There are 2 kinds of beetle in vial 12. A column “catalogNumber” says which one is meant.")])
        make_sample(13, sex="f")
        self.save("Vial number,Sex\nVial 13,m")
        self.assertEqual([*Sample.objects.order_by("pk").values_list("sex", flat=True)], ["f", "f", "m"])
        self.assertEqual(second.vial.number, 12)
        self.save(f"catalogNumber,sex\n{second.pk}.0,m\n{first.pk}.0,")   # pandas and others write numbers like this in a column with empty cells
        self.save("vialNumber,sex\n13.0,f")
        self.assertEqual([*Sample.objects.order_by("pk").values_list("sex", flat=True)], ["f", "m", "f"])


class WhatIsWrongTests(TableCase):
    def wrong(self, data):
        """What stops this table: the problem, or else what is said about its cells. Nothing is saved."""
        load = self.check(data)
        self.assertEqual((load.state, bytes(load.content)), (Load.State.FAILED, b""))
        self.assertFalse(Update.objects.exists())
        return self.remarks(load, "errors") if "errors" in load.report else load.problem

    def test_a_file_that_is_no_table_of_samples(self):
        number = make_sample(12).pk
        for data, problem in (
                ("country,sex\nNorway,f", "There is no column with record numbers."), ("", "The file is empty."), ("\0\1\2", "This kind of file cannot be read here."),
                ("uffeID,country,editedByUser,dateLastModified\n1,Norway,x,2020-01-01", "This is a table of the lab's own site."),
                (f"catalogNumber,Country,country\n{number},a,b", "The columns “Country” and “country” are about the same."),
                (f"catalogNumber,Coordinates,Latitude\n{number},a,b", "The columns “Coordinates” and “Latitude” are about the same."),
                (f"catalogNumber,decimalLongitude,Coordinates\n{number},a,b", "The columns “decimalLongitude” and “Coordinates” are about the same."),
                (f"catalogNumber,country,\n{number},Old Mill, Norway", "Row 2: “Norway” is in a column without a heading."),
                (f"catalogNumber,country\n{number},Old Mill, Norway", "Row 2 has more cells than there are headings.")):
            with self.subTest(data):
                self.assertIn(problem, self.wrong(data))

    def test_after_the_switch_day(self):
        """Then there is a table for new samples too, and nobody needs what the lab's own site has."""
        SwitchDay.objects.create()
        self.assertEqual(self.wrong("place,date\nOld Mill,2017"), tables.NO_NUMBERS + " For new samples there is “Add many samples”.")
        self.assertEqual(self.wrong("uffeID,editedByUser,dateLastModified\n1,x,y"), tables.OVER)
        load = self.check("catalogNumber,country\n,Norway")
        self.assertEqual(self.remarks(load, "errors"), [
            ("Record number (catalogNumber)", "", "This row has no record number. For new samples there is “Add many samples”.")])

    def test_a_row_about_nothing(self):
        make_sample(12)
        self.assertEqual(self.wrong("catalogNumber,vialNumber,country\n999999,12,Norway\nabc,12,Norway\n,12,Norway\nVial 12,,Norway"), [
            ("Record number (catalogNumber)", "999999", "There is no record with this number."), ("Record number (catalogNumber)", "abc", "This is not the number of a record."),
            ("Record number (catalogNumber)", "", "This row has no record number."), ("Record number (catalogNumber)", "Vial 12", "This is not the number of a record.")])
        self.assertEqual(self.wrong("vialNumber,country\n13,Norway"), [("Vial number", "13", "There is no vial with this number.")])

    def test_what_a_form_would_not_take(self):
        """With what it could be, and the rows: the same is said once."""
        first, second = make_sample(12, individualCount=3), make_sample(13, individualCount=3)
        load = self.check("catalogNumber,Number of beetles,eventDate\n" + "".join(f"{one.pk},about 5,6/7/2017\n" for one in (first, second)))
        self.assertEqual(load.state, Load.State.FAILED)
        self.assertEqual(load.problem, "Please correct the table, and upload it again.")
        count, day = sorted(load.report["errors"]["first"], key=lambda one: one["column"], reverse=True)
        self.assertEqual((load.report["errors"]["count"], load.report["errors"]["different"]), (4, 2))
        self.assertEqual((count["column"], count["text"], count["instead"], count["count"], count["where"]), ("Number of beetles", "about 5", ["5"], 2, [["row", 2], ["row", 3]]))
        self.assertEqual((day["column"], day["why"], day["instead"]), ("Collected on (eventDate)", "This can be more than one day.", ["7 Jun 2017", "6 Jul 2017"]))

    def test_an_error_of_excel(self):
        sample = make_sample(12)
        for text in ("#REF!", "#N/A", "#NAME?"):
            [(_, _, why)] = self.wrong(f"catalogNumber,country\n{sample.pk},{text}")
            self.assertEqual(why, "This is an error of Excel. Write the value, or leave the cell empty.")

    def test_another_vial(self):
        sample = make_sample(12)
        make_sample(13)
        self.assertEqual(self.wrong(f"catalogNumber,vialNumber\n{sample.pk},13"), [
            ("Vial number", "13", "This record is in vial 12. To move it, open it and use “Move”.")])

    def test_two_rows_that_say_something_else_about_one_vial(self):
        first, second, third = make_sample(12, country="Norwya"), make_sample(12), make_sample(12)
        self.assertEqual(self.wrong(f"catalogNumber,country\n{first.pk},Norway\n{second.pk},Norwya\n{third.pk},Sweden"), [
            ("Country", "Sweden", "Row 2 says something else about the same vial: “Norway”.")])
        self.assertEqual(self.wrong(f"catalogNumber,sex\n{first.pk},f\n{first.pk},m"), [("Sex", "m", "Row 2 says something else about the same record: “f”.")])

    def test_two_rows_that_say_the_same_in_another_way(self):
        first, second = make_sample(12, eventDate="2016"), make_sample(12)
        for column, one, other in (("eventDate", "14 Jun 2017", "2017-06-14"), ("eventDate", "2017-06-14", "6/14/2017"), ("public", "no", "FALSE"),
                                   ("public", "from 14 Jun 2999", "2999-06-14"), ("fieldNumber", "7", "7.0"), ("country", "Norway", " Norway ")):
            with self.subTest(column, one=one, other=other):
                load = self.check(f"catalogNumber,{column}\n{first.pk},{one}\n{second.pk},{other}")
                self.assertEqual((load.state, len(self.changes(load))), (Load.State.CHECKED, 1), load.report)

    def test_half_a_place(self):
        with_place, without = make_sample(12, decimalLatitude=1.5, decimalLongitude=2.5), make_sample(13)
        self.assertEqual(self.wrong(f"catalogNumber,decimalLatitude,decimalLongitude\n{without.pk},1.5,"), [
            ("Latitude (decimalLatitude)", "1.5", "The longitude is missing. The two belong together.")])
        self.assertEqual(self.wrong(f"catalogNumber,decimalLatitude,decimalLongitude\n{with_place.pk},CLEAR,2.5"), [
            ("Latitude (decimalLatitude)", "CLEAR", "The latitude is missing. The two belong together.")])
        self.assertEqual(self.wrong(f"catalogNumber,decimalLatitude\n{with_place.pk},129"), [("Latitude (decimalLatitude)", "129", "The latitude comes first.")])
        self.save(f"catalogNumber,decimalLatitude\n{with_place.pk},1.25")   # half of it can be wrong
        self.assertEqual(self.said(with_place).vial.event.coordinates, (1.25, 2.5))
        self.save(f"catalogNumber,decimalLatitude,decimalLongitude\n{with_place.pk},CLEAR,CLEAR")
        self.assertIsNone(self.said(with_place).vial.event.coordinates)
        self.save(f"catalogNumber,coordinates\n{with_place.pk},\"29°39'06\"\"N 82°19'29\"\"W\"")
        self.assertEqual(self.said(with_place).vial.event.coordinates, (29.651667, -82.324722))

    def test_when_it_is_public(self):
        sample = make_sample(12, public=False)
        for text in ("maybe", "from 2017", "from some day", "later"):
            self.assertEqual(self.wrong(f"catalogNumber,public\n{sample.pk},{text}")[0][0], "Public", text)
        later = timezone.localdate() + timedelta(days=9)
        for text, since in ((f"from {later}", later), (str(later), later), ("yes", timezone.now().date()), ("no", None), ("1", timezone.now().date()), ("CLEAR", None)):
            self.save(f"catalogNumber,public\n{sample.pk},{text}")
            self.assertEqual(self.said(sample).vial.public_from, since, text)
            with unlocked():
                Update.objects.all().delete()
            self.assertEqual(self.changes(self.check(f"catalogNumber,public\n{sample.pk},{text}")), [], text)   # it says so already


class WhatElseItSaysTests(TableCase):
    def test_what_cannot_be_edited(self):
        sample = make_sample(12, species=MINOR, entered_by="Doe, Jane")
        load = self.check(f"catalogNumber,genus,enteredBy,Shelf,Colour,sex\n{sample.pk},Novus,Roe,3,,f")
        self.assertEqual((load.state, load.report["read_only"], load.report["not_known"]), (Load.State.CHECKED, [["Genus", 1], ["Entered by", 1]], ["Shelf"]))
        self.assertEqual(self.changes(load), [("Sex", "", "f", 1)])

    def test_what_looks_like_a_mistake(self):
        """It is told, and who saves it all the same has answered it."""
        for number in range(20, 24):
            make_sample(number, country="Norway")
        sample = make_sample(12)
        load = self.check(f"catalogNumber,country,sex\n{sample.pk},Norwya,both")
        self.assertEqual(self.remarks(load, "look_at"), [("Country", "Norwya", "We do not know this country."), ("Sex", "both", "Write it like 1 f, 2 m.")])
        self.assertEqual(load.report["look_at"]["first"][0]["instead"], ["Norway"])
        self.go_on(load)
        self.assertEqual(self.said(sample).vial.event.country, "Norwya")

    def test_a_country_written_wrong_is_told_once(self):
        """And not also at the place and the state, that were always in the right one."""
        samples = [make_sample(number, country="Norway", stateProvince="Oslo", locality="Old Mill") for number in range(20, 24)]
        load = self.check(f"catalogNumber,country\n{samples[0].pk},Norwya")
        self.assertEqual(self.remarks(load, "look_at"), [("Country", "Norwya", "We do not know this country.")])
        load = self.check(f"catalogNumber,country\n{samples[0].pk},Sweden")
        self.assertEqual([(field, why) for field, _, why in self.remarks(load, "look_at")],
                         [("Place", "So far Old Mill was always in Norway."), ("State or province", "So far Oslo was always in Norway.")])

    def test_who_corrects_all_of_them_is_not_asked(self):
        """That others wrote it as it is now is why they correct it. But one of many can be a typing mistake."""
        samples = [make_sample(number, locality="Old Mil") for number in range(10, 16)]
        load = self.check("catalogNumber,locality\n" + "".join(f"{one.pk},Old Mill\n" for one in samples))
        self.assertEqual((self.remarks(load, "look_at"), self.changes(load)), ([], [("Place", "Old Mil", "Old Mill", 6)]))
        load = self.check(f"catalogNumber,locality\n{samples[0].pk},Old Mill\n")
        self.assertEqual(self.remarks(load, "look_at"), [("Place (locality)", "Old Mill", "Others wrote it another way.")])
        self.assertEqual(load.report["look_at"]["first"][0]["instead"], ["Old Mil"])

    def test_what_was_there_before_can_be_odd_then(self):
        """A question about a field that the table does not change. Not when most of what is from there changes."""
        samples = [make_sample(number, country="Norwya", locality="Old Mill", minimumElevationInMeters=5, maximumElevationInMeters=9) for number in range(10, 16)]
        load = self.check(f"catalogNumber,country\n{samples[0].pk},Norway")
        self.assertEqual(self.remarks(load, "look_at"), [
            ("Country", "Norway", "We do not know this country."), ("Place", "Old Mill", "So far Old Mill was always in Norwya.")][1:])
        load = self.check("catalogNumber,country\n" + "".join(f"{one.pk},Norway\n" for one in samples[:4]))
        self.assertEqual(self.remarks(load, "look_at"), [])
        load = self.check(f"catalogNumber,minimumElevationInMeters\n{samples[0].pk},12")
        self.assertEqual(self.remarks(load, "errors"), [("Highest elevation (m)", "9", "This is lower than the elevation.")])

    def test_who_writes_a_species_wrong_for_all_is_told(self):
        samples = [make_sample(number, species=MINOR, scientificName=f"{MINOR} Doe, 1900") for number in range(10, 16)]
        load = self.check("catalogNumber,nameAsGiven\n" + "".join(f"{one.pk},Fictus minr\n" for one in samples))
        self.assertEqual(self.remarks(load, "look_at"), [("Name as given", "Fictus minr", "This name is not in our species list.")])
        self.assertEqual(load.report["look_at"]["first"][0]["instead"], [f"{MINOR} Doe, 1900"])

    def test_a_number_that_does_not_fit_any_more(self):
        """Also when the table has no column for it."""
        sample = make_sample(12, individualCount=3)
        load = self.check(f"catalogNumber,sex\n{sample.pk},\"2 f, 9 m\"")
        self.assertEqual((load.state, self.remarks(load, "look_at")), (Load.State.CHECKED, [("Number of beetles", "3", "“2 f, 9 m” makes 11.")]))

    def test_only_some_rows_of_a_vial(self):
        """One is enough."""
        samples = [make_sample(12, country="Norwya"), make_sample(12), make_sample(12)]
        load = self.save(f"catalogNumber,country\n{samples[0].pk},Norway\n{samples[1].pk},Norwya\n{samples[2].pk},")
        self.assertEqual(self.said(samples[1]).vial.event.country, "Norway")
        self.assertEqual((load.report["vials"], load.report["samples"]), (1, 3))

    def test_a_cell_that_somebody_dragged_down(self):
        """Excel copies it then, but counts with a number that is in it."""
        samples = [make_sample(number, country="Norway") for number in (12, 13, 14, 15)]
        load = self.check("catalogNumber,locality,eventDate,decimalLatitude,decimalLongitude\n" + "\n".join(
            f"{sample.pk},Plot {n},6/{28 + n}/2017,29.{n},{n - 83}.5" if n < 3 else f"{sample.pk},Plot {n},7/{n - 2}/2017,29.{n},{n - 83}.5"
            for n, sample in enumerate(samples, 1)))
        self.assertEqual([(column, text) for column, text, why in self.remarks(load, "look_at") if why == noticing.GOES_UP], [
            ("Place (locality)", "Plot 1 … Plot 4"), ("Collected on (eventDate)", "6/29/2017 … 7/2/2017"),
            ("Longitude (decimalLongitude)", "-82.5 … -79.5")])

    def test_a_word_that_is_written_another_way_than_in_the_other_rows(self):
        samples = [make_sample(number, country="Norway", locality="Hill") for number in range(12, 18)]
        load = self.check("catalogNumber,locality\n" + "\n".join(f"{sample.pk},Old Mil{'l' if n else ''}" for n, sample in enumerate(samples)))
        self.assertEqual([(one["text"], one["why"], one["instead"]) for one in load.report["look_at"]["first"]], [("Old Mil", noticing.ANOTHER_WAY, ["Old Mill"])])

    def test_the_same_for_many_is_said_once(self):
        samples = [make_sample(number, country="Norwya", public=False) for number in range(10, 30)]
        load = self.save("catalogNumber,country,public\n" + "".join(f"{one.pk},Norway,yes\n" for one in samples))
        self.assertEqual(self.changes(load), [("Country", "Norwya", "Norway", 20), ("Public", "no", f"from {names_of(timezone.now().date())}", 20)])
        self.assertEqual(load.report["changes"]["first"][0]["where"], [["vial", number] for number in range(10, 15)])
        self.assertEqual((load.report["public"], load.report["fields"]), (20, [["Country", 20], ["Public", 20]]))

    def test_the_time_that_it_takes(self):
        """As many questions to the database for many rows as for a few."""
        counts = []
        for start, count in ((100, 5), (200, 60)):
            samples = [make_sample(number, country="Norwya", locality="Old Mill") for number in range(start, start + count)]
            text = "catalogNumber,country,sex\n" + "".join(f"{one.pk},Norway,f\n" for one in samples)
            load = tables.receive("a.csv", text.encode(), self.by)
            with CaptureQueriesContext(connection) as asked:
                loading.check(load.pk)
            load.refresh_from_db()
            self.assertEqual((load.state, self.changes(load)[0][3]), (Load.State.CHECKED, count))
            counts.append(len(asked))
        self.assertEqual(counts[0], counts[1])

    def test_one_value_for_all_that_a_search_finds(self):
        """With nothing to upload (for_all)."""
        samples = [make_sample(number, country="Norwya") for number in range(10, 13)]
        load = tables.for_all(Sample.objects.exclude(pk=samples[0].pk), "country", "Norway", self.by)
        loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.file_name, load.report["rows"], self.changes(load)), ("Country: Norway", 2, [("Country", "Norwya", "Norway", 2)]))
        self.go_on(load)
        self.assertEqual([self.said(one).vial.event.country for one in samples], ["Norwya", "Norway", "Norway"])
        load = tables.for_all(Sample.objects.all(), "eventDate", "6/7/2017", self.by)
        loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.report["errors"]["first"][0]["where"]), (Load.State.FAILED, [["record", one.pk] for one in samples]))


def names_of(day):
    return f"{day.day} {day:%b %Y}"
