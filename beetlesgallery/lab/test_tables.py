"""The tables of the lab's samples (docs/samples.md): their names, that they stand alone, and the columns that are ours."""
from datetime import date, datetime, timezone as dt_timezone
from unittest import mock

from django.apps import apps
from django.test import SimpleTestCase, TestCase

from beetlesgallery.beetles_app.management.commands.staging_prepare import LAB_PREFIX, empty_lab_tables
from beetlesgallery.lab.models import LONG_AGO, LabTable, Person, Sample, Taxon, days_of
from beetlesgallery.lab.testing import make_name, make_sample

# The lab's fields of a sample, as its database has them. A name that changes here no longer finds its column there.
FIELDS_AT_THE_LAB = """
uffeID uffeVialID uffePlateID uffeSlantID uffeFieldVial storageOrCultureMedium uffeIsPublic uffeDaysUntilPublic dataOwner
uffeLabNotes uffeProject basisOfRecord occurrenceID ownerInstitutionCode datasetID institutionCode collectionCode
scientificName taxonID verbatimScientificName identifiedBy identificationByID dateIdentified identificationReferences
identificationRemarks identificationQualifier typeStatus recordedBy recordedByID associatedCollectors eventDate
latestDateCollected verbatimEventDate substrate fieldNotes occurrenceRemarks associatedOccurrences associatedTaxa
dynamicProperties verbatimAttributes lifeStage sex individualCount samplingProtocol samplingEffort locationID country
stateProvince county locality decimalLatitude decimalLongitude geodeticDatum coordinateUncertaintyInMeters
coordinatePrecision locationRemarks verbatimCoordinates verbatimCoordinateSystem georeferencedBy georeferenceProtocol
georeferenceSources georeferenceVerificationStatus georeferenceRemarks minimumElevationInMeters maximumElevationInMeters
verbatimElevation previousIdentifications storageLocation modified recordEnteredBy enteredByUser editedByUser dateEntered
dateLastModified trapType trapLure trapSubstrate
""".split()


class TablesStandAloneTests(SimpleTestCase):
    """What keeps the samples off staging (test_lab_staging_guard.py) rests on these."""

    def test_the_names_of_the_tables(self):
        tables = [m._meta.db_table for m in apps.get_app_config("lab").get_models(include_auto_created=True)]
        self.assertTrue(tables)
        self.assertEqual([t for t in tables if not t.startswith(LAB_PREFIX)], [], "it would go to staging")
        others = [m._meta.db_table for m in apps.get_models(include_auto_created=True) if m._meta.app_label != "lab"]
        self.assertEqual([t for t in others if t.startswith(LAB_PREFIX)], [], "staging would lose these rows")

    def test_no_other_table_points_to_a_sample(self):
        for model in apps.get_models(include_auto_created=True):
            if model._meta.app_label != "lab":
                to = [f.name for f in model._meta.get_fields() if f.is_relation and not f.auto_created
                      and f.related_model and f.related_model._meta.app_label == "lab"]
                self.assertEqual(to, [], f"{model.__name__}: staging_prepare would stop with an error")

    def test_a_sample_has_every_field_of_the_lab_under_the_same_name(self):
        self.assertEqual(Sample.lab_fields(), FIELDS_AT_THE_LAB)
        self.assertEqual(len(FIELDS_AT_THE_LAB), 77)

    def test_every_table_knows_where_it_comes_from(self):
        for model in LabTable.__subclasses__():
            with self.subTest(table=model.__name__):
                self.assertTrue(model.LAB_TABLE)
                self.assertTrue(model._meta.get_field(model.LAB_KEY).unique)
                self.assertIn(model.LAB_KEY, model.lab_fields())

    def test_passwords_and_emails_have_no_place(self):
        self.assertEqual(Person.lab_fields(), ["number", "userID", "userFullName"])


class DayTests(SimpleTestCase):
    def test_the_days_a_date_of_the_lab_stands_for(self):
        cases = {
            "2017-06-14": (date(2017, 6, 14), date(2017, 6, 14)),
            "2017-06-00": (date(2017, 6, 1), date(2017, 6, 30)),
            "2016-02-00": (date(2016, 2, 1), date(2016, 2, 29)),
            "2017-00-00": (date(2017, 1, 1), date(2017, 12, 31)),
            "2017-00-14": (date(2017, 1, 1), date(2017, 12, 31)),   # a day without a month says nothing
            "2017-06-14 08:15:00": (date(2017, 6, 14), date(2017, 6, 14)),
            "0000-00-00": None, "0000-06-14": None, "2017-02-30": None, "2017-13-01": None, "June 2017": None,
            "": None, None: None,
        }
        for value, days in cases.items():
            with self.subTest(value=value):
                self.assertEqual(days_of(value), days)


class OurColumnsTests(TestCase):
    def collected(self, **dates):
        sample = make_sample(**dates)
        sample.refresh_from_db()
        return sample.collected_from, sample.collected_to

    def test_when_it_was_collected(self):
        june = (date(2017, 6, 1), date(2017, 6, 30))
        self.assertEqual(self.collected(eventDate="2017-06-00"), june)
        self.assertEqual(self.collected(eventDate="2017-06-01", latestDateCollected="2017-06-30"), june)
        self.assertEqual(self.collected(eventDate="2017-06-30", latestDateCollected="2017-06-01"), june)   # turned round
        self.assertEqual(self.collected(eventDate="2017-06-14", latestDateCollected="0000-00-00"), (date(2017, 6, 14),) * 2)
        self.assertEqual(self.collected(eventDate=None, latestDateCollected="2017-06-14"), (date(2017, 6, 14),) * 2)
        self.assertEqual(self.collected(eventDate="0000-00-00"), (None, None))

    def test_the_labs_values_stay_as_they_are(self):
        sample = make_sample(eventDate="2017-06-00", locality="", county=None, decimalLatitude=29.653815)
        sample.refresh_from_db()
        self.assertEqual((sample.eventDate, sample.locality, sample.county, sample.decimalLatitude),
                         ("2017-06-00", "", None, 29.653815))

    def test_the_name_in_the_species_list(self):
        name = make_name()
        self.assertEqual(make_sample(taxonID=name.taxonID).taxon, name)
        for number in (0, None, name.taxonID + 1):   # 0 is the lab's "no species"; the last one is not in the list
            with self.subTest(number=number):
                self.assertIsNone(make_sample(taxonID=number).taxon)

    def test_with_a_list_of_names_at_hand_nothing_is_asked(self):
        name = make_name()
        sample = Sample(uffeID=1, taxonID=name.taxonID)
        with self.assertNumQueries(0):
            sample.derive({name.taxonID: name.id})
        self.assertEqual(sample.taxon_id, name.id)

    def test_from_when_it_is_public(self):
        entered = "2026-03-01 10:00:00"
        cases = [
            ({"uffeIsPublic": 1}, LONG_AGO),
            ({"uffeIsPublic": 1, "uffeDaysUntilPublic": 30, "dateEntered": entered}, date(2026, 3, 31)),
            ({"uffeIsPublic": 1, "uffeDaysUntilPublic": 30}, None),   # entered on an unknown day: stays private
            ({"uffeIsPublic": 1, "uffeDaysUntilPublic": 30, "dateEntered": "0000-00-00 00:00:00"}, None),
            ({"uffeIsPublic": 1, "uffeDaysUntilPublic": 2000000000, "dateEntered": entered}, None),
            ({"uffeIsPublic": 0}, None),
            ({"uffeIsPublic": 0, "uffeDaysUntilPublic": 30, "dateEntered": entered}, None),
        ]
        for fields, day in cases:
            with self.subTest(**fields):
                self.assertEqual(make_sample(**fields).public_from, day)


class StagingTests(TestCase):
    def test_staging_can_empty_the_real_tables(self):
        make_sample(taxonID=make_name().taxonID)
        self.assertEqual(empty_lab_tables(), 2)
        self.assertEqual((Sample.objects.count(), Taxon.objects.count()), (0, 0))
        self.assertEqual(empty_lab_tables(), 0)


class WaitingTests(TestCase):
    def test_the_waiting_ends_by_itself(self):
        """Nothing has to be updated on the day: visible_samples compares with today."""
        from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE
        from beetlesgallery.lab.testing import person
        from beetlesgallery.lab.visible import visible_samples
        make_sample(uffeIsPublic=1, uffeDaysUntilPublic=30, dateEntered="2026-03-01 10:00:00")
        reader = person("reader", SAMPLES_BROWSE)
        for day, seen in ((30, 0), (31, 1)):
            now = datetime(2026, 3, day, 12, tzinfo=dt_timezone.utc)
            with self.subTest(day=day), mock.patch("django.utils.timezone.now", return_value=now):
                self.assertEqual(visible_samples(reader).count(), seen)
