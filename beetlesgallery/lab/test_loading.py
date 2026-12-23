"""Loading a copy of the lab's database (loading.py): what is taken from the file, what the check says, what loading does."""
import gzip
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings

from beetlesgallery.lab import loading
from beetlesgallery.lab.models import LONG_AGO, Load, Person, Photo, Project, Sample, Taxon, Update
from beetlesgallery.lab.testing import lab_file

State = Load.State


class LoadingCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("loader", password="pw")

    def receive(self, tables=None, change=None, data=None):
        """An upload, as the page does it. The check is not run yet."""
        with mock.patch("beetlesgallery.lab.tasks.check_load_task.delay") as self.queued:
            with self.captureOnCommitCallbacks(execute=True):
                return loading.receive("lab.sqlite", lab_file(tables, change) if data is None else data, self.user)

    def check(self, tables=None, change=None):
        load = self.receive(tables, change)
        loading.check(load.pk)
        load.refresh_from_db()
        return load

    def load(self, *samples, **tables):
        """Upload, check and load; what came out."""
        load = self.check({"resources": samples, **tables})
        if load.state == State.CHECKED:
            Load.move(load.pk, [State.CHECKED], State.LOADING)
            loading.bring_in(load.pk)
            load.refresh_from_db()
        self.assertEqual((load.state, load.problem), (State.LOADED, ""))
        return load

    def counts(self, load, table="resources"):
        found = next(t for t in load.report["tables"] if t["table"] == table)
        return {kind: found[kind] for kind in Update.Kind.values if found[kind]}


class ReadingTests(LoadingCase):
    def test_passwords_emails_and_other_tables_are_not_taken(self):
        load = self.receive({
            "resources": [{"uffeID": 1}],
            "users": [{"id": 7, "userID": "ab", "userFullName": "Made Up", "password": "secret-hash", "email": "made.up@example.org",
                       "userAffiliations": "nowhere", "userNotes": "a note"}],
        }, "CREATE TABLE logins (word); INSERT INTO logins VALUES ('secret-word');")
        kept = gzip.decompress(load.content).decode()
        self.assertIn("Made Up", kept)
        for secret in ("secret-hash", "made.up@example.org", "nowhere", "a note", "secret-word"):
            self.assertNotIn(secret, kept)
            self.assertNotIn(secret, str(load.report))
        self.assertEqual(load.report["other_tables"], [["logins", 1]])
        self.assertEqual(load.report["new_columns"], [])   # those four are left out on purpose

    def test_a_good_file_waits_for_its_check(self):
        load = self.receive({"resources": [{"uffeID": 1}]})
        self.assertEqual((load.state, load.by, load.file_name), (State.CHECKING, self.user, "lab.sqlite"))
        self.queued.assert_called_once_with(load.pk)

    def test_a_file_that_cannot_be_used(self):
        good = {"resources": [{"uffeID": 1}]}
        whole = lab_file({"resources": [{"uffeID": n, "locality": "x" * 500} for n in range(1, 400)]})
        cases = {
            "not a database": (b"uffeID,locality\n1,Here\n", "This is not an SQLite database."),
            "nothing in it": (b"", "This is not an SQLite database."),
            "cut off": (whole[:len(whole) // 2], "The file is damaged. Please make the copy again."),
            "a table is missing": (lab_file(good, "DROP TABLE taxa"), "The table taxa is not in the file."),
            "a view is not a table": (lab_file(good, "DROP TABLE taxa; CREATE VIEW taxa AS SELECT 1 AS taxonID"), "The table taxa is not in the file."),
            "a column is missing": (lab_file(good, "ALTER TABLE resources DROP COLUMN locality"),
                                    "The table resources in the file has no locality."),
            "no samples": (lab_file({}), "There are no samples in the file."),
            "not text or a number": (lab_file(good, "UPDATE resources SET locality = x'ff00'"),
                                     "The table resources holds something that is not text or a number."),
        }
        for label, (data, problem) in cases.items():
            with self.subTest(label):
                load = self.receive(data=data)
                self.assertEqual((load.state, bytes(load.content)), (State.FAILED, b""))
                self.assertIn(problem, load.problem)
                self.queued.assert_not_called()

    def test_only_one_load_waits(self):
        first = self.check({"resources": [{"uffeID": 1}]})
        self.receive(data=b"no database")          # a wrong file does not push it aside
        first.refresh_from_db()
        self.assertEqual(first.state, State.CHECKED)
        self.receive({"resources": [{"uffeID": 2}]})   # a good one does
        first.refresh_from_db()
        self.assertEqual((first.state, bytes(first.content)), (State.DISCARDED, b""))

    def test_never_on_staging(self):
        with override_settings(STAGING=True), self.assertRaises(PermissionDenied):
            loading.receive("lab.sqlite", lab_file({"resources": [{"uffeID": 1}]}), self.user)
        self.assertFalse(Load.objects.exists())


class CheckTests(LoadingCase):
    def test_the_check_says_what_loading_would_do_and_does_nothing(self):
        self.load({"uffeID": 1, "locality": "Here"}, {"uffeID": 2}, {"uffeID": 3})
        before = list(Sample.objects.order_by("uffeID").values())
        load = self.check({"resources": [{"uffeID": 1, "locality": "There", "county": "Alachua"}, {"uffeID": 3}, {"uffeID": 4}],
                           "taxa": [{"taxonID": 5, "scientificName": "Madeupus exemplum"}]})
        self.assertEqual(load.state, State.CHECKED)
        self.assertEqual(self.counts(load), {"added": 1, "updated": 1, "gone": 1})
        self.assertEqual(self.counts(load, "taxa"), {"added": 1})
        self.assertEqual(sorted(load.report["fields"]), [["county", 1], ["locality", 1]])
        self.assertEqual(list(Sample.objects.order_by("uffeID").values()), before)
        self.assertFalse(Taxon.objects.exists())

    def test_a_file_with_nothing_new_is_done_at_once(self):
        rows = [{"uffeID": 1, "locality": "", "county": None, "decimalLatitude": 29.65, "coordinatePrecision": 0.0001}]
        self.load(*rows)
        load = self.check({"resources": rows})
        self.assertEqual((load.state, self.counts(load), bytes(load.content)), (State.LOADED, {}, b""))

    def warnings(self, *samples, change=None):
        return self.check({"resources": samples}, change).report["warnings"]

    def test_an_older_file_gets_a_warning(self):
        self.load({"uffeID": 1, "dateLastModified": "2026-05-02 10:00:00"})
        older, newer = {"uffeID": 1, "dateLastModified": "2026-05-02 09:59:59"}, {"uffeID": 1, "dateLastModified": "2026-05-03 08:00:00"}
        self.assertIn("older than the samples here", self.warnings(older)[0])
        self.assertFalse(any("older" in text for text in self.warnings(newer)))
        self.assertIn("older than the samples here", self.warnings({"uffeID": 1})[0])   # a file that does not say

    def test_a_lot_of_updates_or_missing_samples_gets_a_warning(self):
        here = [{"uffeID": n} for n in range(1, 201)]
        self.load(*here)
        self.assertEqual(self.warnings(*here[2:], {"uffeID": 201}), [])   # 1 in 100 may go missing
        self.assertIn("3 of the 200 samples here are not in this file", self.warnings(*here[3:])[0])
        some = [row | {"locality": "New"} for row in here]
        self.assertEqual(self.warnings(*some[:40], *here[40:]), [])       # and 1 in 5 be updated
        self.assertIn("41 of the 200 samples here would be updated", self.warnings(*some[:41], *here[41:])[0])

    def test_a_column_we_do_not_know_gets_a_warning(self):
        said = self.warnings({"uffeID": 1}, change="ALTER TABLE resources ADD COLUMN moonPhase")
        self.assertEqual(said, ["The lab has columns that are not copied yet: resources.moonPhase."])

    def test_a_value_that_does_not_fit_stops_it(self):
        cases = {
            "uffeVialID": ["12a", 3000000000, -1, 1.5], "decimalLatitude": ["north"], "coordinatePrecision": [100, 0.123456789],
            "locality": ["a\0b"], "uffeIsPublic": [None],
        }
        for name, values in cases.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    load = self.check({"resources": [{"uffeID": 1}, {"uffeID": 22, name: value}]})
                    self.assertEqual((load.state, load.problem), (State.FAILED,
                                     f"The table resources, row 22: the value of {name} does not fit."))

    def test_the_same_number_twice_stops_it(self):
        for between in (0, loading.ROWS_AT_ONCE):   # next to each other, and too far apart to be compared together
            with self.subTest(between=between):
                rows = [{"uffeID": 1}, *({"uffeID": 100 + n} for n in range(between)), {"uffeID": 1}]
                self.assertEqual(self.check({"resources": rows}).problem, "The table resources has the same number twice.")

    def test_discarded_during_the_check_stays_discarded(self):
        load = self.receive({"resources": [{"uffeID": 1}]})
        real = loading.compare

        def slow(*args):
            Load.move(load.pk, Load.OPEN, State.DISCARDED)
            return real(*args)

        with mock.patch.object(loading, "compare", slow):
            loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, bytes(load.content)), (State.DISCARDED, b""))

    def test_an_error_is_reported_without_its_details(self):
        load = self.receive({"resources": [{"uffeID": 1}]})
        with mock.patch.object(loading, "compare", side_effect=RuntimeError("inside")), self.assertLogs(loading.logger, "ERROR"):
            loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem), (State.FAILED, "The check stopped with an error."))


class BringInTests(LoadingCase):
    def history(self, number, table="resources"):
        return [(u.kind, u.values) for u in Update.objects.filter(table=table, number=number).order_by("id")]

    def test_every_value_arrives_as_it_is(self):
        row = {"uffeID": 12, "uffeVialID": 34, "uffePlateID": "007", "eventDate": "2017-06-00", "latestDateCollected": "0000-00-00",
               "locality": "", "county": None, "uffeLabNotes": "two\r\nlines\tand \u00e9 \u6797", "decimalLatitude": 29.653815,
               "decimalLongitude": -82.3, "coordinatePrecision": 0.0001, "minimumElevationInMeters": -3, "uffeIsPublic": 0}
        self.load(row, users=[{"id": 7, "userID": "ab", "userFullName": "Made Up", "password": "x"}],
                  projects=[{"projectID": 3, "projectName": "Made-up project"}], uffePhotos=[{"uffePhotoID": 9, "photoFileName": "a.jpg"}])
        sample = Sample.objects.get()
        self.assertEqual({name: getattr(sample, name) for name in row}, row | {"coordinatePrecision": Decimal("0.0001")})
        self.assertEqual(Person.objects.values_list("number", "userID", "userFullName").get(), (7, "ab", "Made Up"))
        self.assertEqual((Project.objects.get().projectName, Photo.objects.get().photoFileName), ("Made-up project", "a.jpg"))

    def test_our_own_columns_follow_the_labs_values(self):
        name = {"taxonID": 5, "scientificName": "Madeupus exemplum"}
        self.load({"uffeID": 1, "taxonID": 5, "eventDate": "2017-06-00", "uffeIsPublic": 0}, taxa=[name])
        sample = Sample.objects.get()
        self.assertEqual((sample.taxon.scientificName, sample.collected_from, sample.collected_to, sample.public_from),
                         ("Madeupus exemplum", date(2017, 6, 1), date(2017, 6, 30), None))
        self.load({"uffeID": 1, "taxonID": 0, "eventDate": "2018-00-00", "uffeIsPublic": 1}, taxa=[name])
        sample = Sample.objects.get()
        self.assertEqual((sample.taxon, sample.collected_from, sample.collected_to, sample.public_from),
                         (None, date(2018, 1, 1), date(2018, 12, 31), LONG_AGO))

    def test_a_name_that_joins_the_species_list_later_finds_its_samples(self):
        self.load({"uffeID": 1, "taxonID": 5}, {"uffeID": 2, "taxonID": 0}, {"uffeID": 3})
        self.assertFalse(Sample.objects.exclude(taxon=None).exists())
        load = self.load({"uffeID": 1, "taxonID": 5}, {"uffeID": 2, "taxonID": 0}, {"uffeID": 3}, taxa=[{"taxonID": 5}])
        self.assertEqual(self.counts(load), {})   # nothing at the lab says that these samples are different
        self.assertEqual(list(Sample.objects.exclude(taxon=None).values_list("uffeID", "taxon__taxonID")), [(1, 5)])

    def test_updated_gone_and_back(self):
        self.load({"uffeID": 1, "locality": "Here", "sex": None}, {"uffeID": 2})
        ours = {sample.uffeID: sample.id for sample in Sample.objects.all()}

        load = self.load({"uffeID": 1, "locality": "There", "sex": ""})
        self.assertEqual(self.counts(load), {"updated": 1, "gone": 1})
        one, two = Sample.objects.order_by("uffeID")
        self.assertEqual((one.locality, one.sex, one.gone_since), ("There", "", None))
        self.assertIsNotNone(two.gone_since)

        again = self.load({"uffeID": 1, "locality": "There", "sex": "", "county": "Alachua"})
        self.assertEqual(self.counts(again), {"updated": 1})   # gone is said once

        back = self.load({"uffeID": 1, "locality": "There", "sex": "", "county": "Alachua"}, {"uffeID": 2, "locality": "Found"})
        self.assertEqual(self.counts(back), {"back": 1})
        two = Sample.objects.get(uffeID=2)
        self.assertEqual((two.gone_since, two.locality), (None, "Found"))

        self.assertEqual(self.history(1), [("added", {}), ("updated", {"locality": ["Here", "There"], "sex": [None, ""]}),
                                           ("updated", {"county": [None, "Alachua"]})])
        self.assertEqual(self.history(2), [("added", {}), ("gone", {}), ("back", {"locality": [None, "Found"]})])
        self.assertEqual({sample.uffeID: sample.id for sample in Sample.objects.all()}, ours)   # still the same rows

    def test_the_file_is_gone_afterwards(self):
        self.assertEqual(bytes(self.load({"uffeID": 1}).content), b"")

    def test_all_or_nothing(self):
        self.load({"uffeID": 1, "locality": "Here"}, {"uffeID": 2})
        load = self.check({"resources": [{"uffeID": 1, "locality": "There"}, {"uffeID": 3}]})
        Load.move(load.pk, [State.CHECKED], State.LOADING)
        with mock.patch.object(loading, "mark_gone", side_effect=RuntimeError("inside")), self.assertLogs(loading.logger, "ERROR"):
            loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem, bytes(load.content)), (State.FAILED, "Loading stopped with an error.", b""))
        self.assertEqual(list(Sample.objects.order_by("uffeID").values_list("uffeID", "locality")), [(1, "Here"), (2, None)])
        self.assertFalse(load.updates.exists())

    def test_only_what_somebody_said_yes_to_is_loaded(self):
        load = self.check({"resources": [{"uffeID": 1}]})
        loading.bring_in(load.pk)   # nobody has
        Load.move(load.pk, [State.CHECKED], State.LOADING)
        Load.move(load.pk, Load.OPEN, State.DISCARDED)
        loading.bring_in(load.pk)   # changed their mind before it started
        self.assertFalse(Sample.objects.exists())

    def test_it_compares_again_when_it_loads(self):
        """Somebody else loaded a file between the check and the yes."""
        load = self.check({"resources": [{"uffeID": 1, "locality": "There"}]})
        self.assertEqual(self.counts(load), {"added": 1})
        Sample.objects.create(uffeID=1, locality="Here")
        Load.move(load.pk, [State.CHECKED], State.LOADING)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, self.counts(load)), (State.LOADED, {"updated": 1}))
        self.assertEqual(Sample.objects.get().locality, "There")

    def test_more_rows_than_go_in_at_once(self):
        many = [{"uffeID": n} for n in range(1, loading.ROWS_AT_ONCE * 2 + 2)]
        self.assertEqual(self.counts(self.load(*many)), {"added": len(many)})
        self.assertEqual(self.counts(self.load(*many[:1])), {"gone": len(many) - 1})
        self.assertEqual(Sample.objects.filter(gone_since=None).count(), 1)
