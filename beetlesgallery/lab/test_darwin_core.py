"""The samples as a Darwin Core Archive (darwin_core.py): what is in each column, which samples, and who may take it."""
import io
import json
import zipfile
from datetime import date, timedelta
from importlib import resources
from xml.etree import ElementTree

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_LOAD, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase
from beetlesgallery.lab.darwin_core import (IDENTIFICATION, OCCURRENCE, SEXES, STAGES, _country_codes, _time_zones, country_code, degrees_away,
                                            everybody, full_state, how_many_of_each, in_standard_words, share, tidy_sex, ways_to_share, when_parts, with_a_sex,
                                            write_archive)
from beetlesgallery.lab.test_tables import DARWIN_CORE
from beetlesgallery.lab.testing import make_sample, make_species, person
from beetlesgallery.lab.visible import public_samples, visible_samples

# The terms of https://dwc.tdwg.org/terms/ for a name, which the tables have no fields for
OF_A_NAME = set("""kingdom phylum class order family subfamily tribe subtribe genus specificEpithet infraspecificEpithet
scientificNameAuthorship taxonRank nomenclaturalCode taxonID""".split())
TEXT = "{http://rs.tdwg.org/dwc/text/}"


def read(data):
    """The archive's two files as lists of {column: value}, split the way meta.xml says, and its two XML files."""
    archive = zipfile.ZipFile(io.BytesIO(data))
    found = {"names": sorted(archive.namelist()), "eml.xml": archive.read("eml.xml").decode(),
             "meta.xml": archive.read("meta.xml").decode()}
    for name in ("occurrence", "identification"):
        lines = archive.read(f"{name}.txt").decode("utf-8").split("\n")
        assert lines.pop() == "", "the last line ends too"
        header = lines[0].split("\t")
        rows = [line.split("\t") for line in lines[1:]]
        assert all(len(row) == len(header) for row in rows), "every line has every column"
        found[name] = [dict(zip(header, row)) for row in rows]
    return found


def all_samples():
    """As somebody sees them who sees everything: the archive is made of what visible_samples gives."""
    return visible_samples(get_user_model()(is_superuser=True))


def archive_of(samples, with_private=False):
    out = io.BytesIO()
    write_archive(out, samples, day=date(2026, 3, 4), with_private=with_private, site="https://example.org/")
    return read(out.getvalue())


class ColumnTests(TestCase):
    def test_each_column_of_a_sample(self):
        species = make_species("Madeupus primus", scientific_name_authority="(Nobody, 1900)")
        sample = make_sample(
            vial=12, species="Madeupus primus", individualCount=3, sex="female", lifeStage="adult",
            occurrenceRemarks="A remark", associatedOccurrences="Another one", fieldNumber="F-1", associatedTaxa="Arbor ficta",
            preparations="Ethanol", rightsHolder="A holder", ownerInstitutionCode="OWN", institutionCode="INST",
            collectionCode="COLL", storageLocation="Shelf 9", project="Project Nowhere", labNotes="SECRET-NOTE",
            samplingProtocol="Trap", samplingEffort="2 days", eventDate="2017-06-14", verbatimEventDate="14.vi.2017",
            fieldNotes="Rain", country="Viet Nam", stateProvince="Somewhere", county="Nowhere", locality="By the old tree",
            decimalLatitude=0.00001, decimalLongitude=-120.5, geodeticDatum="WGS84", coordinateUncertaintyInMeters=30,
            verbatimCoordinates="as written", verbatimCoordinateSystem="degrees", georeferenceProtocol="map",
            georeferenceSources="atlas", georeferenceRemarks="rough", minimumElevationInMeters=-5,
            maximumElevationInMeters=0, verbatimElevation="about 0", recordedBy="Person, One",
            associatedCollectors="Person, Two; Person, Three", trapType="Funnel", trapLure="Alcohol", trapSubstrate="Glycol",
            identifiedBy="Person, Four", dateIdentified="2018-01", typeStatus="paratype", identificationReferences="A key",
            identificationRemarks="Sure", verbatimIdentification="M. primus", entered_by="ENTERED-BY", entered_on=date(2020, 1, 1))
        said = sample.current
        name = {
            "verbatimIdentification": "M. primus", "scientificName": "Madeupus primus (Nobody, 1900)",
            "scientificNameAuthorship": "(Nobody, 1900)", "taxonRank": "species", "nomenclaturalCode": "ICZN",
            "taxonID": species.valid_species_id, "kingdom": "Animalia", "phylum": "Arthropoda", "class": "Insecta",
            "order": "Coleoptera", "family": "Curculionidae", "subfamily": "Madeupinae", "tribe": "Madeupini", "subtribe": "",
            "genus": "Madeupus", "specificEpithet": "primus", "infraspecificEpithet": "", "typeStatus": "paratype",
            "identifiedBy": "Person, Four", "dateIdentified": "2018-01", "identificationReferences": "A key",
            "identificationRemarks": "Sure",
        }
        expected = name | {
            "occurrenceID": f"UFIFAS:UFFE:{sample.pk}", "basisOfRecord": "PreservedSpecimen", "catalogNumber": str(sample.pk),
            "otherCatalogNumbers": "Vial 12", "eventID": f"UFIFAS:UFFE:Event:{sample.pk}", "accessRights": "",
            "individualCount": "3", "sex": "female", "lifeStage": "adult", "occurrenceRemarks": "A remark",
            "associatedOccurrences": "Another one", "fieldNumber": "F-1", "associatedTaxa": "Arbor ficta",
            "preparations": "Ethanol", "rightsHolder": "A holder", "ownerInstitutionCode": "OWN", "institutionCode": "INST",
            "collectionCode": "COLL", "recordedBy": "Person, One | Person, Two | Person, Three", "samplingProtocol": "Trap",
            "samplingEffort": "2 days", "eventDate": "2017-06-14", "verbatimEventDate": "14.vi.2017", "fieldNotes": "Rain",
            "country": "Viet Nam", "stateProvince": "Somewhere", "county": "Nowhere", "locality": "By the old tree",
            "decimalLatitude": "0.00001", "decimalLongitude": "-120.5", "geodeticDatum": "WGS84",
            "coordinateUncertaintyInMeters": "30", "verbatimCoordinates": "as written", "verbatimCoordinateSystem": "degrees",
            "georeferenceProtocol": "map", "georeferenceSources": "atlas", "georeferenceRemarks": "rough",
            "minimumElevationInMeters": "-5", "maximumElevationInMeters": "0", "verbatimElevation": "about 0",
            "countryCode": "VN", "year": "2017", "month": "6", "day": "14",
            "identificationID": f"UFIFAS:UFFE:Identification:{said.pk}",
        }
        row, = archive_of(all_samples())["occurrence"]   # the public ones: other records can be private
        self.assertEqual(row.pop("associatedOccurrences"), "")
        archive = archive_of(all_samples(), with_private=True)
        self.assertEqual({column: row[column] for column in expected if column != "associatedOccurrences"},
                         {column: value for column, value in expected.items() if column != "associatedOccurrences"})
        row, = archive["occurrence"]
        other = json.loads(row.pop("dynamicProperties"))
        self.assertEqual(row, expected)
        self.assertEqual(other, {"associatedCollectors": "Person, Two; Person, Three", "trapType": "Funnel",
                                 "trapLure": "Alcohol", "trapSubstrate": "Glycol", "project": "Project Nowhere",
                                 "storageLocation": "Shelf 9", "nameAsGiven": "Madeupus primus"})
        self.assertEqual(archive["identification"], [
            {"occurrenceID": expected["occurrenceID"], "identificationID": expected["identificationID"]} | name])
        for text in archive.values():
            for secret in ("SECRET-NOTE", "ENTERED-BY", "2020-01-01", "1900-01-01"):   # the last: public_from
                self.assertNotIn(secret, str(text))

    def test_every_identification_is_in_the_second_file(self):
        sample = make_sample(species="Madeupus primus", is_current=False, identifiedBy="The first")
        sample.identifications.create(scientificName="Novus ignotus Nemo", identifiedBy="The second")
        archive = archive_of(all_samples())
        row, = archive["occurrence"]
        self.assertEqual([one["identifiedBy"] for one in archive["identification"]], ["The first", "The second"])
        self.assertEqual({one["occurrenceID"] for one in archive["identification"]}, {row["occurrenceID"]})
        self.assertEqual(row["identificationID"], archive["identification"][1]["identificationID"])   # the one that counts
        # A name that is not in our list stays as given, and we do not say where it belongs
        self.assertEqual((row["scientificName"], row["verbatimIdentification"]), ("Novus ignotus Nemo", "Novus ignotus Nemo"))
        self.assertEqual({row[column] for column in ("kingdom", "family", "genus", "taxonRank", "taxonID")}, {""})

    def test_a_sample_that_was_never_identified(self):
        make_sample()
        archive = archive_of(all_samples())
        row, = archive["occurrence"]
        self.assertEqual((row["scientificName"], row["identificationID"], archive["identification"]), ("", "", []))
        self.assertEqual((row["otherCatalogNumbers"], row["dynamicProperties"], row["year"]), ("", "", ""))

    def test_only_the_genus_or_less_is_known(self):
        rows = (("Madeupus sp. undetermined", {"genus": "Madeupus"}, ("Madeupus", "genus", "Madeupus")),
                ("Madeupini sp. undetermined", {"genus": "Madeupini"}, ("Madeupini", "tribe", "")),
                ("Madeupinae sp. undetermined", {"genus": "Madeupinae", "tribe": ""}, ("Madeupinae", "subfamily", "")))
        for name, fields, _ in rows:
            make_species(name, species="sp. undetermined", scientific_name_authority=name, **fields)
            make_sample(species=name, sex=name)
        found = {row["sex"]: row for row in archive_of(all_samples())["occurrence"]}
        for name, _, expected in rows:
            row = found[name]
            self.assertEqual((row["scientificName"], row["taxonRank"], row["genus"]), expected)
            self.assertEqual((row["specificEpithet"], row["scientificNameAuthorship"], row["family"]), ("", "", "Curculionidae"))

    def test_a_subspecies(self):
        make_species("Madeupus primus alter", genus="Madeupus", species="primus", subspecies="alter",
                     scientific_name_authority="Nobody, 1901")
        make_sample(species="Madeupus primus alter")
        row, = archive_of(all_samples())["occurrence"]
        self.assertEqual((row["scientificName"], row["taxonRank"], row["infraspecificEpithet"]),
                         ("Madeupus primus alter Nobody, 1901", "subspecies", "alter"))

    def test_how_many_of_which_sex_and_stage(self):
        make_sample(sex="1 f, 2 m", lifeStage="Adult", individualCount=0)
        row, = archive_of(all_samples())["occurrence"]
        self.assertEqual((row["sex"], row["lifeStage"]), ("female | male", "adult"))
        self.assertEqual(json.loads(row["dynamicProperties"]), {"sexAsWritten": "1 f, 2 m"})
        self.assertEqual(row["individualCount"], "")   # 0 would mean that it was looked for and not found

    def test_an_event_is_called_after_its_first_sample_in_the_file(self):
        """Its own number is the one of its first vial, and that one can be private."""
        hidden = make_sample(id=100, public=False)
        event = hidden.vial.event
        for number in (101, 102):
            sample = make_sample(id=number)
            sample.vial.event = event
            sample.vial.save()
        event_ids = {row["eventID"] for row in archive_of(public_samples(all_samples()))["occurrence"]}
        self.assertEqual(event_ids, {"UFIFAS:UFFE:Event:101"})
        event_ids = {row["eventID"] for row in archive_of(all_samples(), with_private=True)["occurrence"]}
        self.assertEqual(event_ids, {"UFIFAS:UFFE:Event:100"})

    def test_odd_texts(self):
        odd = 'a\ttab, a\nline, a\r\nbreak, "quotes" \'and\' \\t as written; Ångström 甲虫\u2028end'
        make_sample(locality=odd, occurrenceRemarks='"starts with a quote', trapLure=odd, identificationRemarks=odd,
                    species="Madeupus primus")
        archive = archive_of(all_samples())
        expected = 'a tab, a line, a break, "quotes" \'and\' \\t as written; Ångström 甲虫 end'
        row, = archive["occurrence"]
        self.assertEqual((row["locality"], row["occurrenceRemarks"]), (expected, '"starts with a quote'))
        self.assertEqual(archive["identification"][0]["identificationRemarks"], expected)
        # JSON writes tabs and line breaks its own way, so they stay. The one it writes as it is becomes a space like elsewhere.
        self.assertEqual(json.loads(row["dynamicProperties"])["trapLure"], odd.replace("\u2028", " "))

    def test_an_empty_database(self):
        archive = archive_of(all_samples())
        self.assertEqual(archive["names"], ["eml.xml", "identification.txt", "meta.xml", "occurrence.txt"])
        self.assertEqual((archive["occurrence"], archive["identification"]), ([], []))
        self.assertIn("0 samples", archive["eml.xml"])

    def test_no_query_for_each_sample(self):
        def queries():
            with CaptureQueriesContext(connection) as context:
                archive_of(all_samples())
            return len(context)

        make_sample(species="Madeupus primus", project="One")
        make_sample()
        before = queries()
        for number in range(5):
            make_sample(species="Madeupus alter", project=f"Project {number}")
            make_sample()   # without an identification: sample.current would ask again
        self.assertEqual(queries(), before)


class DescriptionTests(TestCase):
    def test_every_column_is_a_term_of_darwin_core(self):
        self.assertEqual(set(OCCURRENCE + IDENTIFICATION) - DARWIN_CORE - OF_A_NAME, set())
        self.assertNotIn("labNotes", OCCURRENCE + IDENTIFICATION)
        for columns in (OCCURRENCE, IDENTIFICATION):
            self.assertEqual(len(columns), len(set(columns)))

    def test_meta_xml_says_what_the_columns_are(self):
        make_sample(species="Madeupus primus")
        archive = archive_of(all_samples())
        meta = ElementTree.fromstring(archive["meta.xml"].encode())
        for tag, key, name, columns in (("core", "id", "occurrence", OCCURRENCE),
                                        ("extension", "coreid", "identification", IDENTIFICATION)):
            part = meta.find(TEXT + tag)
            self.assertEqual(part.get("fieldsTerminatedBy"), "\\t")
            self.assertEqual(part.get("fieldsEnclosedBy"), "")
            self.assertEqual(part.find(f"{TEXT}files/{TEXT}location").text, f"{name}.txt")
            self.assertEqual(part.find(TEXT + key).get("index"), "0")
            said = {int(field.get("index")): field.get("term").rsplit("/", 1) for field in part.findall(TEXT + "field")}
            header = list(archive[name][0])
            self.assertEqual(header, list(columns))
            self.assertEqual({index: term for index, (_, term) in said.items()},
                             {index: column for index, column in enumerate(header) if index or tag == "core"})
            for space, term in said.values():
                dublin = term in ("accessRights", "rightsHolder")
                self.assertEqual(space, "http://purl.org/dc/terms" if dublin else "http://rs.tdwg.org/dwc/terms")

    def test_eml_xml(self):
        make_sample()
        eml = ElementTree.fromstring(archive_of(all_samples())["eml.xml"].encode())
        dataset = eml.find("dataset")
        self.assertEqual(dataset.find("title").text, "Bark and ambrosia beetle samples")
        self.assertEqual(dataset.find("publisher/organizationName").text, "Bark and Ambrosia Beetle Gallery")
        self.assertEqual(dataset.find("pubDate").text, "2026-03-04")
        self.assertIn("1 sample of", dataset.find("abstract/para").text)


class SmallThingsTests(SimpleTestCase):
    def test_country_codes(self):
        names = {"Japan": "JP", "USA": "US", "United States of America": "US", "U.S.A.": "US", "Vietnam": "VN", "Viet Nam": "VN",
                 "Laos": "LA", "Czech Republic": "CZ", "Czechia": "CZ", "Taiwan": "TW", "Russia": "RU", "UK": "GB",
                 "Cote d'Ivoire": "CI", "côte d’ivoire": "CI", "Trinidad and Tobago": "TT", "Saint Lucia": "LC",
                 "South Korea": "KR", "papua  new guinea": "PG", "PNG": "PG", "Congo": "", "Atlantis": "", "": ""}
        for name, code in names.items():
            with self.subTest(name=name):
                self.assertEqual(country_code(name), code)

    def test_when_some_of_them_go_somewhere_else(self):
        """What they are, what somebody says about the ones that go, and then (their sex, the sex of those that stay)."""
        for text, count, taken, theirs, shared in (
                ("2 f, 1 m", 3, 1, "1 m", ("1 m", "2 f")), ("2 f, 1 m", 3, 2, "1 male & 1 female", ("1 f, 1 m", "1 f")), ("2 f, 1 m", 3, 1, "f", ("1 f", "1 f, 1 m")),
                ("3 f", 3, 1, "", ("1 f", "2 f")), ("3 f", 3, 2, "1 f", None), ("3 f", 3, 1, "1 m", None), ("2 f, 1 m", 3, 1, "", None),
                ("2 f, 1 m", 5, 1, "", ("", "2 f, 1 m")), ("2 f, 1 m", 5, 3, "", None), ("2 f, 1 m", 5, 3, "1 f", ("1 f", "1 f, 1 m")),   # of two it is not known
                ("2 f, 1 m", 3, 2, "2 f, 1 m", None), ("2 f, 1 m", 3, 1, "one", None), ("4 f", 3, 1, "1 f", ("1 f", "3 f")),
                ("3 f", 3, 1, "one", None), ("2 f", 3, 1, "", ("", "2 f")),   # it can be the one that nobody knows
                ("", 3, 1, "", ("", "")), ("", 3, 1, "1 f", ("1 f", "")), ("f", 3, 1, "", ("f", "f")), ("f, m?", 3, 1, "", ("f, m?", "f, m?")), ("m, f", 3, 1, "1 f", ("1 f", "m, f"))):
            with self.subTest(text=text, count=count, taken=taken, theirs=theirs):
                self.assertEqual(share(text, count, taken, theirs), shared)

    def test_what_they_can_be(self):
        for text, count, taken, ways in (("2 f, 1 m", 3, 1, ["1 f", "1 m"]), ("2 f, 1 m", 3, 2, ["2 f", "1 f, 1 m"]), ("1 f, 1 m, 1 u", 3, 1, []),
                                         ("9 f, 9 m", 18, 3, ["3 f", "2 f, 1 m", "1 f, 2 m", "3 m"]), ("9 f, 9 m", 18, 4, []), ("", 3, 1, [])):
            with self.subTest(text=text, taken=taken):
                self.assertEqual(ways_to_share(text, count, taken), ways)

    def test_how_far_a_place_is_from_a_country(self):
        for country, place, least, most in (("Norway", (60, 10.7), 0, 2), ("USA", (21, -157.5), 0, 2), ("Fiji", (-17, -179.5), 0, 4),
                                            ("Norway", (-60, 10.7), 118, 120), ("Norway", (-59, -170), 179, 180), ("China", (53.5, 123.3), 15, 24)):
            with self.subTest(country=country, place=place):
                self.assertTrue(least <= degrees_away(country, place) <= most, degrees_away(country, place))
        for country, code in _country_codes().items():   # also where rounding makes a little more than 1 of a cosine
            points = _time_zones().get(code, ())
            self.assertEqual([round(degrees_away(country, point), 3) for point in points], [0] * len(points), country)
        self.assertIsNone(degrees_away("Atlantis", (0, 0)))
        self.assertIsNone(degrees_away("", (0, 0)))

    def test_each_country_with_a_time_zone_has_a_place(self):
        listed = (resources.files("tzdata") / "zoneinfo" / "iso3166.tab").read_text(encoding="utf-8")
        without = {line[:2] for line in listed.splitlines() if line and line[0] != "#"} - {*_time_zones()}
        self.assertEqual(without, {"BV", "HM"})   # two islands where nobody lives

    def test_the_full_name_of_a_state(self):
        for country, state, name in (("United States", "FL", "Florida"), ("USA", "fl.", "Florida"), ("United States", "D.C.", "District of Columbia"),
                                     ("Australia", "WA", "Western Australia"), ("United States", "WA", "Washington"), ("United States", "Florida", "Florida"),
                                     ("United States", "", ""), ("Brazil", "MS", "MS"), ("", "GA", "GA"), ("Madeupland", "FL", "FL")):
            with self.subTest(country=country, state=state):
                self.assertEqual(full_state(country, state), name)

    def test_one_way_to_write_females_and_males(self):
        for text, tidy in {"2 f, 1 m": "2 f, 1 m", "1m1f": "1 f, 1 m", "1m12f": "12 f, 1 m", "30 f 1 m": "30 f, 1 m", "2 F, 4 M": "2 f, 4 m",
                           "5 female, 1 male": "5 f, 1 m", "3 males": "3 m", "1 female and 2 males": "1 f, 2 m", "F": "f", "females": "f",
                           "female, 16 m": "f, 16 m", "2 f, 0 m": "2 f, 0 m", "4 f , 2 m.": "4 f, 2 m",
                           "": "", "1": "", "1 f?": "", "??": "", "worker": "", "2 f, 1 larva": "", "1 f, 2 f": "", "1 2 f": "", "f 1": "", "2, m": "", "1 f, 2 and 1 m": ""}.items():
            with self.subTest(text=text):
                self.assertEqual(tidy_sex(text), tidy)

    def test_how_many_females_and_males(self):
        for text, count in {"2 f, 1 m": 3, "1f 1m": 2, "10 females": 10, "f": 0, "2?": 0, "": 0, "3 F and 2 larvae": 3, f"{'1' * 5000} f, 2 m": 2}.items():
            with self.subTest(text=text[:20]):
                self.assertEqual(with_a_sex(text), count)
        for text, each in {"2 f, 1 m": {"f": 2, "m": 1}, "3 males": {"m": 3}, "f": None, "2 f, m": None, "": None, "2 f, 1 m?": None, f"{'1' * 5000} f": None}.items():
            with self.subTest(text=text[:20]):
                self.assertEqual(how_many_of_each(text), each)

    def test_year_month_and_day_only_when_known(self):
        cases = {"": {}, "2017": {"year": 2017}, "2017-06": {"year": 2017, "month": 6},
                 "2017-06-04": {"year": 2017, "month": 6, "day": 4},
                 "2017-06-14/2017-06-28": {"year": 2017, "month": 6}, "2017-06-14/2017-07-14": {"year": 2017},
                 "2017-12-01/2018-12-01": {}, "2017-06-14/2017": {"year": 2017}}
        for when, parts in cases.items():
            with self.subTest(when=when):
                self.assertEqual(when_parts(when), parts)

    def test_standard_words_for_sex_and_life_stage(self):
        for words, cases in ((SEXES, {
                "1 f": "female", "7m": "male", "2 F, 4 M": "female | male", "1m12f": "female | male", "3 males": "male",
                "female, 16 m": "female | male", "1 m and 2 f": "female | male", "2 f, 0 m": "female", "10f 0m": "female", "0 f": "",
                "": "", "1 m?": "1 m?", "1": "1", "worker": "worker", "f, unknown": "f, unknown"}), (STAGES, {
                "Adult": "adult", "3adult2pupae7larvae": "adult | larva | pupa", "teneral adult": "adult",
                "larvae and adults": "adult | larva", "3 squashed adults, 20 larvae": "3 squashed adults, 20 larvae",
                "3adlut 4 larva": "3adlut 4 larva"})):
            for text, expected in cases.items():
                with self.subTest(text=text):
                    self.assertEqual(in_standard_words(text, words), expected)

    def test_who_was_there(self):
        self.assertEqual(everybody("Person, One", "Person, Two;Person, One; "), "Person, One | Person, Two")
        self.assertEqual(everybody("", "Person, Two"), "Person, Two")
        self.assertEqual(everybody("", ""), "")


class DownloadTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.public = make_sample(species="Madeupus primus", locality="Open place", associatedOccurrences="Record 77")
        self.private = make_sample(species="Madeupus secretus", public=False, locality="Hidden place")
        self.later = make_sample()
        self.later.vial.public_from = timezone.now().date() + timedelta(days=1)
        self.later.vial.save()
        make_sample(gone_since=timezone.now(), locality="Gone place")
        self.loader = person("loader", SAMPLES_LOAD)
        self.url = reverse("samples_darwin_core")

    def take(self, which=None):
        answer = self.client.get(self.url, {"samples": which} if which else {})
        self.assertEqual(answer.status_code, 200)
        return answer, read(b"".join(answer.streaming_content))

    def test_who_may_download(self):
        self.assertRedirectsToLogin(self.client.get(self.url))
        for user in (self.user, self.staff, person("reader", SAMPLES_BROWSE), person("in-the-lab", SAMPLES_PRIVATE)):
            self.client.force_login(user)
            for which in ("public", "all"):
                self.assertEqual(self.client.get(self.url, {"samples": which}).status_code, 403, (user, which))
        for user in (self.loader, self.superuser):
            self.client.force_login(user)
            self.take("all")

    def test_the_public_samples(self):
        self.client.force_login(self.loader)
        for which in (None, "public"):
            answer, archive = self.take(which)
            self.assertEqual([row["occurrenceID"] for row in archive["occurrence"]], [self.public.occurrenceID])
            self.assertEqual({row["occurrenceID"] for row in archive["identification"]}, {self.public.occurrenceID})
            self.assertIn("1 sample of", archive["eml.xml"])
            self.assertNotIn("secretus", str(archive))
            self.assertNotIn("Hidden place", str(archive))
            self.assertNotIn("Record 77", str(archive))
            self.assertNotIn("not public", archive["eml.xml"])
            self.assertIn(f'samples_darwin_core_public_{timezone.localdate()}.zip', answer["Content-Disposition"])
        self.assertEqual(answer["Content-Type"], "application/zip")
        self.assertIn("no-cache", answer["Cache-Control"])
        # The same samples as somebody sees who may not see the private ones
        seen = visible_samples(person("reader", SAMPLES_BROWSE)).filter(gone_since=None)
        self.assertEqual(list(seen), [self.public])

    def test_all_samples(self):
        self.client.force_login(self.loader)
        answer, archive = self.take("all")
        self.assertEqual({row["occurrenceID"]: row["accessRights"] for row in archive["occurrence"]},
                         {self.public.occurrenceID: "", self.private.occurrenceID: "Not public",
                          self.later.occurrenceID: "Not public"})
        self.assertNotIn("Gone place", str(archive))
        self.assertIn("Record 77", str(archive))
        self.assertIn("3 samples of", archive["eml.xml"])
        self.assertIn("samples that are not public", archive["eml.xml"])
        self.assertIn("_all_", answer["Content-Disposition"])

    def test_nothing_else_can_be_asked_for(self):
        self.client.force_login(self.loader)
        self.assertEqual(self.client.get(self.url, {"samples": "private"}).status_code, 400)
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_the_page_says_how_many(self):
        self.client.force_login(self.loader)
        page = self.client.get(reverse("samples_data"))
        self.assertEqual(page.context["take_out"], {"public": 1, "all": 3})
        self.assertContains(page, 'data-testid="open-darwin-core"')
        self.assertContains(page, self.url)
