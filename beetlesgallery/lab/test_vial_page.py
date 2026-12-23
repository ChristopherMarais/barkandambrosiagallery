"""The page of a vial and the address of a record, and how the lab's values are shown."""
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE

from . import shown
from .models import Load, Person, Sample, Taxon, Update
from .testing import make_sample, person


class ShownTests(SimpleTestCase):
    def test_every_lab_field_is_in_exactly_one_group(self):
        grouped = [field for _, fields in shown.GROUPS for field in fields]
        self.assertEqual(sorted(grouped), sorted(Sample.lab_fields()))

    def test_dates(self):
        for value, said in (("2017-06-14", "14 Jun 2017"), ("2017-06-00", "June 2017"), ("2017-00-00", "2017"),
                            ("0000-00-00", ""), ("", ""), (None, ""), ("spring", "spring"), ("2017-02-30", "2017-02-30")):
            self.assertEqual(shown.day(value), said, value)
        self.assertEqual(shown.period("2017-06-00", "2017-07-03"), "June 2017 to 3 Jul 2017")
        self.assertEqual(shown.period("2017-07-03", "2017-06-00"), "June 2017 to 3 Jul 2017")
        self.assertEqual(shown.period("2017-06-14", "2017-06-14"), "14 Jun 2017")
        self.assertEqual(shown.period("0000-00-00", None), "")

    def test_only_genus_and_species_are_italic(self):
        for name, rank, expected in (
                ("Aus bus Smith, 1900", "species", ("Aus bus", "Smith, 1900")),
                ("Aus bus cus", "subspecies", ("Aus bus cus", "")), ("Aus Smith", "genus", ("Aus", "Smith")),
                ("Ausini Smith", "tribe", ("", "Ausini Smith")), ("Aus sp1", "morphospecies", ("", "Aus sp1")),
                ("Aus bus", None, ("Aus bus", "")), ("Ausidae", None, ("", "Ausidae"))):
            sample = Sample(scientificName=name, taxon=Taxon(taxonRank=rank) if rank else None)
            self.assertEqual(shown.species(sample), expected, name)


class VialCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.outsider = person("outsider")
        cls.browser = person("browser", SAMPLES_BROWSE)
        cls.insider = person("insider", SAMPLES_PRIVATE)
        cls.boss = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw")
        for number, user, name in ((1, "zq", "Quimby, Zed"), (2, "ab", "Ames, Bo"), (3, "ab", "Burke, Al"),
                                   (4, "cd", "Dunn, Cy"), (5, "cd", "dunn,cy")):
            Person.objects.create(number=number, userID=user, userFullName=name)
        shared = dict(uffeVialID=10, country="Freedonia", eventDate="2019-06-00", recordedByID="zq")
        cls.open = make_sample(uffeID=1, scientificName="Aus bus", associatedTaxa="Oak", identificationByID="ab",
                               enteredByUser="cd", editedByUser="nobody", sex="2 f", uffeLabNotes="zebrawood",
                               fieldNotes="first line\n<b>second</b>", verbatimEventDate="vi.2019", **shared)
        cls.hidden = make_sample(uffeID=2, uffeIsPublic=0, scientificName="Occultus absconditus",
                                 associatedTaxa="Secret host", **shared)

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
            self.assertEqual(self.page(self.outsider, name, 10).status_code, 403)
        for user in (self.browser, self.insider, self.boss):
            self.assertEqual(self.vial(user).status_code, 200)

    def test_a_half_private_vial(self):
        response = self.vial()
        self.assertContains(response, "1 record in this vial")
        for word in ("Occultus", "Secret", "zebrawood", "Lab notes", "Not public", "Days until", "record-2",
                     "Not the same"):
            self.assertNotContains(response, word)
        for user in (self.insider, self.boss):
            response = self.vial(user)
            for word in ("2 records in this vial", "Occultus", "Secret host", "zebrawood", "Not public", "record-2"):
                self.assertContains(response, word)

    def test_a_value_that_differs_is_shown_at_each_beetle(self):
        context = self.vial(self.insider).context
        self.assertNotIn("Host or other species", dict(context["shared"]))
        self.assertEqual(dict(context["shared"])["Collected"], "June 2019")
        self.assertEqual([dict(b["differs"])["Host or other species"] for b in context["beetles"]], ["Oak", "Secret host"])
        self.assertContains(self.vial(self.insider), "Not the same for all beetles in this vial")
        self.assertEqual(dict(self.vial().context["shared"])["Host or other species"], "Oak")

    def test_names_dates_and_text(self):
        response = self.vial()
        for text in ("Quimby, Zed", "Ames, Bo or Burke, Al", "Dunn, Cy", "nobody", "June 2019", "vi.2019",
                     "first line\n&lt;b&gt;second&lt;/b&gt;"):
            self.assertContains(response, text)
        self.assertNotContains(response, "dunn,cy")

    def test_the_address_of_a_record_goes_to_its_vial(self):
        response = self.page(self.browser, "samples_record", 1)
        self.assertRedirects(response, "/samples/vial/10/#record-1", fetch_redirect_response=False)

    def test_a_private_record_answers_like_none(self):
        make_sample(uffeID=900, uffeVialID=20, uffeIsPublic=0)   # a vial of private samples only
        for name, private, missing in (("samples_record", 2, 3), ("samples_vial", 20, 21)):
            a, b = self.page(self.browser, name, private), self.page(self.browser, name, missing)
            self.assertEqual((a.status_code, b.status_code), (404, 404))
            self.assertNotIn("Location", a)
        self.assertEqual(self.page(self.insider, "samples_record", 2).status_code, 302)

    def test_a_huge_number_is_not_found(self):
        for name in ("samples_vial", "samples_record"):
            self.assertEqual(self.page(self.insider, name, int("9" * 30)).status_code, 404)

    def test_a_sample_without_a_vial_and_one_that_is_gone(self):
        make_sample(uffeID=7, scientificName="Solus unus", gone_since="2026-01-01T00:00:00Z")
        response = self.page(self.browser, "samples_record", 7)
        for text in ("Record 7", "Not in a vial", "Solus unus", "No longer at the lab", 'id="record-7"'):
            self.assertContains(response, text)


class UpdatesTests(VialCase):
    def add(self, kind, values=None, number=1):
        load, _ = Load.objects.get_or_create(file_name="made-up")
        Update.objects.create(load=load, table=Sample.LAB_TABLE, number=number, kind=kind, values=values or {})

    def test_only_added_is_not_shown(self):
        self.add("added")
        self.assertNotContains(self.vial(), 'data-testid="updates"')

    def test_what_it_was_and_became_without_what_is_private(self):
        self.add("added")
        self.add("updated", {"eventDate": ["2019-00-00", "2019-06-00"], "uffeLabNotes": ["oldnote", "zebrawood"]})
        self.add("updated", {"uffeIsPublic": [0, 1], "associatedOccurrences": [None, "UFFE_2"]})
        self.add("updated", {"locality": [None, "Secret place"]}, number=2)
        response = self.vial()
        for text in ('data-testid="updates"', "June 2019", "Collected on"):
            self.assertContains(response, text)
        for text in ("oldnote", "UFFE_2", "Secret place", "record 2"):
            self.assertNotContains(response, text)
        self.assertEqual(len(response.context["updates"]), 2)
        response = self.vial(self.insider)
        for text in ("oldnote", "UFFE_2", "Secret place", "record 2"):
            self.assertContains(response, text)

    def test_an_update_of_private_things_alone_leaves_no_trace(self):
        self.add("added")
        self.add("updated", {"uffeLabNotes": ["", "zebrawood"]})
        self.assertNotContains(self.vial(), 'data-testid="updates"')
        self.assertContains(self.vial(self.insider), 'data-testid="updates"')
