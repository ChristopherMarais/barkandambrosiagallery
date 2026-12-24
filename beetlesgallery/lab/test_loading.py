"""Loading a copy of the lab's database (loading.py): what is taken from the file, what the check says, what loading does."""
import gzip
import json
from functools import partial
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE
from beetlesgallery.beetles_app.test_error_report_contents import KeepsReports
from beetlesgallery.lab import loading
from beetlesgallery.lab.at_the_lab import TABLES
from beetlesgallery.lab.models import Event, Identification, Load, Project, Sample, Update, Vial
from beetlesgallery.lab.rows import Row, all_rows, put_rows, rows_with
from beetlesgallery.lab.testing import lab_file, person
from beetlesgallery.lab.visible import visible_samples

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
            "a value that is much too long": (lab_file({"resources": [{"uffeID": 1, "locality": "x" * (loading.LONGEST + 1)}]}),
                                              "There is a value in the file that is too long."),
        }
        for label, (data, problem) in cases.items():
            with self.subTest(label):
                load = self.receive(data=data)
                self.assertEqual((load.state, bytes(load.content)), (State.FAILED, b""))
                self.assertIn(problem, load.problem)
                self.queued.assert_not_called()

    def test_a_file_that_would_keep_new_values_next_to_it(self):
        """SQLite can do that (WAL). Then the file says so, and SQLite does not open such a one in memory."""
        data = lab_file({"resources": [{"uffeID": 1}]})
        self.assertEqual(data[18:20], b"\1\1")
        self.assertEqual(self.receive(data=data[:18] + b"\2\2" + data[20:]).state, State.CHECKING)

    def test_a_file_that_keeps_the_server_busy(self):
        rows = "CREATE TABLE other AS WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 100000) SELECT x FROM c"
        data = lab_file({"resources": [{"uffeID": 1, "locality": "Here"}]}, rows)
        self.assertEqual(self.receive(data=data).state, State.CHECKING)
        for limit, value, problem in (("SECONDS", 0, "It takes too long to read the file."), ("MOST", 100, "There is more in the file than can be loaded.")):
            with self.subTest(limit), mock.patch.object(loading, limit, value):
                self.assertEqual(self.receive(data=data).problem, problem)

    def test_nothing_in_the_file_gets_to_run(self):
        """SQLite looks whether each row keeps to the rules of its table, and a rule can be made to take forever."""
        rule = "CREATE TABLE other (x CHECK (length(replace(hex(zeroblob(900000)), '0', '11')) = x)); PRAGMA ignore_check_constraints = ON; INSERT INTO other VALUES (1)"
        self.assertEqual(self.receive({"resources": [{"uffeID": 1}]}, rule).problem, "")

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
    def everything(self):
        return [list(all_rows(table)) for table in TABLES] + [
            list(model.objects.order_by("id").values()) for model in (Update, Event, Vial, Sample, Identification, Project)]

    def test_the_check_says_what_loading_would_do_and_does_nothing(self):
        self.load({"uffeID": 1, "locality": "Here", "scientificName": "Madeupus exemplum"}, {"uffeID": 2}, {"uffeID": 3})
        before = self.everything()
        load = self.check({"resources": [{"uffeID": 1, "locality": "There", "county": "Alachua"}, {"uffeID": 3}, {"uffeID": 4}],
                           "taxa": [{"taxonID": 5, "scientificName": "Madeupus exemplum"}], "projects": [{"projectID": 1, "projectName": "New"}]})
        self.assertEqual(load.state, State.CHECKED)
        self.assertEqual(self.counts(load), {"added": 1, "updated": 1, "gone": 1})
        self.assertEqual(self.counts(load, "taxa"), {"added": 1})
        self.assertEqual(sorted(load.report["fields"]), [["county", 1], ["locality", 1], ["scientificName", 1]])
        self.assertEqual((load.report["made"]["sample"], load.report["made"]["not in vials"]), (4, 4))
        self.assertEqual(self.everything(), before)

    def test_the_check_says_the_same_as_the_load(self):
        load = self.check({"resources": [{"uffeID": 1, "uffeVialID": 3, "eventDate": "2017-13-01"}, {"uffeID": 2, "uffePlateID": "x"}]})
        said = load.report
        Load.move(load.pk, [State.CHECKED], State.LOADING)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.report), (State.LOADED, said))

    def test_a_file_with_nothing_new(self):
        rows = [{"uffeID": 1, "uffeVialID": 12, "locality": "", "county": None, "decimalLatitude": 29.65, "coordinatePrecision": 0.0001}]
        self.load(*rows)
        self.assertEqual(self.counts(self.check({"resources": rows})), {})
        same = [rows[0] | {"uffeVialID": "12", "decimalLatitude": "29.65"}]   # made by another program
        self.assertEqual(self.counts(self.check({"resources": same})), {})
        self.assertEqual(self.counts(self.check({"resources": [rows[0] | {"locality": None}]})), {"updated": 1})   # "" is not None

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

    def test_a_row_that_cannot_be_kept_stops_it(self):
        for number in ("12a", 3_000_000_000, -1, 1.5, None, 0):
            with self.subTest(number=number):
                load = self.check({"resources": [{"uffeID": 1}, {"uffeID": number}]})
                self.assertEqual((load.state, load.problem), (State.FAILED, f"The table resources has a row with the number {number}."))
        load = self.check({"resources": [{"uffeID": 1}, {"uffeID": 22, "locality": "a\0b"}]})
        self.assertEqual((load.state, load.problem), (State.FAILED, "The table resources, row 22: the text in locality is damaged."))
        load = self.check({"resources": [{"uffeID": "12\0a"}]})
        self.assertEqual((load.state, load.problem), (State.FAILED, "The table resources has a row with the number 12 a."))
        load = self.check({"resources": [{"uffeID": 1}, {"uffeID": 22, "uffeProject": "x" * 256}]})
        self.assertEqual((load.state, load.problem), (State.FAILED, "The table resources, row 22: the text in uffeProject is longer than 255 letters."))

    def test_a_number_can_be_written_in_other_ways(self):
        """That depends on the program that made the file."""
        ways = [{"uffeID": 1, "uffeVialID": 7}, {"uffeID": "2", "uffeVialID": "7"}, {"uffeID": 3.0, "uffeVialID": 7.0}, {"uffeID": 4, "uffeVialID": 7},
                {"uffeID": 5, "uffeVialID": " 7.0 ", "uffeIsPublic": "1", "uffeDaysUntilPublic": "0", "taxonID": "6"}]
        load = self.load(*ways, taxa=[{"taxonID": "6", "scientificName": "Madeupus exemplum"}])
        self.assertEqual(load.report["odd"]["count"], 0)
        self.assertEqual(Vial.objects.get().number, 7)
        self.assertEqual(list(Vial.objects.get().samples.order_by("id").values_list("id", flat=True)), [1, 2, 3, 4, 5])
        self.assertTrue(Vial.objects.get().is_public)
        self.assertEqual(Identification.objects.get().scientificName, "Madeupus exemplum")
        self.assertEqual(self.counts(self.check({"resources": [{"uffeID": n, "uffeVialID": 7, "uffeIsPublic": 1} for n in range(1, 5)] + ways[4:]})), {})

    def test_when_the_lab_last_updated_it_can_be_anything(self):
        for value, newest in ((20200101, "20200101"), ("2020\0-01-01", "2020 -01-01"), (None, None)):
            with self.subTest(value=value):
                load = self.receive({"resources": [{"uffeID": 1, "dateLastModified": value}]})
                self.assertEqual(load.report["newest"], newest)
        load = self.load({"uffeID": 1, "dateLastModified": 20200101})
        self.assertIn("older than the samples here", self.warnings({"uffeID": 1, "dateLastModified": 20190101})[0])

    def test_the_same_number_twice_stops_it(self):
        for between in (0, loading.ROWS_AT_ONCE):   # next to each other, and too far apart to be compared together
            with self.subTest(between=between):
                rows = [{"uffeID": 1}, *({"uffeID": 100 + n} for n in range(between)), {"uffeID": 1}]
                self.assertEqual(self.check({"resources": rows}).problem, "The table resources has the same number twice.")

    def test_discarded_during_the_check_stays_discarded(self):
        load = self.receive({"resources": [{"uffeID": 1}]})
        def at_the_last_moment(_):
            Load.move(load.pk, Load.OPEN, State.DISCARDED)

        with mock.patch.object(loading.transaction, "set_rollback", side_effect=at_the_last_moment):
            loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, bytes(load.content)), (State.DISCARDED, b""))

    def test_an_error_is_reported_without_its_details(self):
        load = self.receive({"resources": [{"uffeID": 1}]})
        with mock.patch.object(loading, "make_samples", side_effect=RuntimeError("inside")), self.assertLogs(loading.logger, "ERROR"):
            loading.check(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem), (State.FAILED, "The check stopped with an error."))
        self.assertEqual(list(all_rows("resources")), [])


class BringInTests(LoadingCase):
    def history(self, number, table="resources"):
        return [(u.kind, u.values) for u in Update.objects.filter(table=table, number=number).order_by("id")]

    def test_every_value_is_kept_as_it_is(self):
        row = {"uffeVialID": 34, "uffePlateID": "007", "eventDate": "2017-06-00", "latestDateCollected": "0000-00-00", "locality": "",
               "uffeLabNotes": "two\r\nlines\tand \u00e9 \u6797", "decimalLatitude": 29.653815, "decimalLongitude": -82.3,
               "coordinatePrecision": 0.0001, "minimumElevationInMeters": -3, "uffeIsPublic": 0, "uffeDaysUntilPublic": 0}
        self.load({"uffeID": 12, "county": None} | row, users=[{"id": 7, "userID": "ab", "userFullName": "Made Up", "password": "x"}],
                  uffePhotos=[{"uffePhotoID": 9, "photoFileName": "a.jpg"}])
        self.assertEqual({(table, kept.number): kept.values for table in TABLES for kept in all_rows(table)},
                         {("resources", 12): row, ("users", 7): {"userID": "ab", "userFullName": "Made Up"},
                          ("uffePhotos", 9): {"photoFileName": "a.jpg"}})

    def test_updated_gone_and_back(self):
        self.load({"uffeID": 1, "locality": "Here", "sex": None}, {"uffeID": 2})

        load = self.load({"uffeID": 1, "locality": "There", "sex": ""})
        self.assertEqual(self.counts(load), {"updated": 1, "gone": 1})
        one, two = Sample.objects.select_related("vial__event").order_by("id")
        self.assertEqual((one.vial.event.locality, one.gone_since), ("There", None))
        self.assertIsNotNone(two.gone_since)

        again = self.load({"uffeID": 1, "locality": "There", "sex": "", "county": "Alachua"})
        self.assertEqual(self.counts(again), {"updated": 1})   # gone is said once

        back = self.load({"uffeID": 1, "locality": "There", "sex": "", "county": "Alachua"}, {"uffeID": 2, "locality": "Found"})
        self.assertEqual(self.counts(back), {"back": 1})
        two = Sample.objects.select_related("vial__event").get(pk=2)
        self.assertEqual((two.gone_since, two.vial.event.locality), (None, "Found"))

        # That they were added is not written down: the first time that would be every row of the lab
        self.assertEqual(self.history(1), [("updated", {"locality": ["Here", "There"], "sex": [None, ""]}),
                                           ("updated", {"county": [None, "Alachua"]})])
        self.assertEqual(self.history(2), [("gone", {}), ("back", {"locality": [None, "Found"]})])

    def test_a_private_record_that_is_gone_stays_private(self):
        """The rest of its vial is public without it. That says nothing about this one."""
        reader = person("reader", SAMPLES_BROWSE)
        private, public = {"uffeID": 1, "uffeVialID": 7, "uffeIsPublic": 0}, {"uffeID": 2, "uffeVialID": 7}
        self.load(private, public)
        self.assertFalse(visible_samples(reader).exists())   # one private record makes the whole vial private
        self.load(public)
        self.assertEqual([sample.pk for sample in visible_samples(reader)], [2])

    def test_the_file_is_gone_afterwards(self):
        self.assertEqual(bytes(self.load({"uffeID": 1}).content), b"")

    def test_all_or_nothing(self):
        self.load({"uffeID": 1, "locality": "Here"}, {"uffeID": 2})
        load = self.check({"resources": [{"uffeID": 1, "locality": "There"}, {"uffeID": 3}]})
        Load.move(load.pk, [State.CHECKED], State.LOADING)
        with mock.patch.object(loading, "warnings_about", side_effect=RuntimeError("inside")), self.assertLogs(loading.logger, "ERROR"):
            loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem, bytes(load.content)), (State.FAILED, "Loading stopped with an error.", b""))
        self.assertEqual(list(Sample.objects.order_by("id").values_list("id", "vial__event__locality")), [(1, "Here"), (2, "")])
        self.assertEqual(rows_with("resources", [1, 3]), {1: Row(1, {"locality": "Here", "uffeIsPublic": 1, "uffeDaysUntilPublic": 0})})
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
        put_rows("resources", [Row(1, {"locality": "Here"})])
        Load.move(load.pk, [State.CHECKED], State.LOADING)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, self.counts(load)), (State.LOADED, {"updated": 1}))
        self.assertEqual(Event.objects.get().locality, "There")

    def test_more_rows_than_go_in_at_once(self):
        many = [{"uffeID": n} for n in range(1, loading.ROWS_AT_ONCE * 2 + 2)]
        self.assertEqual(self.counts(self.load(*many)), {"added": len(many)})
        self.assertEqual(self.counts(self.load(*many[:1])), {"gone": len(many) - 1})
        self.assertEqual(Sample.objects.filter(gone_since=None).count(), 1)


class ErrorReportTests(KeepsReports, LoadingCase):
    """An error in the work goes to Sentry (docs/sentry.md). What the lab wrote does not."""
    def test_nothing_of_a_sample_is_in_it(self):
        word = "terces"[::-1]   # not written out here: a report shows the lines of code around the error, and those are not private
        private = {name: f"{word} {name}" for name in ("locality", "recordedBy", "uffeLabNotes", "scientificName", "uffeProject")}
        tables = {"resources": [{"uffeID": 1, "uffeIsPublic": 0} | private]}
        self.start_reports()
        with self.assertLogs(loading.logger, "ERROR"):
            with mock.patch("beetlesgallery.lab.at_the_lab.Reader.collected", side_effect=lambda number, said: int(said["locality"])):
                self.check(tables)
            refused = partial(Project.objects.create, name=private["uffeProject"], notes=None)   # its text has the whole row in it
            with mock.patch.object(loading, "samples_here", side_effect=refused):
                self.check(tables)
        self.assertEqual([report["exception"]["values"][-1]["type"] for report in self.sent], ["ValueError", "IntegrityError"])
        for report in self.sent:
            self.assertNotIn(word, json.dumps(report))
            self.assertEqual({error["value"] for error in report["exception"]["values"]}, {"not sent"})
            self.assertEqual(report["logentry"]["message"], "Checking load %s stopped")
