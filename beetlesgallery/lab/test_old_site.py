"""
The file for the lab's old site (old_site.py). A made-up copy of the lab's database in SQLite stands for that site. It reads the
file like MariaDB does, but for a few words that it has other ones for.
"""
import io
import re
import sqlite3
from datetime import UTC, date, datetime, timedelta
from functools import partial
from unittest import mock

from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import editing, loading, names, old_site
from .at_the_lab import NAMES, RECORDS, TABLES, lab_values
from .locking import unlocked
from .models import Identification, Load, Name, Project, Sample, SwitchDay, Update, Vial
from .rows import Row, put_rows
from .test_loading import LoadingCase
from .testing import lab_file, make_species, person
from .visible import read, visible_samples, with_everything

DEFAULTS = {   # what the lab's database fills in by itself
    "uffeIsPublic": 1, "uffeDaysUntilPublic": 0, "dataOwner": "'UFFE'", "dateLastModified": "CURRENT_TIMESTAMP"}
AS_THERE = "".join(   # with the numbers as keys, as they are there
    f"ALTER TABLE {name} RENAME TO old; CREATE TABLE {name} ({table.number} INTEGER PRIMARY KEY, "
    + ", ".join(f"{column} DEFAULT {DEFAULTS.get(column, 'NULL')}" for column in (*table.columns, *table.left_out))
    + f"); INSERT INTO {name} SELECT * FROM old; DROP TABLE old;" for name, table in TABLES.items())

BEFORE = {"dateLastModified": "2019-01-02 03:04:05"}
AT_OLD_MILL = BEFORE | {"locality": "Old Mill", "country": "Freedonia", "eventDate": "2017-06-14", "latestDateCollected": "0000-00-00", "recordedBy": "Doe, Jane"}
LAB = {
    "resources": [
        {"uffeID": 1, "uffeVialID": 5, **AT_OLD_MILL, "taxonID": 5, "scientificName": "Fictus  minor", "sex": "unknown", "uffeLabNotes": "zebrawood",
         "decimalLatitude": 95, "decimalLongitude": 10, "recordedByID": "jd", "identifiedBy": "Roe, Rick", "identificationByID": "rr", "dateIdentified": "2018-03-00",
         "editedByUser": "jd", "dateEntered": "2018-02-03 10:11:12", "previousIdentifications": "Fictus vetus"},
        {"uffeID": 2, "uffeVialID": 5, **AT_OLD_MILL, "taxonID": 3, "scientificName": "Fictus sp_12", "typeStatus": "holotype"},
        {"uffeID": 3, "uffeVialID": 6, **AT_OLD_MILL},
        {"uffeID": 4, "uffeVialID": 7, "country": "Sylvania", "uffeIsPublic": 0, "uffeProject": "SURVEY", **BEFORE},
        {"uffeID": 9, "country": "Sylvania", "storageOrCultureMedium": "pinned", "uffeProject": "Not in the list", **BEFORE},
    ],
    "taxa": [{"taxonID": 3, "scientificName": "Fictus sp_12", "taxonRank": "morphospecies"},
             {"taxonID": 4, "scientificName": "Fictus Nobody, 1900", "taxonRank": "genus"},
             {"taxonID": 5, "scientificName": "Fictus minor", "taxonRank": "species"},
             {"taxonID": 6, "scientificName": "Fictus", "taxonRank": "genus"}],
    "projects": [{"projectID": 3, "projectName": "Survey"}],
    "users": [{"id": 1, "userID": "jd", "userFullName": "Doe, Jane", "password": "secret-hash"}],
}

class OldSite:
    """The lab's old site."""

    def __init__(self):
        self.database = sqlite3.connect(":memory:")
        self.database.deserialize(lab_file(LAB, AS_THERE))
        self.database.row_factory = sqlite3.Row

    def load(self, file):
        """Load a file. Returns what its last lines list."""
        file = re.sub(r"^SET .*;$", "", file, flags=re.M)
        for word, another in (("START TRANSACTION;", "BEGIN;"), ("INSERT IGNORE", "INSERT OR IGNORE"), ("CHAR(92 USING utf8mb4)", "CHAR(92)"),
                              (" IN ((", " IN (VALUES (")):
            file = file.replace(word, another)
        work, end, lists = file.rpartition("COMMIT;\n")
        self.database.executescript(work + end)
        return [row[0] for line in lists.splitlines() for row in self.database.execute(line)]

    def rows(self, table=RECORDS):
        """{a number: {column: value}, without what is not filled in}."""
        found = self.database.execute(f"SELECT * FROM {table} ORDER BY 1")
        return {row[0]: {column: row[column] for column in row.keys()[1:] if row[column] is not None} for row in found}

    def close(self):
        self.database.close()


class OldSiteCase(LoadingCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ann = person("ann")
        for name in ("Fictus minor", "Fictus novus", "Alius unus", "Fictus sp. undetermined"):
            make_species(name, scientific_name_authority="Nobody, 1900", tribe="Fictini", subfamily="Fictinae")

    def setUp(self):
        self.load(*LAB["resources"], **{table: rows for table, rows in LAB.items() if table != "resources"})
        editing.start(self.ann)
        self.there = OldSite()
        self.addCleanup(self.there.close)
        self.before = self.there.rows()

    # What people do here

    def save(self, pk, /, **values):
        """Change these fields of the sample with this record number, or of its vial or collecting event."""
        sample = Sample.objects.select_related("vial__event").get(pk=pk)
        things = {type(thing): thing for thing in (sample.vial.event, sample.vial, sample, sample.current or Identification())}
        of = {field: things[editing.TABLE_OF[field]] for field in values}
        changes = {field: (getattr(of[field], field), value) for field, value in values.items()}
        if all(isinstance(thing, (Sample, Identification)) for thing in of.values()):
            name = values.get("scientificName")
            editing.save_beetle(pk, changes, self.ann, name=names.typed_here(name) if name else None)
        else:
            editing.save_vial(sample.vial_id, changes, self.ann)

    def add(self, start, name="", **values):
        new = start()
        things = {type(thing): thing for thing in (new.vial.event, new.vial, new, new.current)}
        changes = {field: (getattr(things[editing.TABLE_OF[field]], field), value) for field, value in (values | {"scientificName": name}).items()}
        editing.add(new, changes, self.ann, name=names.typed_here(name) if name else None)
        return new

    def move(self, number, to, **more):
        editing.move(number, to, self.ann, **more)

    # The file

    def file(self):
        out = io.StringIO()
        self.count = old_site.write(out, visible_samples(self.loader, removed=True), day=date(2027, 1, 15))
        return out.getvalue()

    @cached_property
    def loader(self):
        return person("lab-loader", SAMPLES_LOAD)

    def bring_up_to_date(self):
        """Load a new file at the old site. Returns what is different there now: {record number: {column: (was, is)}}."""
        self.others = self.there.load(self.file())
        before, self.before = self.before, self.there.rows()
        return {number: {column: (was, now) for column in (*TABLES[RECORDS].columns,) if column not in ("editedByUser", "dateLastModified")
                         and (was := before.get(number, {}).get(column)) != (now := self.before.get(number, {}).get(column))}
                for number in sorted(before.keys() | self.before.keys()) if before.get(number) != self.before.get(number)}


class WrongLettersTests(OldSiteCase):
    """Some program at the lab took the letters of another one for others. They are right here, and there they stay as they are."""
    def setUp(self):
        self.enterContext(mock.patch.dict(LAB, resources=[
            {"uffeID": 1, "uffeVialID": 5, "uffeProject": "MÃ¼ller survey", "locality": "MÃ¼ller Ridge", "recordedByID": "mÃ¼", "uffeLabNotes": "CittÃ\u00a0", **BEFORE}],
            projects=[{"projectID": 3, "projectName": "MÃ¼ller survey"}], users=[{"id": 1, "userID": "mÃ¼", "userFullName": "MÃ¼ller, Max"}]))
        super().setUp()

    def test_only_what_somebody_updates_is_new_there(self):
        vial = Vial.objects.get()
        self.assertEqual((vial.event.locality, vial.event.recordedBy, vial.project.name, vial.labNotes), ("Müller Ridge", "Müller, Max", "Müller survey", "Città"))
        self.assertEqual((self.bring_up_to_date(), self.count), ({}, 0))
        self.save(1, county="Clay", labNotes="Città, top")
        self.assertEqual(self.bring_up_to_date(), {1: {"county": (None, "Clay"), "uffeLabNotes": ("CittÃ\u00a0", "Città, top")}})
        self.save(1, locality="Müller Hill")
        self.assertEqual(self.bring_up_to_date(), {1: {"locality": ("MÃ¼ller Ridge", "Müller Hill")}})


class UpdateTests(OldSiteCase):
    def test_nothing_was_touched(self):
        before = list(self.there.database.iterdump())
        self.assertEqual(self.bring_up_to_date(), {})
        self.assertEqual((self.count, self.others, list(self.there.database.iterdump())), (0, [], before))

    def test_only_what_is_different(self):
        """What the lab wrote its own way stays: "unknown", two spaces, a month without a day, no day, a place that is not on Earth."""
        self.save(1, individualCount=3)
        self.assertEqual(self.bring_up_to_date(), {1: {"individualCount": (None, 3)}})
        self.assertEqual(self.count, 1)
        there = self.before[1]
        when = Update.objects.get(load=None).made_at.astimezone(UTC)
        self.assertEqual((there["editedByUser"], there["dateLastModified"]), ("gallery", f"{when:%Y-%m-%d %H:%M:%S}"))
        self.assertEqual({column: there[column] for column in LAB["resources"][0] if column in there and column not in ("editedByUser", "dateLastModified")},
                         {column: value for column, value in LAB["resources"][0].items() if column not in ("uffeID", "editedByUser", "dateLastModified")})

    def test_when_it_was_updated_last(self):
        for hour, values in ((10, {"sex": "1 m"}), (12, {"sex": "2 f"}), (11, {"labNotes": ""})):   # the last one is about the vial
            self.save(1, **values)
            with unlocked():
                Update.objects.filter(pk=Update.objects.latest("pk").pk).update(made_at=datetime(2027, 1, 2, hour, tzinfo=UTC))
        self.bring_up_to_date()
        self.assertEqual([self.before[number]["dateLastModified"] for number in (1, 2)], ["2027-01-02 12:00:00", "2027-01-02 11:00:00"])

    def test_a_value_that_is_taken_away(self):
        self.save(1, labNotes="", locality="")
        self.assertEqual(self.bring_up_to_date(), {number: {"locality": ("Old Mill", None)} | ({"uffeLabNotes": ("zebrawood", None)} if number == 1 else {})
                                                   for number in (1, 2, 3)})

    def test_the_collecting_event(self):
        """It is written down in each record of each vial there."""
        self.save(1, country="Sylvania", eventDate="2017-06-14/2017-07", recordedBy="Poe, Pat", coordinates=(12.5, -7.25))
        self.assertEqual(Sample.objects.get(pk=1).vial.event, Sample.objects.get(pk=3).vial.event)
        different = self.bring_up_to_date()
        self.assertEqual(list(different), [1, 2, 3])
        self.assertEqual(different[3], {
            "country": ("Freedonia", "Sylvania"), "latestDateCollected": ("0000-00-00", "2017-07-00"),
            "recordedBy": ("Doe, Jane", "Poe, Pat"), "decimalLatitude": (None, 12.5), "decimalLongitude": (None, -7.25)})
        self.assertEqual(different[1]["recordedByID"], ("jd", None))   # that is somebody else
        self.assertEqual(different[1]["decimalLatitude"], (95, 12.5))

    def test_a_vial(self):
        self.save(4, number=70, preparations="ethanol", project=Project(name="Another's survey"), fieldNumber="17-3")
        self.assertEqual(self.bring_up_to_date(), {4: {
            "uffeVialID": (7, 70), "storageOrCultureMedium": (None, "ethanol"), "uffeProject": ("SURVEY", "Another's survey"), "uffeFieldVial": (None, "17-3")}})
        self.assertEqual(self.there.rows("projects"), {3: {"projectName": "Survey"}, 4: {"projectName": "Another's survey"}})
        self.save(4, project=Project(name="x" * 70))   # longer than what fits there
        self.save(9, sex="1 m")   # the lab has not put the project of this one in its list
        for _ in range(2):
            self.bring_up_to_date()
            self.assertEqual([row["projectName"] for row in self.there.rows("projects").values()], ["Survey", "Another's survey", "x" * 64])

    def test_what_is_public(self):
        tomorrow = timezone.now().date() + timedelta(days=1)
        self.save(4, public_from=timezone.now().date())
        self.assertEqual(self.bring_up_to_date(), {4: {"uffeIsPublic": (0, 1)}})
        self.save(4, public_from=tomorrow)   # until then it is private there, whatever that site makes of the number of days
        self.assertEqual(self.bring_up_to_date(), {4: {"uffeIsPublic": (1, 0)}})

    def test_what_it_is(self):
        self.save(1, scientificName="Fictus novus Nobody, 1900", identifiedBy="Poe, Pat")
        number = Name.objects.get(name="Fictus novus Nobody, 1900").pk
        self.assertEqual(self.bring_up_to_date(), {1: {
            "scientificName": ("Fictus  minor", "Fictus novus Nobody, 1900"), "taxonID": (5, number),
            "identifiedBy": ("Roe, Rick", "Poe, Pat"), "identificationByID": ("rr", None)}})
        self.assertEqual(self.there.rows(NAMES)[number], {
            "scientificName": "Fictus novus Nobody, 1900", "parentNameUsageID": 4, "parentNameUsage": "Fictus Nobody, 1900",
            "taxonKingdom": "Animalia", "taxonPhylum": "Arthropoda", "taxonClass": "Insecta", "taxonOrder": "Coleoptera",
            "taxonFamily": "Curculionidae", "taxonSubfamily": "Fictinae", "taxonTribe": "Fictini", "taxonGenus": "Fictus",
            "specificEpithet": "novus", "taxonRank": "species", "scientificNameAuthorship": "Nobody, 1900", "nomenclaturalCode": "ICZN",
            "taxonRemarks": "Added in the gallery"})

    def test_a_species_that_the_lab_writes_another_way(self):
        for number, name, at_the_lab in ((2, "Fictus minor Nobody, 1900", 5), (3, "Fictus sp. undetermined", 4)):   # not 3, "Fictus sp_12"
            self.save(number, scientificName=name)
            self.assertEqual(self.bring_up_to_date()[number]["taxonID"][1], at_the_lab)
        self.assertEqual(list(self.there.rows(NAMES)), [3, 4, 5, 6])

    def test_a_genus_that_the_lab_does_not_have(self):
        self.save(3, scientificName="Alius unus")
        self.save(4, scientificName="Nowhere in our list")
        self.bring_up_to_date()
        alius, nowhere = [*self.there.rows(NAMES).values()][-2:]
        self.assertEqual((alius["taxonGenus"], alius.get("parentNameUsageID")), ("Alius", None))
        self.assertEqual(nowhere, {"scientificName": "Nowhere in our list", "taxonRemarks": "Added in the gallery"})

    def test_it_is_not_identified_any_more(self):
        self.save(1, scientificName="", identifiedBy="")
        self.assertEqual(self.bring_up_to_date(), {1: {
            "scientificName": ("Fictus  minor", None), "taxonID": (5, None), "identifiedBy": ("Roe, Rick", None), "identificationByID": ("rr", None)}})

    def test_identified_again(self):
        for name, by, on in (("Fictus novus", "Poe, Pat", "2027"), ("Alius unus", "", "")):
            said = {"scientificName": name, "identifiedBy": by, "dateIdentified": on}
            editing.identify_again(1, said, self.ann, names.typed_here(name))
        there = self.bring_up_to_date()[1]
        self.assertEqual((there["scientificName"][1], there["previousIdentifications"]),
                         ("Alius unus", ("Fictus vetus", "Fictus vetus | Fictus minor, Roe, Rick, 2018-03 | Fictus novus, Poe, Pat, 2027")))
        self.assertEqual([row["scientificName"] for row in self.there.rows(NAMES).values()][4:], ["Alius unus"])   # not the one in between


class AddTests(OldSiteCase):
    def test_a_new_vial(self):
        added = self.add(editing.new_vial, "Fictus minor", number=editing.NEXT, country="Sylvania", sex="2 f", labNotes="zebrawood", project=Project(name="New one"))
        self.bring_up_to_date()
        there = self.before[added.pk]
        self.assertEqual(added.pk, 10)
        self.assertEqual({column: there.get(column) for column in there if column not in ("dateLastModified", "dateEntered")}, {
            "uffeVialID": 8, "country": "Sylvania", "sex": "2 f", "uffeLabNotes": "zebrawood", "uffeProject": "New one", "uffeIsPublic": 0,
            "uffeDaysUntilPublic": 0, "basisOfRecord": "PreservedSpecimen", "occurrenceID": "UFIFAS:UFFE:10", "scientificName": "Fictus minor",
            "taxonID": 5, "recordEnteredBy": "ann", "editedByUser": "gallery"})
        self.assertEqual(there["dateEntered"], timezone.localdate().isoformat())

    def test_another_beetle_in_a_vial_of_the_lab(self):
        added = self.add(partial(editing.new_beetle, 1), "Alius unus")
        self.assertEqual(list(self.bring_up_to_date()), [added.pk])   # the ones that were in it are the same
        self.assertEqual((self.before[added.pk]["uffeVialID"], self.before[added.pk]["locality"]), (5, "Old Mill"))

    def test_loaded_twice_and_from_an_older_file(self):
        added = self.add(editing.new_vial, "Alius unus", number=editing.NEXT, country="Sylvania")
        older = self.file()
        self.save(added.pk, sex="1 m")
        self.save(1, sex="2 f")
        newer = self.file()
        self.there.load(older)
        self.there.load(newer)
        once = self.there.rows(), self.there.rows(NAMES)
        self.there.load(newer)
        self.assertEqual((self.there.rows(), self.there.rows(NAMES)), once)
        other = OldSite()
        self.addCleanup(other.close)
        other.load(newer)
        self.assertEqual((other.rows(), other.rows(NAMES)), once)

    def test_somebody_goes_on_working_there(self):
        """
        They add a sample and a species, with numbers that are used here too, and edit a sample. All of that stays as it is, and the
        file says which ones it has left alone.
        """
        self.assertEqual([self.add(editing.new_vial, name, number=editing.NEXT, country="Sylvania").pk for name in ("Alius unus", "Fictus novus", "Fictus novus")],
                         [10, 11, 12])
        self.save(1, country="Sylvania")
        unus, novus = (Name.objects.get(name=name).pk for name in ("Alius unus", "Fictus novus"))
        self.there.database.executescript(f"""
            INSERT INTO taxa (taxonID, scientificName) VALUES ({novus}, 'Mine');
            INSERT INTO resources (uffeID, country, taxonID, dateLastModified) VALUES (12, 'Atlantis', {novus}, '2019-01-01 00:00:00');
            UPDATE resources SET country = 'Atlantis', editedByUser = 'jd', dateLastModified = '2019-01-02 03:04:06' WHERE uffeID = 2;""")
        self.before = self.there.rows()
        self.assertEqual(list(self.bring_up_to_date()), [1, 3, 10, 11])
        self.assertEqual((self.others, self.there.rows(NAMES)[novus]), ([novus, 2, 12], {"scientificName": "Mine"}))
        self.assertEqual({number: (self.before[number].get("scientificName"), self.before[number].get("taxonID")) for number in (10, 11, 12)},
                         {10: ("Alius unus", unus), 11: ("Fictus novus", None), 12: (None, novus)})   # there that is the number of theirs
        for number in (1, 2, 11, 12):
            editing.remove(number, "Lost", self.ann)
        self.assertEqual((list(self.bring_up_to_date()), self.others), ([1, 11], [2, 12]))
        self.assertEqual({number: row["country"] for number, row in self.before.items()},
                         {2: "Atlantis", 3: "Sylvania", 4: "Sylvania", 9: "Sylvania", 10: "Sylvania", 12: "Atlantis"})


class LaterTests(OldSiteCase):
    """What is newer there than the file stays the way it is."""
    def setUp(self):
        super().setUp()
        Load.objects.update(state_since=datetime(2020, 1, 1, tzinfo=UTC))

    def at(self, hour, do, *args, **values):
        """Somebody does this here at that time."""
        before = list(Update.objects.values_list("pk", flat=True))
        done = do(*args, **values)
        with unlocked():
            Update.objects.exclude(pk__in=before).update(made_at=datetime(2020, 1, 2, hour, tzinfo=UTC))
        return done

    def there_is(self, what):
        """Somebody does this right in the lab's database."""
        self.there.database.execute(what)
        self.before = self.there.rows()

    def test_an_older_file(self):
        added = self.at(9, self.add, editing.new_vial, "Alius unus", number=editing.NEXT, country="Sylvania")
        self.at(9, self.save, 1, sex="2 f")
        older = self.file()
        for number in (1, 4, added.pk):
            self.at(10, self.save, number, sex="3 f")
        self.at(10, editing.remove, 2, "Lost", self.ann)
        self.at(9, self.save, 3, sex="4 f")
        self.there.load(self.file())
        newer = self.there.rows()
        self.assertEqual(self.there.load(older), [1, added.pk])
        self.assertEqual(self.there.rows(), newer)

    def test_somebody_works_right_in_the_database(self):
        """Then it still says that it comes from here, but its time is a later one."""
        for hour, number in ((9, 1), (11, 4)):
            self.at(hour, self.save, number, sex="2 f")
        self.bring_up_to_date()
        self.there_is("UPDATE resources SET sex = 'mine', dateLastModified = '2020-01-02 10:00:00' WHERE uffeID = 1")
        self.assertEqual((self.bring_up_to_date(), self.others), ({}, [1]))
        self.at(9, editing.remove, 1, "Lost", self.ann)
        self.assertEqual((self.bring_up_to_date(), self.others), ({}, [1]))
        self.at(12, editing.put_back, 1, self.ann)
        self.assertEqual((self.bring_up_to_date(), self.others), ({1: {"sex": ("mine", "2 f")}}, []))

    def test_a_sample_without_a_time(self):
        """The lab has thousands of them, from before it kept the time."""
        self.there_is("UPDATE resources SET dateLastModified = '0000-00-00 00:00:00' WHERE uffeID = 1")
        self.save(1, sex="2 f")
        self.assertEqual((self.bring_up_to_date(), self.others), ({1: {"sex": ("unknown", "2 f")}}, []))

    def test_the_lab_deleted_it(self):
        """It does not come back because of something that somebody says about its collecting event here."""
        Update.objects.create(table=RECORDS, number=3, kind=Update.Kind.BACK, load=Load.objects.latest("pk"))   # they did so before, and undid it
        self.there_is("DELETE FROM resources WHERE uffeID = 3")
        self.save(1, country="Sylvania")
        self.assertEqual((list(self.bring_up_to_date()), self.others), ([1, 2], [3]))
        editing.remove(3, "Lost", self.ann)
        self.assertEqual((self.bring_up_to_date(), self.others), ({}, []))
        editing.put_back(3, self.ann)
        self.assertEqual((list(self.bring_up_to_date()), self.others), ([3], []))

    def test_they_deleted_one_that_was_added_here(self):
        added = self.add(editing.new_vial, "Alius unus", number=editing.NEXT, country="Sylvania")
        self.bring_up_to_date()
        self.there_is(f"DELETE FROM resources WHERE uffeID = {added.pk}")
        self.assertEqual((list(self.bring_up_to_date()), self.others), ([added.pk], []))


class MoveTests(OldSiteCase):
    def test_to_another_vial(self):
        self.save(1, locality="Old Creek")   # the vial that it leaves says something else than the lab
        self.move(1, 7)
        different = self.bring_up_to_date()
        self.assertEqual(different[1], {
            "uffeVialID": (5, 7), "locality": ("Old Mill", None), "country": ("Freedonia", "Sylvania"), "eventDate": ("2017-06-14", None),
            "latestDateCollected": ("0000-00-00", None), "recordedBy": ("Doe, Jane", None), "recordedByID": ("jd", None),
            "uffeLabNotes": ("zebrawood", None), "uffeIsPublic": (1, 0), "uffeProject": (None, "Survey")})
        self.assertEqual(different[2], {"locality": ("Old Mill", "Old Creek"), "uffeLabNotes": (None, "zebrawood")})   # the notes are the vial's here
        self.assertEqual(list(different), [1, 2, 3])

    def test_to_a_pin(self):
        self.move(1, None, preparations="pinned")
        self.assertEqual(self.bring_up_to_date(), {
            1: {"uffeVialID": (5, None), "storageOrCultureMedium": (None, "pinned")}, 2: {"uffeLabNotes": (None, "zebrawood")}})

    def test_some_of_them_to_a_pin(self):
        """There too they are two records then, and both say what the beetles were taken for before."""
        self.save(1, individualCount=3, sex="2 f, 1 m")
        editing.identify_again(1, {"scientificName": "Fictus novus", "identifiedBy": "Poe, Pat", "dateIdentified": "2027"}, self.ann, names.typed_here("Fictus novus"))
        self.bring_up_to_date()
        pin = editing.move(1, None, self.ann, preparations="pinned", some=(1, "1 m"))
        self.assertEqual(self.bring_up_to_date()[1], {"individualCount": (3, 2), "sex": ("2 f, 1 m", "2 f")})
        self.assertEqual({column: self.before[pin.pk].get(column) for column in (
            "uffeVialID", "individualCount", "sex", "storageOrCultureMedium", "locality", "scientificName", "previousIdentifications", "recordEnteredBy")},
            {"uffeVialID": None, "individualCount": 1, "sex": "1 m", "storageOrCultureMedium": "pinned", "locality": "Old Mill",
             "scientificName": "Fictus novus", "previousIdentifications": "Fictus minor, Roe, Rick, 2018-03", "recordEnteredBy": "ann"})

    def test_removed_and_put_back(self):
        editing.remove(1, "Entered twice", self.ann)
        self.bring_up_to_date()
        self.assertEqual((self.count, list(self.before)), (1, [2, 3, 4, 9]))
        editing.put_back(1, self.ann)
        there = {column: (None, value) for column, value in OldSite().rows()[1].items() if column not in ("editedByUser", "dateLastModified")}
        self.assertEqual(self.bring_up_to_date(), {1: there})   # all that the lab wrote


class TextTests(OldSiteCase):
    def test_whatever_somebody_types(self):
        """Nothing in a text is taken for a part of the SQL."""
        for text in ("Jane's \"Mill\"", "a\\b'); DROP TABLE resources; --", "ends with \\", "\\'", "two\nlines;\r\n-- three", "\ue000 \\", "50 % \u2640 \U0001f41e",
                     "COMMIT;", "NULL", "0"):
            with self.subTest(text=text):
                self.save(1, occurrenceRemarks=text)
                self.assertNotIn("\\", self.file())
                self.bring_up_to_date()
                self.assertEqual(self.before[1]["occurrenceRemarks"], text)

    def test_a_backslash(self):
        """Without the character set MariaDB takes all of the text for bytes, and an accent in it becomes two other letters."""
        self.assertEqual(old_site.sql("\u00c5s\\"), "REPLACE('\u00c5s\ue000', '\ue000', CHAR(92 USING utf8mb4))")

    def test_numbers(self):
        self.assertEqual([old_site.sql(value) for value in (0, 3, -7.25, 1e-05, None, "", "0")], ["0", "3", "-7.25", "1e-05", "NULL", "NULL", "'0'"])


class BackAgainTests(OldSiteCase):
    def all_here(self):
        """All that is said about each sample."""
        samples = Sample.objects.filter(pk__in=visible_samples(self.loader).values("pk"))
        return {sample.pk: lab_values(sample) | {"species": sample.current and sample.current.taxon_id, "event": sample.vial.event.all_about_it}
                for sample in read(with_everything(visible_samples(self.loader).filter(pk__in=samples)))}

    def test_a_copy_of_the_old_site_says_the_same_as_the_gallery(self):
        """Everything that can happen here, then the file, and then the lab's database as if it came in for the first time."""
        self.save(1, country="Sylvania", eventDate="2017-06-14/2017-07", coordinates=(12.5, -7.25), labNotes="", preparations="ethanol")
        self.save(2, sex="1 m", scientificName="Fictus novus Nobody, 1900", dateIdentified="2027-01")
        self.move(3, editing.NEXT, preparations="dry")
        new = self.add(editing.new_vial, "Alius unus", number=editing.NEXT, country="Freedonia", public_from=date(2020, 1, 1), individualCount=2)
        self.add(partial(editing.new_beetle, new.pk), "Fictus minor Nobody, 1900", lifeStage="larva")
        pin = self.add(partial(editing.new_vial, 9))
        self.move(pin.pk, 7)
        editing.remove(9, "Lost", self.ann)
        editing.identify_again(4, {"scientificName": "Fictus minor"}, self.ann, names.typed_here("Fictus minor"))
        here, vials = self.all_here(), set(Vial.objects.exclude(samples=None).values_list("number", flat=True))
        self.assertEqual(len(here), 7)
        self.bring_up_to_date()
        SwitchDay.objects.all().delete()
        load = self.receive(data=self.there.database.serialize())
        loading.check(load.pk)
        Load.move(load.pk, [Load.State.CHECKED], Load.State.LOADING)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem), (Load.State.LOADED, ""))
        self.assertEqual(self.all_here(), here)
        self.assertEqual(set(Vial.objects.exclude(samples=None).exclude(samples__gone_since__isnull=False).values_list("number", flat=True)), vials - {None})


class PageTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.loader = person("loader", SAMPLES_LOAD)
        self.client.force_login(self.loader)
        self.address = reverse("samples_old_site")

    def test_there_is_nothing_to_tell(self):
        nothing = "Nothing was edited here that the lab's old site does not have."
        self.assertContains(self.client.get(reverse("samples_data")), nothing)
        answer = self.client.get(self.address)
        self.assertRedirects(answer, reverse("samples_data"), fetch_redirect_response=False)
        self.assertEqual([str(message) for message in get_messages(answer.wsgi_request)], [nothing])

    def test_the_file(self):
        """Also before the switch day: then the people at the lab still work there."""
        self.assertContains(self.client.get(reverse("samples_data")), "Download</button>", 1)   # only the other one
        put_rows(RECORDS, [Row(1, {"country": "Freedonia", "uffeIsPublic": 0})])
        vial = Vial.objects.create(event=editing.Event.objects.create(country="Freedonia"))
        Sample.objects.create(pk=1, vial=vial)
        editing.save_vial(vial.pk, {"country": ("Freedonia", "Sylvan\u00eda")}, self.loader)
        page = self.client.get(reverse("samples_data"))
        self.assertContains(page, "1</span> sample</strong> was edited here. This file brings the lab's old site up to date with it.")
        self.assertContains(page, "Download</button>", 2)
        file = self.client.get(self.address)
        self.assertEqual((file["Content-Type"], file["Cache-Control"], file["Content-Disposition"]), (
            "application/sql", "max-age=0, no-cache, no-store, must-revalidate, private",
            f'attachment; filename="samples_for_the_old_site_{timezone.localdate().isoformat()}.sql"'))
        text = b"".join(file.streaming_content).decode("utf-8")
        self.assertIn("country = 'Sylvan\u00eda'", text)
        self.assertIn("COMMIT;\nSELECT uffeID", text)
        self.assertIn(f"for the lab's old site.\n-- Made on {timezone.localdate().isoformat()}.", text)

        editing.remove(1, "Lost", self.loader)
        self.assertContains(self.client.get(reverse("samples_data")), "1</span> sample</strong> was edited here")
        self.assertIn("DELETE FROM resources WHERE uffeID = 1 ", b"".join(self.client.get(self.address).streaming_content).decode())

    def test_only_for_people_who_load_samples(self):
        editing.start()
        self.client.logout()
        self.assertRedirectsToLogin(self.client.get(self.address))
        for user in (self.user, self.staff, person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE), person("editor", SAMPLES_EDIT)):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.address).status_code, 403, user)
