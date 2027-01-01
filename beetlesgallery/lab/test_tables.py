"""The tables of the lab's samples (docs/samples.md): their names, that they stand alone, and what the database guards."""
from datetime import date, datetime, timezone as dt_timezone
from unittest import mock

from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, TestCase

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.management.commands.staging_prepare import LAB_PREFIX, empty_lab_tables
from beetlesgallery.lab.models import Event, Identification, Project, Sample, Vial, days_in
from beetlesgallery.lab.testing import make_sample, make_species, person
from beetlesgallery.lab.visible import visible_samples, with_everything

# https://dwc.tdwg.org/terms/ (December 2026): the terms for a record, occurrence, material, event, place and identification
DARWIN_CORE = set("""
type modified language license rightsHolder accessRights bibliographicCitation references institutionID collectionID datasetID
institutionCode collectionCode datasetName ownerInstitutionCode basisOfRecord informationWithheld dataGeneralizations
dynamicProperties occurrenceID catalogNumber recordNumber recordedBy recordedByID individualCount organismQuantity
organismQuantityType sex lifeStage reproductiveCondition caste behavior vitality establishmentMeans degreeOfEstablishment
pathway georeferenceVerificationStatus occurrenceStatus associatedMedia associatedOccurrences associatedReferences
associatedTaxa otherCatalogNumbers occurrenceRemarks materialEntityID preparations disposition verbatimLabel
associatedSequences materialEntityRemarks eventID parentEventID eventType fieldNumber eventDate eventTime startDayOfYear
endDayOfYear year month day verbatimEventDate habitat samplingProtocol sampleSizeValue sampleSizeUnit samplingEffort
fieldNotes eventRemarks locationID higherGeographyID higherGeography continent waterBody islandGroup island country
countryCode stateProvince county municipality locality verbatimLocality minimumElevationInMeters maximumElevationInMeters
verbatimElevation verticalDatum minimumDepthInMeters maximumDepthInMeters verbatimDepth minimumDistanceAboveSurfaceInMeters
maximumDistanceAboveSurfaceInMeters locationAccordingTo locationRemarks decimalLatitude decimalLongitude geodeticDatum
coordinateUncertaintyInMeters coordinatePrecision pointRadiusSpatialFit verbatimCoordinates verbatimLatitude
verbatimLongitude verbatimCoordinateSystem verbatimSRS footprintWKT footprintSRS footprintSpatialFit georeferencedBy
georeferencedDate georeferenceProtocol georeferenceSources georeferenceRemarks identificationID verbatimIdentification
identificationQualifier typeStatus identifiedBy identifiedByID dateIdentified identificationReferences
identificationVerificationStatus identificationRemarks taxonID scientificName
""".split())
THE_LABS_OWN = {"associatedCollectors", "trapType", "trapLure", "trapSubstrate", "storageLocation", "labNotes"}


class TablesStandAloneTests(SimpleTestCase):
    """What keeps the samples off staging (test_lab_staging_guard.py) rests on the first two."""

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

    def test_the_fields_have_the_names_of_darwin_core(self):
        for model in (Event, Vial, Sample, Identification):
            fields = {field.name for field in model._meta.concrete_fields if not field.name.islower()}
            self.assertEqual(fields - DARWIN_CORE - THE_LABS_OWN, set(), model.__name__)


class DayTests(SimpleTestCase):
    def test_the_days_in_a_date(self):
        cases = {
            "2017-06-14": (date(2017, 6, 14), date(2017, 6, 14)),
            "2017-06": (date(2017, 6, 1), date(2017, 6, 30)),
            "2016-02": (date(2016, 2, 1), date(2016, 2, 29)),
            "2017": (date(2017, 1, 1), date(2017, 12, 31)),
            "2017-06-14/2017-07": (date(2017, 6, 14), date(2017, 7, 31)),
            "2017/2018-02-03": (date(2017, 1, 1), date(2018, 2, 3)),
            "2017-07/2017-06": None, "2017-06-00": None, "0000-00-00": None, "2017-02-30": None, "2017-13": None,
            "June 2017": None, "2017-6-1": None, "2017-06-14 ": None, "": None,
        }
        for value, days in cases.items():
            with self.subTest(value=value):
                self.assertEqual(days_in(value), days)

    def test_an_event_knows_its_days(self):
        event = Event(eventDate="2017-06-14/2017-07")
        event.derive()
        self.assertEqual((event.first_day, event.last_day), (date(2017, 6, 14), date(2017, 7, 31)))


class WhatTheDatabaseGuardsTests(TestCase):
    def refused(self, make):
        with self.assertRaises(IntegrityError), transaction.atomic():
            make()

    def test_a_vial_number_is_used_once(self):
        vial = make_sample(vial=12).vial
        self.refused(lambda: Vial.objects.create(number=12, event=vial.event))
        Vial.objects.create(event=vial.event)   # pins and slides have none
        Vial.objects.create(event=vial.event)

    def test_one_identification_counts(self):
        sample = make_sample(species="Madeupus primus")
        self.refused(lambda: sample.identifications.create(scientificName="Madeupus alter"))
        sample.identifications.create(scientificName="Madeupus alter", is_current=False)

    def test_a_place_is_on_earth_and_has_both_coordinates(self):
        for latitude, longitude in ((90.1, 0), (0, -180.1), (10, None), (None, 10)):
            self.refused(lambda: Event.objects.create(decimalLatitude=latitude, decimalLongitude=longitude))
        Event.objects.create(decimalLatitude=-90, decimalLongitude=180)

    def test_a_project_is_there_once_however_it_is_written(self):
        Project.objects.create(name="Old Mill")
        self.refused(lambda: Project.objects.create(name="old mill"))


class IndexTests(TestCase):
    def test_only_where_a_page_is_faster_with_it(self):
        """
        Django makes one for every link to another table by itself, and a second one when that is a text. Each takes room, and every load
        makes it again. Those of what is there only once are left out here, and so is the history: that has the ones of its library.
        """
        with connection.cursor() as cursor:
            cursor.execute(r"SELECT tablename, substring(indexdef FROM '\(.*') FROM pg_indexes WHERE tablename LIKE 'lab\_%' "
                           r"AND tablename <> 'lab_historicalname' AND indexdef NOT LIKE 'CREATE UNIQUE%' ORDER BY 1, 2")
            self.assertEqual(cursor.fetchall(), [
                ("lab_identification", "(name_id)"),
                ("lab_identification", "(sample_id)"),
                ("lab_identification", "(taxon_id)"),
                ("lab_name", "(upper(name))"),   # what somebody types, whatever its capitals
                ("lab_sample", "(vial_id)"),
                ("lab_storagenumbers", "(int4range(first, last, '[]'::text))"),   # so the database sees to it that no number is in two places
                ("lab_update", '("table", number)'),
                ("lab_vial", "(event_id)"),
                ("lab_vial", "(public_from)"),   # for who sees only the public samples: they are few
            ])

    def test_the_identifications_of_a_sample(self):
        """The one that counts is there only once, and that takes an index of its own. The database takes the one that it likes best."""
        one, *_ = [make_sample(scientificName="Madeupus primus") for _ in range(100)]   # in an empty table each index is as good as another
        now = with_everything(visible_samples(person("reader", SAMPLES_BROWSE, SAMPLES_PRIVATE))).filter(pk=one.pk)
        before = Identification.objects.filter(sample__in=[one.pk], is_current=False)
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE lab_identification")
            cursor.execute("SET LOCAL enable_seqscan = off")   # so few are still quicker to read without any index
        for asked in (now, before):
            self.assertRegex(asked.explain(), "Index Scan using lab_identification_(sample|that_counts)")

    def test_the_links_to_what_undo_takes_out(self):
        """
        When a row goes, the database looks in each table that has a link to it whether something still points there. Without an index with all
        rows it reads the whole table, for each row that goes: for all samples of a large table that takes minutes (undoing.py).
        """
        with connection.cursor() as cursor:
            cursor.execute("SELECT conrelid::regclass::text, attname::text, EXISTS (SELECT FROM pg_index WHERE indrelid = conrelid AND indkey[0] = conkey[1] AND indpred IS NULL) "
                           "FROM pg_constraint JOIN pg_attribute ON attrelid = conrelid AND attnum = conkey[1] "
                           "WHERE contype = 'f' AND confrelid = ANY(%s::regclass[]) ORDER BY 1", [[model._meta.db_table for model in (Sample, Vial, Event)]])
            self.assertEqual(cursor.fetchall(), [("lab_identification", "sample_id", True), ("lab_sample", "vial_id", True), ("lab_vial", "event_id", True)])


class SpeciesListTests(TestCase):
    def test_the_name_survives_when_the_species_list_is_made_again(self):
        sample, species = make_sample(species="Madeupus primus"), make_species("Madeupus primus")
        species.delete()
        said = Identification.objects.select_related("taxon").get(sample=sample)
        self.assertEqual((said.taxon, said.scientificName), (None, "Madeupus primus"))
        make_species("Madeupus primus")
        self.assertEqual(Identification.objects.get(sample=sample).taxon.scientific_name, "Madeupus primus")


class StagingTests(TestCase):
    def test_staging_can_empty_the_real_tables(self):
        make_sample(species="Madeupus primus", project="Old Mill")
        self.assertEqual(empty_lab_tables(), 5)
        self.assertFalse(Sample.objects.exists() or Event.objects.exists() or Project.objects.exists())
        self.assertEqual(empty_lab_tables(), 0)


class WaitingTests(TestCase):
    def test_the_waiting_ends_by_itself(self):
        """Nothing has to be updated on the day: visible_samples compares with today."""
        sample, reader = make_sample(public_from=date(2026, 3, 31)), person("reader", SAMPLES_BROWSE)
        for day, seen in ((30, 0), (31, 1)):
            now = datetime(2026, 3, day, 12, tzinfo=dt_timezone.utc)
            with self.subTest(day=day), mock.patch("django.utils.timezone.now", return_value=now):
                self.assertEqual((visible_samples(reader).count(), sample.vial.is_public), (seen, bool(seen)))
