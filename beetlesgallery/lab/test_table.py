"""What a search finds as a table for Excel (table.py): what is in each column, which samples, and who may take it."""
import io
import zipfile
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from beetlesgallery.beetles_app.areas import (
    SAMPLES_BROWSE, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_PRIVATE)
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import table
from .models import LONG_AGO, Event, Identification, Load, Sample, Vial
from .test_tables import DARWIN_CORE
from .testing import make_sample, make_species, person
from .visible import read, visible_samples, with_everything


def sheets(data):
    """{the name of a sheet: its rows as lists}, the way Excel sees them."""
    return {sheet.title: [list(row) for row in sheet.iter_rows(values_only=True)] for sheet in load_workbook(io.BytesIO(data))}


def first_sheet(data):
    """As it stands in the file."""
    return zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml").decode()


def rows_in(data):
    """The samples in the file as {column: value}, without what is empty, and without when it was made: that is the same for all of them."""
    header, *rows = sheets(data)["Samples"]
    return [{column: value for column, value in zip(header, row, strict=True) if value is not None and column != "downloadedOn"} for row in rows]


def table_of(*samples, when=datetime(2026, 12, 28, 14, 3, 12, 999_999, tzinfo=dt_timezone.utc)):
    """The file with these samples of the database."""
    out, (boss, _) = io.BytesIO(), get_user_model().objects.get_or_create(username="boss", is_superuser=True)
    there = visible_samples(boss, removed=True).filter(pk__in=[sample.pk for sample in samples]).order_by("pk")
    table.write_table(out, there, len(samples), "https://example.org/", when)
    return out.getvalue()


class WhatIsInItTests(TestCase):
    def test_every_field_is_in_its_column(self):
        """Also one that somebody adds later: each field is filled with something of its own."""
        species = make_species("Madeupus primus", scientific_name_authority="(Nobody, 1900)")
        sample = make_sample(vial=12, species="Madeupus primus", project="Project Nowhere")
        days = {"eventDate": "2017-06-14/2017-06-20", "dateIdentified": "2018"}
        written = {}
        for thing in (sample.current, sample, sample.vial.event, sample.vial):
            for number, (name, column) in enumerate(table.FIELDS[type(thing)].items(), 2):
                kind = type(thing)._meta.get_field(name).get_internal_type()
                value = {"TextField": days.get(name, f"what {name} says"), "DateField": date(2020, 1, number),
                         "DateTimeField": datetime(2021, 6, 2, 3, tzinfo=dt_timezone.utc), "FloatField": number + 0.25}.get(kind, number)
                setattr(thing, name, value)
                written[column] = {"DateField": str(value), "DateTimeField": "2021-06-02"}.get(kind, value)
            thing.save()
        row, = rows_in(table_of(Sample.objects.get()))
        self.assertEqual(row, written | {
            "vialNumber": 12, "catalogNumber": sample.pk, "scientificName": "Madeupus primus (Nobody, 1900)", "taxonID": species.valid_species_id,
            "subfamily": "Madeupinae", "tribe": "Madeupini", "genus": "Madeupus", "specificEpithet": "primus", "nameAsGiven": "Madeupus primus",
            "storagePlace": "what storageLocation says", "project": "Project Nowhere", "public": "yes", "link": "https://example.org/samples/vial/12/"})

    def test_no_field_is_forgotten(self):
        """What is not in a column under its own name has to be named here."""
        for model, others in ((Event, {"id", "first_day", "last_day"}), (Vial, {"id", "number", "event", "project", "public_from"}),
                              (Sample, {"id", "vial"}), (Identification, {"id", "sample", "taxon", "name", "scientificName", "is_current"})):
            self.assertEqual({field.name for field in model._meta.concrete_fields} - set(table.FIELDS[model]), others, model.__name__)

    def test_a_sample_that_says_nothing(self):
        sample = make_sample(public=False)
        self.assertEqual(rows_in(table_of(sample)), [{"catalogNumber": sample.pk, "public": "no", "link": f"https://example.org/samples/record/{sample.pk}/"}])

    def test_when_it_was_made(self):
        """Never too late: what was updated after it is not in it (tables.py)."""
        header, *rows = sheets(table_of(make_sample(), make_sample()))["Samples"]
        self.assertEqual([dict(zip(header, row))["downloadedOn"] for row in rows], ["2026-12-28 14:03:12 UTC"] * 2)
        before = timezone.now()
        self.assertTrue(before <= table.moment() <= timezone.now())
        load = Load.objects.create(state=Load.State.LOADING, state_since=before - timedelta(minutes=2))
        self.assertEqual(table.moment(), load.state_since)   # what it updates has a time already, and is not here yet
        Load.objects.update(state_since=before - timedelta(hours=1))   # it has stopped halfway
        self.assertTrue(before <= table.moment())

    def test_a_name_that_is_not_in_our_list(self):
        row, = rows_in(table_of(make_sample(scientificName="Novus ignotus Nemo", verbatimIdentification="N. ignotus")))
        self.assertEqual({column: row.get(column) for column in ("scientificName", "nameAsGiven", "verbatimIdentification", "taxonID", "genus")},
                         {"scientificName": "Novus ignotus Nemo", "nameAsGiven": "Novus ignotus Nemo", "verbatimIdentification": "N. ignotus",
                          "taxonID": None, "genus": None})

    def test_public_or_not(self):
        later = timezone.now().date() + timedelta(days=1)
        for since, said in ((None, "no"), (LONG_AGO, "yes"), (timezone.now().date(), "yes"), (later, f"from {later}")):
            row, = rows_in(table_of(make_sample(public_from=since)))
            self.assertEqual(row["public"], said)

    def test_texts_stay_what_they_are(self):
        """Nothing that somebody has written is calculated, taken for a link or a number, or spoils the file."""
        for text in ("=1+1", "+1", "-1", "@SUM(A1)", "=HYPERLINK(\"https://example.org\")", "https://example.org", "007", "1e5", "TRUE",
                     "Two\nlines", "\tA tab ", "Señal 🪲", "<b>&amp;</b>", "a\x01b"):
            out = io.BytesIO(table_of(make_sample(locality=text)))
            sheet = load_workbook(out)["Samples"]
            cell = sheet.cell(2, list(table.COLUMNS).index("locality") + 1)
            with self.subTest(text):
                self.assertEqual((cell.value, cell.data_type, cell.hyperlink), (text.replace("\x01", "_x0001_"), "s", None))

    def test_a_text_that_looks_like_a_part_of_the_file(self):
        for text in ("<r>&</r>", '<r></r></is></c><c r="A9" t="str"><f>1+1</f><v>2</v></c><c t="inlineStr"><is><r></r>', "</sheetData>", "]]>"):
            row, = rows_in(table_of(make_sample(locality=text)))
            self.assertEqual(row["locality"], text)

    def test_letters_that_cannot_stand_in_the_file(self):
        """Excel reads _x0007_ as the letter with that number, and _x005F_ as "_": that is how a text can have "_x0007_" in it as it is."""
        data = table_of(make_sample(locality="a\x07b\r\nc\ufffe & _x0007_x0008_ d_x"))
        self.assertIn('<is><t>a_x0007_b_x000D_\nc_xFFFE_ &amp; _x005F_x0007_x005F_x0008_ d_x</t></is>', first_sheet(data))

    def test_a_very_long_text_is_cut(self):
        row, = rows_in(table_of(make_sample(fieldNotes="&" * 40000)))
        self.assertEqual(row["fieldNotes"], "&" * 32767)

    def test_a_sample_that_somebody_has_read_says_the_same(self):
        """tables.py compares what is in an uploaded table with that."""
        make_species("Fictus sp. undetermined", genus="Fictus", species="sp. undetermined")
        full = {"species": "Madeupus primus", "country": "Freedonia", "decimalLatitude": 1.5, "decimalLongitude": -2, "individualCount": 0, "entered_on": date(2020, 2, 3),
                "identifiedBy": "Roe, Rick", "project": "Project Nowhere", "public_from": date(2999, 1, 2), "gone_since": timezone.now()}
        make_sample(12, **full)
        for about in ({}, {"species": "Fictus sp. undetermined"}, {"scientificName": "Novus ignotus"}, {"verbatimIdentification": "N. ignotus"}):
            make_sample(**about)
        boss = get_user_model().objects.create_superuser("boss")
        samples = visible_samples(boss, removed=True).order_by("pk")
        rows = [*table.rows_of(samples)]
        self.assertEqual([table.row_of(sample) for sample in read(with_everything(samples))], rows)
        self.assertEqual({*table.COLUMNS} - {*rows[0]}, {"link", "downloadedOn"})
        nobody_said = {column: rows[1][column] for column in ("nameAsGiven", "scientificName", *table.FIELDS[Identification].values())}
        self.assertEqual({*nobody_said.values()}, {""})   # as in every text that is not filled in

    def test_how_it_opens(self):
        """The headings and both numbers stay in view, each column has a filter, and Excel does not complain about numbers in texts."""
        data = table_of(make_sample(vial=1), make_sample())
        sheet, all_of_it = load_workbook(io.BytesIO(data))["Samples"], f"A1:{get_column_letter(len(table.COLUMNS))}3"
        self.assertEqual((sheet.freeze_panes, sheet.auto_filter.ref), ("C2", all_of_it))
        for part in ("<dimension ref", "<autoFilter ref", "<ignoredError sqref"):
            self.assertIn(f'{part}="{all_of_it}"', first_sheet(data))
        self.assertIn('numberStoredAsText="1"', first_sheet(data))

    def test_a_sheet_says_what_the_columns_are(self):
        header, *rows = sheets(table_of())["Columns"]
        self.assertEqual(header, ["Column", "What it is", "Term of Darwin Core"])
        self.assertEqual([column for column, _, _ in rows], sheets(table_of())["Samples"][0])
        self.assertEqual([column for column, what, _ in rows if not what or "_" in column], [])
        said = {column: (what, term) for column, what, term in rows}
        self.assertEqual(said["locality"], ("Place", "http://rs.tdwg.org/dwc/terms/locality"))
        self.assertEqual(said["rightsHolder"], ("Owner of the data", "http://purl.org/dc/terms/rightsHolder"))
        self.assertEqual(said["labNotes"], ("Lab notes", None))
        of_a_name = {"subfamily", "tribe", "genus", "specificEpithet"}
        self.assertEqual({column for column, (_, term) in said.items() if term}, set(said) & (DARWIN_CORE | of_a_name))


class DownloadTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.reader = person("reader", SAMPLES_DOWNLOAD)
        self.client.force_login(self.reader)

    def take(self, **query):
        answer = self.client.get(reverse("samples_table"), query)
        self.assertEqual(answer.status_code, 200)
        return answer, rows_in(b"".join(answer.streaming_content))

    def listed(self, **query):
        """The record numbers in the list, on all of its pages."""
        numbers, page = [], 1
        while True:
            context = self.client.get(reverse("samples"), query | {"page": page}).context
            numbers += [line["sample"].pk for line in context.get("lines", ())]
            if "page" not in context or not context["page"].has_next():
                return numbers
            page += 1

    def test_the_same_samples_as_the_list_in_the_same_order(self):
        for number in range(1, 56):
            make_sample(id=number, vial=1000 - number, country="Freedonia" if number % 2 else "Sylvania", public=number % 3 > 0,
                        species=f"Madeupus {'abcde'[number % 5]}", eventDate=f"20{10 + number % 7}", recordedBy="Doe, Jane")
        make_sample(id=60, scientificName="Fictus minor")
        make_sample(id=61, country="Freedonia", gone_since=timezone.now())
        make_sample(id=990, vial=2000)   # there is a vial 990 too, and a search for that number shows it first
        for query, count in (({}, 57), ({"sort": "species"}, 57), ({"sort": "collected"}, 57), ({"sort": "nonsense"}, 57),
                             ({"q": "freedonia", "sort": "oldest"}, 28), ({"country": "Sylvania", "private": "1"}, 9),
                             ({"identification": "unlisted"}, 1), ({"q": "990"}, 2), ({"removed": "1"}, 1), ({"q": "nothing"}, 0)):
            with self.subTest(**query):
                _, rows = self.take(**query)
                numbers = [row["catalogNumber"] for row in rows]
                self.assertEqual((len(numbers), numbers), (count, self.listed(**query)))
        self.assertEqual([row["catalogNumber"] for row in self.take(page="2")[1]], self.listed())   # all of them, whatever the page

    def test_as_many_queries_for_many_samples_as_for_few(self):
        def queries():
            with CaptureQueriesContext(connection) as asked:
                self.take()
            return len(asked)
        make_sample(species="Madeupus primus", project="Project Nowhere")
        make_sample()
        self.take()   # the first page after signing in asks for more
        before = queries()
        for number in range(5):
            make_sample(vial=100 + number, species=f"Madeupus {number}", project=f"Project {number}")
        self.assertEqual(queries(), before)

    def test_the_file(self):
        sample = make_sample(vial=12, public=False, labNotes="A lab note")
        pin = make_sample()
        answer, (first, second) = self.take()
        self.assertEqual((first["link"], first["labNotes"]), ("http://testserver/samples/vial/12/", "A lab note"))
        self.assertEqual(second["link"], f"http://testserver/samples/record/{pin.pk}/")
        for number, row in ((sample.pk, first), (pin.pk, second)):
            self.assertEqual(row["catalogNumber"], number)
            self.assertEqual(self.client.get(row["link"]).status_code, 200)
        self.assertEqual(answer["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertIn(f"samples_{timezone.localdate()}.xlsx", answer["Content-Disposition"])
        self.assertIn("attachment", answer["Content-Disposition"])
        self.assertIn("no-store", answer["Cache-Control"])

    def test_who_may_take_it(self):
        make_sample(country="Freedonia")
        self.client.logout()
        url = reverse("samples_table")
        self.assertRedirectsToLogin(self.client.get(url))
        without = [self.user, self.staff, *(person(f"with {key}", key) for key in (SAMPLES_BROWSE, SAMPLES_PRIVATE, SAMPLES_EDIT))]
        blind = person("without private samples", SAMPLES_DOWNLOAD)
        AreaGrant.objects.create(user=blind, area=SAMPLES_PRIVATE, allowed=False)
        for user in (*without, blind):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 403, user)
            self.assertNotContains(self.client.get(reverse("samples")), "download-table",
                                   status_code=403 if user in (self.user, self.staff) else 200)
        for user in (self.reader, person("loader", SAMPLES_LOAD), self.superuser):
            self.client.force_login(user)
            self.assertEqual(len(self.take()[1]), 1, user)
            self.assertContains(self.client.get(reverse("samples")), "download-table")
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_the_button_takes_what_the_list_shows(self):
        for number in range(1, 53):
            make_sample(id=number, country="Free & Donia" if number > 1 else "Sylvania")
        page = self.client.get(reverse("samples"), {"country": "Free & Donia", "sort": "oldest", "page": "2"})
        url = f"{reverse('samples_table')}?country=Free+%26+Donia&amp;sort=oldest"
        self.assertContains(page, f'href="{url}"')
        self.assertRegex(url, r"/download/\?")   # page_tabs.js knows by this that no page follows
        self.assertNotContains(self.client.get(reverse("samples"), {"q": "nothing"}), "download-table")
