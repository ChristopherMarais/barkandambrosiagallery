"""Edits by table: what somebody else did in the meantime, other vials of the same event, who identified a beetle, and undoing it all."""
from datetime import UTC, date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.utils import timezone

from . import editing, loading, locking, names, tables, undoing
from .at_the_lab import RECORDS
from .models import LONG_AGO, Event, Identification, Load, Name, Sample, Update, Vial
from .test_edit_tables import MAJOR, MINOR, TableCase
from .testing import make_sample, make_species

FLORIDA = ZoneInfo("America/New_York")


class InTheMeantimeTests(TableCase):
    """A table that was downloaded ten minutes ago."""

    def setUp(self):
        self.when = timezone.now() - timedelta(minutes=10)

    def test_what_nobody_has_edited_in_the_table_is_older(self):
        """Then it still says what was here before, and that does not come back. Whoever updated it."""
        first, second = (make_sample(number, country="Norwya", sex="f") for number in (12, 13))
        data = self.downloaded(when=self.when)
        editing.save_vial(first.vial_id, {"country": ("Norwya", "Norway")}, self.other)
        editing.save_beetle(second.pk, {"sex": ("f", "m")}, self.by)
        load = self.check(data)
        self.assertEqual((load.state, load.report["fields"], load.report["stays"]["count"]), (Load.State.CHECKED, [], 0))
        today = f"{timezone.localdate().day} {timezone.localdate():%b %Y}"
        self.assertEqual(self.remarks(load, "older"), [("Country", "", f"other, {today}"), ("Sex", "", f"editor, {today}")])

    def test_what_both_have_edited_stays_as_it_is(self):
        first, second = (make_sample(number, country="Norwya") for number in (12, 13))

        def change(cells):
            cells[first.pk, "country"].value = cells[second.pk, "country"].value = "Sweden"
            cells[first.pk, "county"].value = "Mudd"
        data = self.downloaded(change, when=self.when)
        editing.save_vial(first.vial_id, {"country": ("Norwya", "Norway")}, self.other)
        load = self.save(data)
        self.assertEqual([(self.said(one).vial.event.country, self.said(one).vial.event.county) for one in (first, second)], [("Norway", "Mudd"), ("Sweden", "")])
        stays = load.report["stays"]["first"][0]
        self.assertEqual((stays["column"], stays["text"], stays["now"], stays["why"].split(",")[0], stays["count"]), ("Country", "Sweden", "Norway", "updated by other", 1))

    def test_who_edits_the_same_table_again(self):
        """The same person has the same file open for days, and uploads it now and then. What they did themselves is not in their way."""
        sample = make_sample(12, country="Norwya", sex="f")
        self.save(self.downloaded(lambda cells: cells[sample.pk, "country"].__setattr__("value", "Norway"), when=self.when))
        make_sample(12)   # so that the file is read for another number of rows
        data = f"catalogNumber,country,sex,downloadedOn\n{sample.pk},Sweden,f,{self.when:%Y-%m-%d %H:%M:%S}"
        self.assertEqual(self.changes(self.save(data)), [("Country", "Norway", "Sweden", 1)])

    def test_the_same_file_again_with_only_one_row_of_a_vial_edited(self):
        """The other row still says what was there when the table was downloaded. That does not turn it back."""
        first, second = make_sample(12, country="Norwya"), make_sample(12)
        data = self.downloaded(lambda cells: cells[second.pk, "country"].__setattr__("value", "Norway"), when=self.when)
        for different in (1, 0):
            self.assertEqual(self.save(data).report["changes"]["different"], different)
            self.assertEqual(self.said(first).vial.event.country, "Norway")

    def test_somebody_else_saves_it(self):
        """It does what the page said to who uploaded it: their own updates are not in the way, and those of the other one are."""
        first, second = make_sample(12, country="Norwya", sex="f"), make_sample(13, country="Norwya", sex="f")
        table = self.downloaded(lambda cells: [setattr(cells[one.pk, "country"], "value", "Norway") for one in (first, second)])
        for sample, by in ((first, self.by), (second, self.other)):
            editing.save_vial(sample.vial_id, {"country": ("Norwya", "Sweden")}, by)
        load = self.check(table)
        shown = self.changes(load), load.report["stays"]["count"]
        loading.say_yes(load.pk, {}, self.other)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.by, (self.changes(load), load.report["stays"]["count"])), (Load.State.LOADED, self.other, shown))
        self.assertEqual([self.said(one).vial.event.country for one in (first, second)], ["Norway", "Sweden"])

    def test_a_table_that_does_not_say_when(self):
        """The moment of the check counts: what somebody updates between that and saving it."""
        sample = make_sample(12, country="Norwya", sex="f")
        load = self.check(f"catalogNumber,country,sex\n{sample.pk},Sweden,m")
        self.assertIsNone(load.report["as_of"])
        editing.save_vial(sample.vial_id, {"country": ("Norwya", "Norway")}, self.other)
        load = self.go_on(load)
        now = self.said(sample)
        self.assertEqual((now.vial.event.country, now.sex, load.report["stays"]["count"]), ("Norway", "m", 1))

    def test_when_it_was_downloaded(self):
        """Also after Excel has turned that round. When it can be two days, the first one."""
        for text, said in (("2026-12-28 14:03:12", "2026-12-28T14:03:12"), ("12/28/2026 2:03 PM", "2026-12-28T14:03:00"), ("28.12.2026 14:03", "2026-12-28T14:03:00"),
                           ("12/28/2026 12:03 AM", "2026-12-28T00:03:00"), ("6/7/2026 14:03", "2026-06-07T14:03:00"), ("28.12.2026 14.03", "2026-12-28T14:03:00"),
                           ("2026-12-28T14:03:12", "2026-12-28T14:03:12")):
            self.assertEqual(tables._moment(text, FLORIDA), datetime.fromisoformat(said).replace(tzinfo=FLORIDA), text)
        for text in ("2026-12-28 14:03:12 UTC", "2026-12-28T14:03:12Z", "2026-12-28 2:03:12 pm UTC"):   # this is what is in a download
            self.assertEqual(tables._moment(text, FLORIDA), datetime(2026, 12, 28, 14, 3, 12, tzinfo=UTC), text)
        number = make_sample(12, country="Norwya").pk
        for text in ("2026-12-28", "yesterday 14:03", "2026-12-28 25:03", "x" * 1000):
            self.assertIsNone(tables._moment(text, FLORIDA), text)
            load = self.check(f"catalogNumber,country,downloadedOn\n{number},Norway,{text}")   # else what others did since would be gone without a word
            self.assertEqual((load.state, load.problem), (Load.State.FAILED, f"Row 2: “{text[:50]}” in the column “downloadedOn” is not a day with a time. "
                                                                             "Write it like 2026-12-28 14:05."))
        load = self.check(f"catalogNumber,country,downloadedOn\n{number},Norway,")
        self.assertEqual((load.state, load.report["as_of"]), (Load.State.CHECKED, None))

    def test_people_in_two_time_zones(self):
        """The pages know the time zone of who looks at them, and the background job does not."""
        sample = make_sample(12, country="Norwya", sex="f")
        with timezone.override("Asia/Bangkok"):   # it is seven hours later there than in UTC
            data = self.downloaded(lambda cells: cells[sample.pk, "sex"].__setattr__("value", "m"), when=self.when)
        editing.save_vial(sample.vial_id, {"country": ("Norwya", "Norway")}, self.other)
        with timezone.override(FLORIDA):   # and five hours earlier here
            load = tables.receive("samples.xlsx", data, self.by)
            typed = f"{timezone.localtime(self.when):%m/%d/%Y %H:%M}"
        loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, self.changes(load), load.report["older"]["count"]), (Load.State.CHECKED, [("Sex", "f", "m", 1)], 1))
        with timezone.override(FLORIDA):
            load = tables.receive("own.csv", f"catalogNumber,country,sex,downloadedOn\n{sample.pk},Norwya,m,{typed}".encode(), self.by)
        loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, self.changes(load), load.report["older"]["count"]), (Load.State.CHECKED, [("Sex", "f", "m", 1)], 1))

    def test_what_was_undone_does_not_count(self):
        """People undo a table, correct the file and upload it again. And nobody else has to know that it was there."""
        sample = make_sample(12, species=MINOR, country="Norwya", sex="f")

        def change(cells):
            for column, value in {"country": "Norway", "sex": "m", "nameAsGiven": MAJOR}.items():
                cells[sample.pk, column].value = value
        data = self.downloaded(change, when=self.when)
        load = self.save(data)
        before = self.changes(load)
        self.assertEqual([field for field, *_ in before], ["Country", "Sex", "Species"])   # the name as given is the same name
        undoing.undo(load.pk, self.other)
        again = self.save(data)
        self.assertEqual((self.changes(again), again.report["older"]["count"], again.report["stays"]["count"]), (before, 0, 0))
        undoing.undo(again.pk, self.by)
        self.by = self.other   # who has the same file
        load = self.save(data)
        self.assertEqual((self.changes(load), load.report["older"]["count"], load.report["stays"]["count"]), (before, 0, 0))

    def test_a_beetle_that_was_moved(self):
        """What its row says about the vial is about the one that it was in."""
        editing.start(self.by)
        sample = make_sample(12, country="Norway", locality="Old Mill")
        make_sample(12)
        there = make_sample(13, country="Freedonia", locality="Pond")

        def change(cells):
            cells[sample.pk, "locality"].value = "Mill"
            cells[sample.pk, "sex"].value = "f"
        data = self.downloaded(change, when=self.when)
        editing.move(sample.pk, 13, self.other)
        load = self.save(data)
        now = self.said(there)
        self.assertEqual((now.vial.event.country, now.vial.event.locality, self.said(sample).sex), ("Freedonia", "Pond", "f"))
        self.assertEqual((self.remarks(load, "stays")[0][:2], load.report["older"]["count"]), (("Place (locality)", "Mill"), 2))   # its country, and the number of the vial

    def test_a_sample_that_was_removed(self):
        sample, other = make_sample(12, sex="f"), make_sample(13, sex="f")

        def change(cells):
            cells[sample.pk, "sex"].value = cells[other.pk, "sex"].value = "m"
        data = self.downloaded(change, when=self.when)
        editing.remove(sample.pk, "lost", self.other)
        load = self.save(data)
        self.assertEqual(self.remarks(load, "stays"), [("Sex", "m", "This record was removed. Put it back first.")])
        self.assertEqual((self.said(sample).sex, self.said(other).sex), ("f", "m"))

    def test_what_the_lab_has_updated(self):
        """That came with a copy of its database. The history has it by the lab's own names."""
        first, second = (make_sample(number, country="Norway", labNotes="new") for number in (12, 13))
        copy = Load.objects.create(state=Load.State.LOADED)
        for sample in (first, second):
            Update.objects.create(table=RECORDS, number=sample.pk, load=copy, values={"country": ["Norwya", "Norway"], "uffeLabNotes": ["old", "new"]})
        load = self.check(f"catalogNumber,country,labNotes,downloadedOn\n{first.pk},norwya,mine,{self.when:%Y-%m-%d %H:%M:%S}")
        self.assertEqual((load.report["fields"], load.report["older"]["count"]), ([], 1))
        self.assertEqual((self.remarks(load, "stays")[0][:2], self.remarks(load, "stays")[0][2].split(",")[0]), (("Lab notes", "mine"), "updated by the lab"))

    def test_a_name_that_somebody_has_decided_about(self):
        """All samples with it follow, and their history does not say so."""
        minor, major = (make_species(name).valid_species_id for name in (MINOR, MAJOR))
        name = Name.objects.create(name="Fictus parvus", taxon_id=minor, candidates=[minor], found=Name.Found.SAME)
        sample = make_sample(12, scientificName="Fictus parvus", taxon_id=minor, name=name)
        data = self.downloaded(when=self.when)
        names.decide(name.pk, major, self.other, "")
        load = self.check(data)
        self.assertEqual((load.report["fields"], load.report["older"]["count"], load.report["stays"]["count"]), ([], 1, 0), load.report)
        data = self.downloaded(lambda cells: cells[sample.pk, "scientificName"].__setattr__("value", "Fictus"), when=self.when)
        load = self.check(data)
        self.assertEqual((load.report["fields"], load.report["stays"]["count"]), ([], 1))

    def test_one_waits_for_each_person(self):
        sample = make_sample(12)
        first, second = (self.check(f"catalogNumber,country\n{sample.pk},{country}") for country in ("Norway", "Sweden"))
        first.refresh_from_db()
        self.assertEqual((first.state, second.state, bytes(first.content)), (Load.State.DISCARDED, Load.State.CHECKED, b""))
        with self.captureOnCommitCallbacks() as later:
            tables.receive("x.csv", b"x", self.other)
        self.assertEqual(len(later), 1)   # the check is put in the queue
        second.refresh_from_db()
        self.assertEqual(second.state, Load.State.CHECKED)


class OthersFromTheSameEventTests(TableCase):
    def setUp(self):
        self.first, self.second, self.third = (make_sample(number, country="Norwya", locality="Old Mill") for number in (12, 13, 14))
        event = self.first.vial.event
        Vial.objects.update(event=event)
        Event.objects.exclude(pk=event.pk).delete()

    def countries(self):
        return [self.said(one).vial.event.country for one in (self.first, self.second, self.third)]

    def test_a_person_says_whether_they_go_along(self):
        for answer, countries in (("these", ["Norway", "Norwya", "Norwya"]), ("all", ["Norway"] * 3)):
            load = self.check(f"catalogNumber,country,fieldNumber\n{self.first.pk},Norway,{answer}\n{self.second.pk},,{answer}")
            question, = load.report["questions"]
            self.assertEqual((question["key"], question["answer"], question["count"], question["where"]), ("others", None, 2, [["vial", 13], ["vial", 14]]))
            self.assertEqual(loading.say_yes(load.pk, {}, self.by), 1)
            self.assertEqual(loading.say_yes(load.pk, {"others": "here"}, self.by), 1)
            self.go_on(load, others=answer)
            self.assertEqual(self.countries(), countries)
            self.setUpAgain()

    def setUpAgain(self):
        with locking.unlocked():
            Update.objects.all().delete()
        Vial.objects.update(event=self.first.vial.event)
        Event.objects.filter(pk=self.first.vial.event_id).update(country="Norwya")

    def test_all_of_them_are_in_the_table(self):
        load = self.save("vialNumber,country\n12,Norway\n13,Norway\n14,Norway")
        self.assertEqual((load.report["questions"], self.countries(), Event.objects.count()), ([], ["Norway"] * 3, 1))

    def test_what_is_only_about_the_vial(self):
        self.assertEqual(self.check("vialNumber,fieldNumber\n12,7").report["questions"], [])

    def test_different_things_about_one_event(self):
        """Then it was more than one, and nobody can say to which of them the others belong."""
        load = self.save("vialNumber,country\n12,Norway\n13,Sweden")
        self.assertEqual((load.report["questions"], self.countries()), ([], ["Norway", "Sweden", "Norwya"]))


class WhoSaysWhatItIsTests(TableCase):
    def setUp(self):
        self.sample = make_sample(12, species=MINOR, sex="f", identifiedBy="Doe, Jane", dateIdentified="2017-06-14", identificationRemarks="by its size",
                                  verbatimIdentification="F. m.", typeStatus="paratype")

    def table(self, **cells):
        return f"catalogNumber,{','.join(cells)}\n{self.sample.pk}," + ",".join(f'"{text}"' for text in cells.values())

    def said_that(self):
        """[(what somebody says that it is, who, when, their remarks, the name on the label, whether it counts)]"""
        return [(one.scientificName, one.identifiedBy, one.dateIdentified, one.identificationRemarks, one.verbatimIdentification, one.is_current)
                for one in self.sample.identifications.order_by("pk")]

    def test_a_name_that_was_wrong(self):
        load = self.save(self.table(scientificName=MAJOR))
        self.assertEqual(self.said_that(), [(MAJOR, "Doe, Jane", "2017-06-14", "by its size", "F. m.", True)])
        self.assertEqual((self.said(self.sample).current.taxon.scientific_name, load.report["corrected"], load.report["again"]), (MAJOR, 1, 0))
        self.assertEqual(self.changes(load)[0][:3], ("Species", f"{MINOR} Doe, 1900", f"{MAJOR} Roe, 1910"))

    def test_somebody_looked_at_it_again(self):
        """What it was said to be before stays. Only the label is still the same, and what the table says."""
        before = (MINOR, "Doe, Jane", "2017-06-14", "by its size", "F. m.", False)
        load = self.save(self.table(scientificName=MAJOR, identifiedBy="Roe, Rick", dateIdentified="2026", sex="m"))
        self.assertEqual(self.said_that(), [before, (MAJOR, "Roe, Rick", "2026", "", "F. m.", True)])
        self.assertEqual((self.said(self.sample).sex, load.report["corrected"], load.report["again"], load.report["beetles"]), ("m", 0, 1, 1))
        self.assertEqual(self.remarks(load, "look_at"), [])
        self.assertEqual({field for field, *_ in self.changes(load)}, {"Sex", "Species", "Identified by", "Identified on", "Remarks on the identification"})

    def test_what_the_table_has_goes_along(self):
        load = self.save(self.table(scientificName=MAJOR, identifiedBy="Roe, Rick", dateIdentified="2017-06-14", identificationRemarks="by its size"))
        self.assertEqual(self.said_that()[1], (MAJOR, "Roe, Rick", "2017-06-14", "by its size", "F. m.", True))
        self.assertEqual(self.remarks(load, "look_at"), [("Identified on (dateIdentified)", "14 Jun 2017", "This is still the day of the identification before.")])

    def test_somebody_has_to_say_so(self):
        load = self.check(self.table(scientificName=MAJOR, dateIdentified="2026"))
        self.assertEqual((load.state, self.remarks(load, "errors")), (Load.State.FAILED, [
            ("Species (scientificName)", MAJOR, "Write who says so, in “identifiedBy”.")]))
        self.save(self.table(scientificName=MAJOR, identifiedBy="Doe, Jane", dateIdentified="2026"))   # the same person
        self.assertEqual(self.said_that()[1][:3], (MAJOR, "Doe, Jane", "2026"))

    def test_the_same_species_written_another_way(self):
        """In the column with our name for it that changes nothing. In the one with the name as given it is a correction."""
        make_species("Fictus parvus")
        for text in (MINOR, f"{MINOR} Doe, 1900", MINOR.upper()):
            self.assertEqual(self.check(self.table(scientificName=text)).report["fields"], [])
        self.save(self.table(nameAsGiven=f"{MINOR} Doe", identifiedBy="J. Doe"))
        self.assertEqual(self.said_that(), [(f"{MINOR} Doe", "J. Doe", "2017-06-14", "by its size", "F. m.", True)])

    def test_both_columns_with_a_name(self):
        """What somebody said has more in it. But the two cannot be about two species."""
        self.save(self.table(scientificName=MAJOR, nameAsGiven=f"{MAJOR} Roe"))
        self.assertEqual(self.said_that()[0][0], f"{MAJOR} Roe")
        load = self.check(self.table(scientificName=MINOR, nameAsGiven="Fictus"))
        self.assertEqual(self.remarks(load, "errors"), [
            ("Species (scientificName)", MINOR, "The name as given is another one: “Fictus”. Change one of the two, and the other one follows.")])

    def test_nobody_knows_what_it_is(self):
        self.save(self.table(scientificName="CLEAR"))
        now = self.said(self.sample).current
        self.assertEqual((now.scientificName, now.taxon, now.name), ("", None, None))
        self.save(self.table(scientificName=MAJOR, identifiedBy="Roe, Rick"))   # the first one after that is no other one
        self.assertEqual(len(self.said_that()), 1)

    def test_a_beetle_that_nobody_has_identified(self):
        self.sample = make_sample(13)
        self.save(self.table(scientificName=MAJOR, identifiedBy="Roe, Rick"))
        self.assertEqual(self.said_that(), [(MAJOR, "Roe, Rick", "", "", "", True)])

    def test_a_name_that_we_do_not_have(self):
        load = self.check(self.table(scientificName="Fictus minorr"))
        self.assertEqual((self.remarks(load, "look_at")[0][2], load.report["look_at"]["first"][0]["instead"]),
                         ("This name is not in our species list.", [f"{MINOR} Doe, 1900"]))
        self.go_on(load)
        name = Name.objects.get(name="Fictus minorr")
        self.assertEqual((self.said(self.sample).current.name, self.said(self.sample).current.taxon), (name, None))

    def test_a_day_before_it_was_collected(self):
        """By what the table says about that."""
        load = self.check(self.table(eventDate="2018", dateIdentified="2017-06-15"))
        self.assertEqual(self.remarks(load, "look_at"), [("Identified on (dateIdentified)", "2017-06-15", "That is before it was collected: 2018.")])
        Event.objects.update(eventDate="2071")
        self.assertEqual(self.remarks(self.check(self.table(eventDate="2017", dateIdentified="2018")), "look_at"), [])


class UndoTests(TableCase):
    def undo(self, load, by=None):
        return undoing.undo(load.pk, by or self.other)

    def everything(self):
        """All that is said about all samples."""
        return ([(one.pk, one.sex, one.individualCount, one.gone_since) for one in Sample.objects.order_by("pk")],
                [(one.pk, one.number, one.public_from, one.project_id, one.labNotes, one.event.all_about_it) for one in Vial.objects.select_related("event").order_by("pk")],
                [*Identification.objects.order_by("sample", "pk").values_list("sample", "is_current", "scientificName", "identifiedBy", "dateIdentified", "name", "taxon")])

    def test_everything_says_again_what_it_said(self):
        make_species("Fictus parvus")
        name = Name.objects.create(name="F. minor of the lab", taxon_id=f"made-up {MINOR}", found=Name.Found.SAME, candidates=[f"made-up {MINOR}"])
        first = make_sample(12, species=MINOR, country="Norwya", decimalLatitude=1.123456789, decimalLongitude=2.5, project="Big one", public_from=LONG_AGO,
                            identifiedBy="Doe, Jane", individualCount=3, name=name)
        second = make_sample(12, sex="f")
        third = make_sample(13, species=MINOR, country="Norwya", public=False, identifiedBy="Doe, Jane", dateIdentified="2017")
        fourth = make_sample(14, public_from=date(2999, 1, 2), scientificName="Novus ignotus")
        before = self.everything()
        columns = "catalogNumber,country,coordinates,project,public,labNotes,scientificName,identifiedBy,sex,individualCount"
        load = self.save(f"""{columns}
            {first.pk},Norway,"3.5, 4.5",Small one,no,x,{MAJOR},,m,4
            {second.pk},,,,,,{MAJOR},"Roe, Rick",CLEAR,7
            {third.pk},Sweden,"3.5, 4.5",Big one,yes,CLEAR,{MAJOR},"Roe, Rick",m,
            {fourth.pk},CLEAR,,,no,y,Fictus parvus,,,""")
        self.assertEqual((load.report["vials"], load.report["beetles"], load.report["again"], load.report["corrected"]), (3, 4, 1, 2))
        self.assertNotEqual(self.everything(), before)
        about = self.undo(load)
        self.assertEqual((about["vials"], about["beetles"], about["stays"]), (3, 4, {"count": 0, "first": []}))
        after = self.everything()
        self.assertEqual(after[0], before[0])
        self.assertEqual(after[1], before[1])
        self.assertEqual([one for one in after[2] if one[2:] != ("", "", "", None, None)], before[2])   # the second one was not identified before
        load.refresh_from_db()
        self.assertEqual((load.state, load.report["undone"]["by"], load.report["vials"]), (Load.State.UNDONE, "other", 3))
        update = Update.objects.filter(table=Update.VIAL, number=third.vial_id).last()
        self.assertEqual((update.by, update.load, update.why, update.values["country"]), (self.other, load, "Undone: samples.csv", ["Sweden", "Norwya"]))
        self.assertIsNone(self.undo(load))   # only once

    def test_what_somebody_updated_since_stays(self):
        first, second = (make_sample(number, species=MINOR, country="Norwya", sex="f") for number in (12, 13))
        load = self.save(f"catalogNumber,country,sex,labNotes\n{first.pk},Norway,m,x\n{second.pk},Norway,m,x")
        editing.save_vial(first.vial_id, {"country": ("Norway", "Sweden")}, self.other)
        editing.save_beetle(second.pk, {"sex": ("m", "1 f, 2 m")}, self.other)
        about = self.undo(load)
        self.assertEqual([(self.said(one).vial.event.country, self.said(one).sex, self.said(one).vial.labNotes) for one in (first, second)],
                         [("Sweden", "f", ""), ("Norwya", "1 f, 2 m", "")])
        self.assertEqual(about["stays"], {"count": 2, "first": [["Country", "Sweden", ["vial", 12]], ["Sex", "1 f, 2 m", ["record", second.pk]]]})

    def test_a_beetle_that_somebody_looked_at_since(self):
        """What the table said about it is an earlier identification by now, and that stays too."""
        samples = [make_sample(number, species=MINOR, identifiedBy="Doe, Jane") for number in (12, 13)]
        load = self.save(f"catalogNumber,scientificName,identifiedBy,sex\n{samples[0].pk},{MAJOR},\"Roe, Rick\",f\n{samples[1].pk},{MAJOR},,f")
        for sample in samples:
            editing.identify_again(sample.pk, {"scientificName": MAJOR, "identifiedBy": "Poe, Pat"}, self.other, names.typed_here(MAJOR))
        about = self.undo(load)
        self.assertEqual([(self.said(one).current.identifiedBy, self.said(one).sex) for one in samples], [("Poe, Pat", "")] * 2)
        self.assertEqual({said[0] for said in about["stays"]["first"]}, {"Identification", "Name as given"})

    def test_a_name_that_somebody_decided_about_since(self):
        """That is no update of the samples: they go back to the name that they had, with what it is by now."""
        minor, major, parvus = (make_species(name).valid_species_id for name in (MINOR, MAJOR, "Fictus parvus"))
        name = Name.objects.create(name="Fictus", taxon_id=minor, candidates=[minor], found=Name.Found.SAME)
        sample = make_sample(12, scientificName="Fictus", taxon_id=minor, name=name)
        load = self.save(f"catalogNumber,nameAsGiven\n{sample.pk},{MAJOR}")
        names.decide(name.pk, parvus, self.other, "")
        names.decide(Name.objects.get(name=MAJOR).pk, minor, self.other, "")
        self.assertEqual(self.undo(load)["stays"]["count"], 0)
        now = self.said(sample).current
        self.assertEqual((now.scientificName, now.name, now.taxon_id), ("Fictus", name, parvus))

    def test_a_beetle_that_was_moved_since(self):
        editing.start(self.by)
        sample = make_sample(None, country="Norwya", sex="f")
        load = self.save(f"catalogNumber,country,sex\n{sample.pk},Norway,m")
        editing.move(sample.pk, make_sample(13, country="Norway").vial.number, self.other)
        about = self.undo(load)
        self.assertEqual((self.said(sample).sex, self.said(sample).vial.event.country, about["stays"]["first"][0][0]), ("f", "Norway", "Country"))

    def test_events_that_became_one(self):
        """Only the vials of the table go back."""
        known = {"locality": "Old Mill", "recordedBy": "Doe, Jane", "eventDate": "2017-06-14"}
        first, second = make_sample(12, **known, county="Mud"), make_sample(13, **known, county="Mudd")
        load = self.save(f"catalogNumber,county\n{first.pk},Mudd")
        self.assertEqual(Event.objects.count(), 1)
        self.undo(load)
        self.assertEqual([self.said(one).vial.event.county for one in (first, second)], ["Mud", "Mudd"])
        self.assertEqual(Event.objects.count(), 2)

    def test_while_a_copy_is_loaded(self):
        load = self.save(f"catalogNumber,sex\n{make_sample(12).pk},m")
        with mock.patch.object(locking, "for_a_load", side_effect=locking.Busy), self.assertRaises(locking.Busy):
            self.undo(load)
        load.refresh_from_db()
        self.assertEqual(load.state, Load.State.LOADED)
