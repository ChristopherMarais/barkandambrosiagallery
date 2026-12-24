"""The page of a vial and the address of a record, and how values are written."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.models import Taxon
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import editing, shown
from .models import Event, Identification, Load, Row, Sample, Update, Vial
from .testing import make_sample, person


class ShownTests(SimpleTestCase):
    def test_dates(self):
        for value, said in (("2017-06-14", "14 Jun 2017"), ("2017-06", "June 2017"), ("2017", "2017"), ("", ""),
                            ("2017-06/2017-07-03", "June 2017 to 3 Jul 2017"), ("2017-06-14/2017-06-14", "14 Jun 2017"),
                            ("spring", "spring"), ("2017-02-30", "2017-02-30")):
            self.assertEqual(shown.day(value), said, value)

    def test_the_name_as_given_only_when_it_is_another_one(self):
        ours = Taxon(scientific_name="Aus bus", scientific_name_authority="Smith, 1900")
        for given, said in (("Aus bus", []), ("aus  BUS Smith, 1900", []), ("", []), ("Aus buss", ["Aus buss"]), ("Cus bus Smith, 1900", ["Cus bus Smith, 1900"])):
            sample = Sample()
            sample.current = Identification(taxon=ours, scientificName=given)
            self.assertEqual([value for label, value in shown.of_beetle(sample, private=False) if label == "Name as given"], said, given)


class VialCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.browser = person("browser", SAMPLES_BROWSE)
        self.insider = person("insider", SAMPLES_PRIVATE)
        self.boss = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw")
        self.open = make_sample(id=1, vial=10, species="Aus bus", country="Freedonia", eventDate="2019-06",
                                recordedBy="Quimby, Zed", labNotes="zebrawood", sex="2 f",
                                fieldNotes="first line\n<b>second</b>", verbatimIdentification="A. bus")
        self.open.identifications.create(scientificName="Antiquus prior", is_current=False, identifiedBy="Ames, Bo")
        self.hidden = make_sample(id=2, vial=20, public=False, species="Occultus absconditus",
                                  associatedTaxa="Secret host")
        self.hidden.vial.event = self.open.vial.event
        self.hidden.vial.save()

    def page(self, user, name, number):
        self.client.force_login(user)
        return self.client.get(reverse(name, args=[number]))

    def vial(self, user=None, number=10):
        return self.page(user or self.browser, "samples_vial", number)


class VialPageTests(VialCase):
    def test_who_may_open_it(self):
        for name in ("samples_vial", "samples_record"):
            self.client.logout()
            self.assertEqual(self.client.get(reverse(name, args=[10])).status_code, 302)
            self.assertEqual(self.page(self.user, name, 10).status_code, 403)
        for user in (self.browser, self.insider, self.boss):
            self.assertEqual(self.vial(user).status_code, 200)

    def test_what_is_on_it(self):
        response = self.vial()
        for text in ("1 record in this vial", "<i>Aus bus</i>", "June 2019", "Quimby, Zed", "A. bus", "2 f",
                     "first line\n&lt;b&gt;second&lt;/b&gt;", "Earlier identifications", "<i>Antiquus prior</i>",
                     "Ames, Bo", "UFIFAS:UFFE:1", 'id="record-1"'):
            self.assertContains(response, text)

    def test_other_vials_of_the_event_that_may_be_seen(self):
        response = self.vial()
        for word in ("Other vials", "Occultus", "Secret host", "zebrawood", "Lab notes", "Vial 20", "?event="):
            self.assertNotContains(response, word)
        for user in (self.insider, self.boss):
            response = self.vial(user)
            for word in ("Other vials", "Vial 20", "<i>Occultus absconditus</i>", "zebrawood", "?event=1",
                         "1 other vial)"):
                self.assertContains(response, word)
        response = self.vial(self.insider, 20)
        for word in ("Vial 10", "Not public", "Secret host"):
            self.assertContains(response, word)

    def test_what_names_other_samples_is_only_for_who_sees_all(self):
        """They may be private ones."""
        Sample.objects.filter(pk=1).update(associatedOccurrences="from the same tree as UFFE 2")
        self.assertNotContains(self.vial(), "the same tree")
        self.assertContains(self.vial(self.insider), "the same tree")

    def test_every_field_is_somewhere_on_the_page(self):
        """Whatever is filled in, the page says it: a field that is added to a table must be added to shown.py."""
        fields, expected = {}, []
        for model in (Event, Vial, Sample, Identification):
            for field in model._meta.concrete_fields:
                if field.get_internal_type() == "TextField" and field.name not in ("eventDate", "dateIdentified"):
                    fields[field.name] = f"mark-{field.name}"
                    expected.append(f"mark-{field.name}")
        fields |= {"decimalLatitude": 12.5, "decimalLongitude": 34.5, "coordinateUncertaintyInMeters": 71,
                   "minimumElevationInMeters": 1234, "maximumElevationInMeters": 1235, "individualCount": 73,
                   "entered_on": "2001-02-03", "eventDate": "2002-03-04", "dateIdentified": "2003-04-05",
                   "project": "mark-project"}
        make_sample(id=9, vial=90, **fields)
        response = self.vial(self.insider, 90)
        for text in (*expected, "12.5, 34.5", "71", "1234", "1235", "73", "3 Feb 2001", "4 Mar 2002", "5 Apr 2003",
                     "mark-project"):
            self.assertContains(response, text)

    def test_the_address_of_a_record_goes_to_its_vial(self):
        response = self.page(self.browser, "samples_record", 1)
        self.assertRedirects(response, "/samples/vial/10/#record-1", fetch_redirect_response=False)

    def test_a_private_record_answers_like_none(self):
        for name, private, missing in (("samples_record", 2, 3), ("samples_vial", 20, 21)):
            a, b = self.page(self.browser, name, private), self.page(self.browser, name, missing)
            self.assertEqual((a.status_code, b.status_code), (404, 404))
            self.assertNotIn("Location", a)
        self.assertEqual(self.page(self.insider, "samples_record", 2).status_code, 302)

    def test_a_huge_number_is_not_found(self):
        for name in ("samples_vial", "samples_record"):
            self.assertEqual(self.page(self.insider, name, int("9" * 30)).status_code, 404)

    def test_a_sample_without_a_vial_and_one_that_is_gone(self):
        make_sample(id=7, species="Solus unus", gone_since="2026-01-01T00:00:00Z")
        response = self.page(self.insider, "samples_record", 7)
        for text in ("Record 7", "Not in a vial", "Solus unus", "Removed on 1 Jan 2026</p>", 'id="record-7"'):
            self.assertContains(response, text)
        self.assertEqual(self.page(self.browser, "samples_record", 7).status_code, 404)

    def test_as_many_queries_for_a_full_vial_as_for_one_beetle(self):
        def queries():
            with CaptureQueriesContext(connection) as made:
                self.vial(self.insider)
            return len(made)

        queries()
        few = queries()
        for number in range(10):
            make_sample(id=100 + number, vial=10, species=f"Aus number{number}")
            make_sample(id=200 + number, vial=300 + number).vial.__class__.objects.filter(number=300 + number).update(
                event=self.open.vial.event)
        queries()   # the first look after new species asks for the list again
        self.assertEqual(queries(), few)


class LabTests(VialCase):
    """The updates and the lab's own row: only for people who see private samples."""

    def add(self, kind, values=None, number=1):
        load, _ = Load.objects.get_or_create(file_name="made-up")
        Update.objects.create(load=load, table="resources", number=number, kind=kind, values=values or {})

    def test_only_added_is_not_shown(self):
        self.add("added")
        self.assertNotContains(self.vial(self.insider), 'data-testid="updates"')

    def test_what_it_was_and_became(self):
        self.add("added")
        self.add("updated", {"eventDate": ["2019-00-00", "2019-06-00"], "uffeLabNotes": [None, "newnote"]})
        self.add("updated", {"locality": ["Secret place", "Old Mill"]}, number=2)
        response = self.vial(self.insider)
        for text in ('data-testid="updates"', "Collected on", "2019-00-00", "Lab notes", "newnote", "empty"):
            self.assertContains(response, text)
        self.assertNotContains(response, "Secret place")   # another vial's
        self.assertEqual([update["record"] for update in response.context["updates"]], [1, 1])

    def test_who_updated_it_here(self):
        """Of the vial and of the beetles in it, and in our words. What the lab did is there as well, next to it."""
        editing.start()
        ann = person("ann@example.org", SAMPLES_EDIT)
        self.add("updated", {"sex": ["f", "2 f"]})
        editing.save_vial(self.open.vial_id, {"eventDate": ("2019-06", "2019-06-14")}, ann)
        editing.save_beetle(self.hidden.pk, {"sex": ("", "1 m")}, ann)
        editing.save_beetle(self.open.pk, {"individualCount": (None, 2)}, ann)
        page = self.vial(self.insider)
        said = " ".join(strip_tags(page.content.decode().partition('data-testid="updates"')[2].partition("</ul>")[0]).split())
        self.assertRegex(said, r"^> Updates \S+ \w+ \d+ \d\d:\d\d, ann, record 1: Updated Number of beetles: empty 2 "
                               r"\S+ \w+ \d+ \d\d:\d\d, ann: Updated Collected on: June 2019 14 Jun 2019 "
                               r"\S+ \w+ \d+ \d\d:\d\d, the lab, record 1: Updated Sex: f 2 f$")
        self.assertNotContains(page, "ann@example.org")
        self.assertNotContains(self.vial(), 'data-testid="updates"')

    def test_as_the_lab_wrote_it(self):
        Row.objects.create(table="resources", number=1, values={"uffeLabNotes": "as written", "sex": " 2F "})
        response = self.vial(self.insider)
        for text in ("As the lab wrote it", "as written", " 2F "):
            self.assertContains(response, text)

    def test_for_others_they_leave_no_trace(self):
        """A sample that is public now may have been private then."""
        self.add("updated", {"locality": ["Secret place", "Old Mill"]})
        Row.objects.create(table="resources", number=1, values={"uffeLabNotes": "as written"})
        response = self.vial()
        for text in ('data-testid="updates"', "Secret place", "As the lab wrote it", "as written"):
            self.assertNotContains(response, text)
