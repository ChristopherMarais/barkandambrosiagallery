"""What the lab's records become here (at_the_lab.py, and make_samples in loading.py). All of it is made up."""
from datetime import date

from beetlesgallery.lab.at_the_lab import FIELDS, LOOKED_AT, NO_PLACE, NUMBERS, ONLY_THERE, SAME, lab_values
from beetlesgallery.lab.models import LONG_AGO, Event, Identification, Project, Sample, Vial
from beetlesgallery.lab.rows import all_rows, rows_with
from beetlesgallery.lab.test_loading import LoadingCase


class AtTheLabCase(LoadingCase):
    def samples(self, *records, **tables):
        """Load these records of the lab; the samples they became, in the order of their numbers."""
        self.report = self.load(*({"uffeID": n} | record for n, record in enumerate(records, 1)), **tables).report
        return list(Sample.objects.select_related("vial__event", "vial__project").order_by("id"))

    def odd(self):
        return self.report["odd"]["first"]


class EveryFieldTests(AtTheLabCase):
    # One value for each field that needs a closer look; the others get their own label as a text
    ROW = {"uffeID": 12, "uffeVialID": 34, "uffeIsPublic": 1, "uffeDaysUntilPublic": 0, "uffeProject": "Old Mill",
           "eventDate": "2017-06-00", "latestDateCollected": "2017-07-14", "recordedBy": "Made Up", "recordedByID": "MU",
           "identifiedBy": "Some Body", "identificationByID": "SB", "dateIdentified": "2018-00-00", "recordEnteredBy": "Any One",
           "enteredByUser": "AO", "dateEntered": "2018-02-03 10:11:12", "scientificName": "Madeupus exemplum Nobody, 1900", "taxonID": 5,
           "basisOfRecord": "preservedSpecimen", "occurrenceID": "UFIFAS:UFFE:12", "decimalLatitude": 29.653815,
           "decimalLongitude": -82.3, "minimumElevationInMeters": -3, "maximumElevationInMeters": 12, "individualCount": "7",
           "editedByUser": "AO", "modified": "2019-01-02 03:04:05", "dateLastModified": "2019-01-02 03:04:05",
           "geodeticDatum": "WGS84", "coordinateUncertaintyInMeters": 30}

    def test_nothing_is_lost(self):
        row = {field: f"{label} \u00e9\u6797" for field, label in FIELDS.items()} | self.ROW
        sample = self.samples(row, taxa=[{"taxonID": 5}])[0]
        back = lab_values(sample)
        self.assertEqual({field: back[field] for field in SAME.values()},
                         {field: int(row[field]) if field == "individualCount" else row[field] for field in SAME.values()})
        same = LOOKED_AT - {"dateEntered", "basisOfRecord", "taxonID", "recordedByID", "identificationByID", "enteredByUser"}
        self.assertEqual({field: back[field] for field in same}, {field: row[field] for field in same})
        self.assertEqual((back["dateEntered"], back["basisOfRecord"]), ("2018-02-03", "PreservedSpecimen"))
        # What has no place in the tables is still in the lab's own row, and is said
        self.assertEqual(rows_with("resources", [12])[12].values, {field: value for field, value in row.items() if field != "uffeID"})
        self.assertEqual(dict(self.report["no_place"]), {FIELDS[field]: 1 for field in NO_PLACE})
        self.assertEqual(self.odd(), [])

    def test_every_field_is_thought_of(self):
        self.assertEqual(set(SAME.values()) | LOOKED_AT | ONLY_THERE | NO_PLACE, set(FIELDS))
        self.assertEqual(len(FIELDS), 77)
        self.assertEqual(NUMBERS, {"decimalLatitude", "decimalLongitude", "coordinateUncertaintyInMeters", "minimumElevationInMeters",
                                   "maximumElevationInMeters", "individualCount"})

    def test_a_record_with_nothing_in_it(self):
        sample = self.samples({"locality": "", "county": None, "recordedBy": "not recorded", "country": "Unknown", "taxonID": 0,
                               "eventDate": "0000-00-00", "occurrenceRemarks": "unknown"})[0]
        event = sample.vial.event
        self.assertEqual((event.locality, event.county, event.recordedBy, event.country, event.eventDate, event.first_day),
                         ("", "", "", "", "", None))
        self.assertEqual((sample.current, sample.vial.number, sample.vial.project), (None, None, None))
        self.assertEqual(sample.occurrenceRemarks, "unknown")   # in a remark it is a remark


class DateTests(AtTheLabCase):
    def test_the_day_of_collecting(self):
        cases = {   # the lab's two fields: what it is here, and whether somebody should look at it
            ("2017-06-14", None): ("2017-06-14", False), ("2017-06-00", None): ("2017-06", False), ("2017-00-00", None): ("2017", False),
            ("2017-00-14", None): ("2017", False), ("2017-06-14", "0000-00-00"): ("2017-06-14", False),
            ("2017-06-14", "2017-06-14"): ("2017-06-14", False), ("2017-06-14", "2017-07-00"): ("2017-06-14/2017-07", False),
            ("2017-06-14", "2017-06-01"): ("2017-06-01/2017-06-14", True), (None, "2017-06-14"): ("2017-06-14", True),
            ("2017-02-30", None): ("", True), ("0000-06-14", None): ("", True), ("June 2017", "2017-06-14"): ("2017-06-14", True),
            ("2917-06-14", None): ("2917-06-14", True),
        }
        samples = self.samples(*({"eventDate": first, "latestDateCollected": last} for first, last in cases))
        odd = {number for number, _, _ in self.odd()}
        for sample, (value, (when, look)) in zip(samples, cases.items(), strict=True):
            with self.subTest(value=value):
                self.assertEqual((sample.vial.event.eventDate, sample.pk in odd), (when, look))
        self.assertEqual((samples[7].vial.event.first_day, samples[7].vial.event.last_day), (date(2017, 6, 1), date(2017, 6, 14)))

    def test_what_is_wrong_is_said_in_words(self):
        self.samples({"eventDate": "2017-06-14", "latestDateCollected": "2017-06-01"}, {"dateIdentified": "2017-13-01"},
                     {"eventDate": "2017-06-14 22:30:00"}, {"eventDate": "2017-06-14 00:00:00", "dateEntered": "2018-02-03 10:11:12"},
                     {"dateIdentified": "x" * 1000})
        self.assertEqual(self.odd(), [[1, "Collected until", "2017-06-01 is before 2017-06-14, so the two are turned round"],
                                      [2, "Identified on", "2017-13-01 is not a date, so it is left out"],
                                      [3, "Collected on", "2017-06-14 22:30:00: only the day is kept"],
                                      [5, "Identified on", "x" * 300 + "..."]])


class PublicTests(AtTheLabCase):
    def test_from_which_day_a_sample_is_public(self):
        """Both must hold: it is marked public, and the waiting is over. When that cannot be said, it is private."""
        cases = [
            ({"uffeIsPublic": 1}, LONG_AGO), ({"uffeIsPublic": 0}, None), ({"uffeIsPublic": None}, None), ({"uffeIsPublic": 2}, None),
            ({"uffeDaysUntilPublic": 30, "dateEntered": "2026-03-01 10:00:00"}, date(2026, 3, 31)),
            ({"uffeDaysUntilPublic": 30, "dateEntered": "0000-00-00 00:00:00"}, None), ({"uffeDaysUntilPublic": 30}, None),
            ({"uffeDaysUntilPublic": 9 ** 9, "dateEntered": "2026-03-01 10:00:00"}, None),
            ({"uffeIsPublic": 0, "uffeDaysUntilPublic": 30, "dateEntered": "2016-03-01 10:00:00"}, None),
            ({"uffeDaysUntilPublic": "a month", "dateEntered": "2016-03-01 10:00:00"}, None), ({"uffeIsPublic": "yes"}, None),
        ]
        for sample, (fields, day) in zip(self.samples(*(fields for fields, _ in cases)), cases, strict=True):
            with self.subTest(fields=fields):
                self.assertEqual(sample.vial.public_from, day)
        self.assertEqual(self.report["no_place"], [["Days until it is public (not marked public, so it stays private)", 1]])
        self.assertEqual({(number, field) for number, field, _ in self.odd()}, {(n, "Public") for n in (4, 6, 7, 8, 10, 11)})

    def test_one_private_record_makes_the_whole_vial_private(self):
        one, two = self.samples({"uffeVialID": 7}, {"uffeVialID": 7, "uffeIsPublic": 0})
        self.assertEqual((one.vial, one.vial.public_from), (two.vial, None))
        self.assertEqual(self.report["disagree"]["first"], [[7, ["Public"]]])


class PeopleAndNamesTests(AtTheLabCase):
    USERS = [{"id": 1, "userID": "MU", "userFullName": "Made Up"}, {"id": 2, "userID": "SB", "userFullName": "Some Body"},
             {"id": 3, "userID": "SB", "userFullName": "Same Bird"}, {"id": 4, "userID": "NN"}]

    def test_people_have_names(self):
        samples = self.samples({"recordedBy": "Any One", "recordedByID": "MU"}, {"recordedByID": "mu"}, {"recordedByID": "SB"},
                               {"recordedByID": "NN"}, {"identificationByID": "MU", "enteredByUser": "MU"}, users=self.USERS)
        self.assertEqual([sample.vial.event.recordedBy for sample in samples],
                         ["Any One", "Made Up", "Same Bird or Some Body", "NN", ""])
        self.assertEqual((samples[4].current.identifiedBy, samples[4].entered_by), ("Made Up", "Made Up"))

    def test_a_record_without_a_name_gets_it_from_the_labs_list(self):
        names = [{"taxonID": 5, "scientificName": "Madeupus exemplum  Nobody, 1900"}]
        given, by_number, neither = self.samples({"taxonID": 5, "scientificName": "Madeupus exemplum"}, {"taxonID": 5}, {"taxonID": 6}, taxa=names)
        self.assertEqual((given.current.scientificName, by_number.current.scientificName, neither.current),
                         ("Madeupus exemplum", "Madeupus exemplum Nobody, 1900", None))
        self.assertEqual(self.odd(), [[3, "Number in the lab's species list", "6 is not in that list"]])


class OneWayOfWritingTests(AtTheLabCase):
    def test_capitals_and_spaces_follow_the_most_common_way(self):
        ways = ["Old Mill Forest", "Old Mill Forest", "Old Mill forest", " old  mill forest", "OldMill Forest", "Old Mill"]
        samples = self.samples(*({"locality": way, "uffeLabNotes": way} for way in ways))
        self.assertEqual([sample.vial.event.locality for sample in samples], ["Old Mill Forest"] * 5 + ["Old Mill"])
        self.assertEqual([sample.vial.labNotes for sample in samples], [way.strip() for way in ways])   # notes stay as they are
        self.assertEqual([row.values["locality"] for row in all_rows("resources")], ways)

    def test_sexes_and_states(self):
        """What people type here is written like this too. What we cannot read stays as it is."""
        samples = self.samples({"sex": "1 male & 2 females", "country": "USA", "stateProvince": "FL"}, {"sex": "2 f, 1 m?", "country": "Australia", "stateProvince": "Qld."},
                               {"sex": "M", "stateProvince": "FL"}, {"sex": "worker", "country": "Atlantis", "stateProvince": "FL"})
        self.assertEqual([(sample.sex, sample.vial.event.stateProvince) for sample in samples],
                         [("2 f, 1 m", "Florida"), ("2 f, 1 m?", "Queensland"), ("m", "FL"), ("worker", "FL")])

    def test_a_space_between_two_digits_says_something(self):
        ways = ["Plot 1 1", "Plot 1 1", "Plot 1  1", "plot 11", "Plot 11", "Plot 11", "Road 7, 2 km", "Road 7, 2 km", "road7,2km"]
        samples = self.samples(*({"locality": way} for way in ways))
        self.assertEqual([sample.vial.event.locality for sample in samples], ["Plot 1 1"] * 3 + ["Plot 11"] * 3 + ["Road 7, 2 km"] * 3)

    def test_no_project(self):
        samples = self.samples(*[{"uffeProject": said} for said in ("", "  ", "Not Recorded", "unknown", None)], projects=[
            {"projectID": 3, "projectName": "not recorded"}, {"projectID": 4, "projectName": " "}])
        self.assertEqual({sample.vial.project for sample in samples}, {None})
        self.assertFalse(Project.objects.exists())

    def test_a_project_that_the_database_takes_for_the_same(self):
        """Python and PostgreSQL do not make small letters in the same way."""
        for one, other in (("Istanbul", "\u0130stanbul"), ("Strasse", "Stra\u00dfe"), ("\u039f\u0394\u039f\u03a3", "\u03bf\u03b4\u03bf\u03c2")):
            with self.subTest(one=one):
                samples = self.samples({"uffeProject": one}, {"uffeProject": one}, {"uffeProject": other})
                self.assertEqual({sample.vial.project.name for sample in samples}, {one})
                number = Project.objects.get().pk
                self.samples({"uffeProject": other})   # and it stays the same project when only the way of writing is new
                self.assertEqual((Project.objects.get().pk, Project.objects.get().name), (number, other))

    def test_the_labs_own_lists_know_best(self):
        samples = self.samples(
            *[{"uffeProject": "old mill", "samplingProtocol": "by Hand", "country": "atlantis"}] * 3,
            {"uffeProject": "Old Mill"}, {"uffeProject": "Not in the list"}, {"uffeProject": "not in the List"}, {"uffeProject": "not recorded"},
            projects=[{"projectID": 3, "projectName": "Old Mill", "projectContributors": "Made Up", "projectNotes": "a note"},
                      {"projectID": 4, "projectName": "OLD MILL"}, {"projectID": 5, "projectName": "Nobody uses it"}, {"projectID": 6}],
            samplingProtocols=[{"protocolID": 1, "samplingProtocol": "By hand"}], countries=[{"countryID": 1, "countryName": "Atlantis"}])
        self.assertEqual([str(sample.vial.project) for sample in samples], ["Old Mill"] * 4 + ["Not in the list"] * 2 + ["None"])
        self.assertEqual({(s.vial.event.samplingProtocol, s.vial.event.country) for s in samples[:3]}, {("By hand", "Atlantis")})
        self.assertEqual(list(Project.objects.order_by("name").values_list("name", "people", "notes")),
                         [("Nobody uses it", "", ""), ("Not in the list", "", ""), ("Old Mill", "Made Up", "a note")])


class WrongLettersTests(AtTheLabCase):
    """Some program at the lab took the letters of another one for others: "MÃ¼ller" is Müller."""
    def test_they_are_right_here(self):
        ways = {"MÃ¼ller Ridge": "Müller Ridge", "MÃƒÂ¼ller Ridge": "Müller Ridge",   # that one went wrong twice
                "Ã…rhus": "Århus", "CittÃ\u00a0": "Città", "CittÃ\u00a0 Alta": "Città Alta",   # what looks like a space is a part of the letter
                "SÃO PAULO": "SÃO PAULO", "Château": "Château", "Âge": "Âge", "Plain Hill": "Plain Hill", "\u6797": "\u6797"}   # these are meant
        samples = self.samples(*({"locality": way, "uffeLabNotes": f"near {way}", "occurrenceRemarks": way} for way in ways))
        self.assertEqual([(sample.vial.event.locality, sample.vial.labNotes, sample.occurrenceRemarks) for sample in samples],
                         [(right, f"near {right}", right) for right in ways.values()])
        self.assertEqual([row.values["locality"] for row in all_rows("resources")], [*ways])   # the lab's own row stays as it is

    def test_what_belongs_together_stays_together(self):
        """A project, a person and a name are found by the way they are written."""
        one, two, three = self.samples(
            {"uffeProject": "MÃ¼ller survey", "recordedByID": "MÃ¼"}, {"uffeProject": "mÃ¼ller Survey", "identificationByID": "mÃ¼", "taxonID": 5},
            {"uffeProject": "Côte dâ€™Or"}, {"uffeProject": "GÃ¶ta"}, {"uffeProject": "Göta"},
            projects=[{"projectID": 3, "projectName": "MÃ¼ller survey", "projectContributors": "MÃ¼ller, Max"}],
            users=[{"id": 1, "userID": "MÃ¼", "userFullName": "MÃ¼ller, Max"}], taxa=[{"taxonID": 5, "scientificName": "Fictus mÃ¼lleri"}])[:3]
        self.assertEqual({one.vial.project, two.vial.project}, {Project.objects.get(name="Müller survey", people="Müller, Max")})
        self.assertEqual((one.vial.event.recordedBy, two.current.identifiedBy, two.current.scientificName), ("Müller, Max", "Müller, Max", "Fictus mülleri"))
        self.assertEqual(three.vial.project.name, "Côte dâ€™Or")   # half of it is right, so nobody can say what is meant
        self.assertEqual(Project.objects.get(name="Göta").vials.count(), 2)


class NumbersThatCannotBeTests(AtTheLabCase):
    def test_places_that_are_not_on_earth(self):
        samples = self.samples({"decimalLatitude": 103.7, "decimalLongitude": 30.2}, {"decimalLatitude": 10}, {"decimalLongitude": 10},
                               {"decimalLatitude": -90, "decimalLongitude": 180}, {"decimalLatitude": "north", "decimalLongitude": 10})
        self.assertEqual([(s.vial.event.decimalLatitude, s.vial.event.decimalLongitude) for s in samples],
                         [(None, None)] * 3 + [(-90, 180), (None, None)])
        self.assertEqual({number for number, _, _ in self.odd()}, {1, 2, 3, 5})
        self.assertIn([1, "Latitude", "103.7, 30.2 is not a place on Earth, so it is left out"], self.odd())

    def test_other_numbers(self):
        values = {"7": 7, "0": 0, "7.0": 7, 7: 7, "about 7": None, "-7": None, "7.5": None, "9" * 400: None, "inf": None, "": None}
        samples = self.samples(*({"individualCount": value} for value in values))
        self.assertEqual([sample.individualCount for sample in samples], list(values.values()))
        self.assertEqual({number for number, _, _ in self.odd()}, {5, 6, 7, 8, 9})

    def test_a_vial_number_that_cannot_be(self):
        samples = self.samples(*({"uffeVialID": value} for value in ("12a", 0, -1, 3_000_000_000, 1.5, 7)))
        self.assertEqual([sample.vial.number for sample in samples], [None] * 5 + [7])
        self.assertEqual(Vial.objects.count(), 6)
        self.assertEqual({(number, field) for number, field, _ in self.odd()}, {(n, "Vial number") for n in range(1, 6)})

    def test_a_permanent_id_or_a_kind_of_record_that_is_not_the_usual(self):
        self.samples({"occurrenceID": "UFIFAS:UFFE:2", "basisOfRecord": "HumanObservation"})
        self.assertEqual({field for _, field, _ in self.odd()}, {"Permanent ID", "Kind of record"})


class VialTests(AtTheLabCase):
    def test_the_beetles_of_a_vial(self):
        one, other, two, pin, another_pin = self.samples(
            {"uffeVialID": 7, "sex": "1 f", "locality": "Here"}, {"uffeVialID": 8}, {"uffeVialID": 7, "sex": "2 m", "locality": "Here"}, {}, {})
        self.assertEqual((one.vial, one.sex, two.sex, one.vial.number), (two.vial, "1 f", "2 m", 7))
        self.assertEqual(len({one.vial_id, other.vial_id, pin.vial_id, another_pin.vial_id}), 4)
        self.assertEqual(pin.vial.number, None)

    def test_records_of_a_vial_that_do_not_agree(self):
        one, _, _ = self.samples({"uffeVialID": 7, "county": "", "country": "Here"}, {"uffeVialID": 7, "county": "Alachua", "country": "There"},
                                 {"uffeVialID": 7, "county": "alachua", "country": "Here"})
        self.assertEqual((one.vial.event.county, one.vial.event.country), ("Alachua", "Here"))   # what is filled in, and the first
        self.assertEqual(self.report["disagree"], {"count": 1, "first": [[7, ["Country"]]]})

    def test_a_record_that_is_gone_has_no_say_about_its_vial(self):
        self.samples({"uffeVialID": 7, "county": "Alachua", "uffeIsPublic": 0}, {"uffeVialID": 7})
        self.load({"uffeID": 2, "uffeVialID": 7})
        gone, there = Sample.objects.select_related("vial__event").order_by("id")
        self.assertEqual((gone.vial, bool(gone.gone_since), there.gone_since), (there.vial, True, None))
        self.assertEqual((there.vial.event.county, there.vial.public_from), ("", LONG_AGO))
        self.load({"uffeID": 3})
        self.assertEqual(Vial.objects.get(number=7).samples.count(), 2)   # also when all of it is gone, it is still here


class EventTests(AtTheLabCase):
    KNOWN = {"locality": "Here", "recordedBy": "Made Up", "eventDate": "2017-06-14"}

    def test_vials_from_the_same_event_share_it(self):
        samples = self.samples(self.KNOWN | {"uffeVialID": 1}, self.KNOWN | {"uffeVialID": 2, "associatedTaxa": "Pinus"}, self.KNOWN,
                               self.KNOWN | {"uffeVialID": 3, "trapLure": "ethanol"})
        self.assertEqual([sample.vial.event_id for sample in samples], [1, 1, 1, 4])

    def test_not_when_it_is_not_known_where_or_when_or_by_whom(self):
        for field, value in (("locality", "unknown"), ("recordedBy", None), ("eventDate", "2017-06-00"), ("eventDate", None)):
            with self.subTest(field=field, value=value):
                one, two = self.samples(*[self.KNOWN | {field: value}] * 2)
                self.assertNotEqual(one.vial.event_id, two.vial.event_id)
        one, two = self.samples(*[self.KNOWN | {"latestDateCollected": "2017-07-00"}] * 2)
        self.assertNotEqual(one.vial.event_id, two.vial.event_id)


class TheSameNumbersTests(AtTheLabCase):
    def test_numbers_stay_from_one_load_to_the_next(self):
        known = EventTests.KNOWN
        rows = [known | {"uffeVialID": 9, "uffeProject": "Old Mill"}, known | {"uffeVialID": 5}, {"uffeVialID": 5}, {}]
        self.samples(*rows, projects=[{"projectID": 1, "projectName": "Older"}])

        def numbers():
            return [list(model.objects.order_by("id").values_list("id", flat=True)) for model in (Event, Vial, Sample, Identification, Project)]

        before = numbers()
        self.assertEqual(before[:4], [[2, 4], [1, 2, 4], [1, 2, 3, 4], []])
        self.samples(*rows[:3], rows[3] | {"county": "New"}, projects=[{"projectID": 1, "projectName": "OLDER", "projectNotes": "new"}])
        self.assertEqual(numbers(), before)
        self.assertEqual(Project.objects.get(name="OLDER").notes, "new")
