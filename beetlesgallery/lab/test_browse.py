"""The list of samples: search, filters, order, and that a private sample gives no hint of itself."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE

from .models import Person
from .testing import make_name, make_sample, person


class BrowseCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.outsider = person("outsider")
        cls.browser = person("browser", SAMPLES_BROWSE)
        cls.insider = person("insider", SAMPLES_PRIVATE)
        cls.boss = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw")

    def get(self, user, **query):
        self.client.force_login(user)
        return self.client.get(reverse("samples"), query)

    def found(self, user=None, **query):
        """The record numbers in the list, in their order."""
        response = self.get(user or self.browser, **query)
        self.assertEqual(response.status_code, 200)
        return [line["sample"].uffeID for line in response.context.get("lines", [])]


class SearchTests(BrowseCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        oak = make_name("Inventus quercinus Nobody, 1900", taxonRank="species", taxonGenus="Inventus",
                        taxonTribe="Inventini", taxonSubfamily="Inventinae")
        Person.objects.create(number=1, userID="zq", userFullName="Quimby, Zed")
        cls.a = make_sample(uffeID=11, uffeVialID=500, taxonID=oak.taxonID, scientificName=oak.scientificName,
                            country="Freedonia", stateProvince="North", county="Acorn", locality="Old Mill",
                            recordedBy="Doe, Jane; Roe, Rick", associatedTaxa="Quercus alba", uffeProject="Oaks",
                            samplingProtocol="Trapping", storageOrCultureMedium="ethanol", eventDate="2019-06-00",
                            uffeFieldVial="FV7")
        cls.b = make_sample(uffeID=12, uffeVialID=600, scientificName="Fictus minor", country="Sylvania",
                            stateProvince="South", recordedByID="zq", associatedTaxa="Pinus", uffeProject="Pines",
                            samplingProtocol="flying", storageOrCultureMedium="pin", eventDate="2017-01-05",
                            latestDateCollected="2018-02-00")
        cls.c = make_sample(uffeID=500, scientificName="Alius sp", country="not recorded")

    def test_each_filter(self):
        for query, expected in (
                ({"name": "Inventus quercinus"}, [11]), ({"name": "inventus"}, [11]), ({"name": "Inventini"}, [11]),
                ({"name": "Fictus minor"}, [12]), ({"country": "Freedonia"}, [11]), ({"state": "South"}, [12]),
                ({"collector": "Roe, Rick"}, [11]), ({"collector": "Quimby"}, [12]), ({"host": "quercus"}, [11]),
                ({"project": "Pines"}, [12]), ({"protocol": "Trapping"}, [11]), ({"kept": "pin"}, [12]),
                ({"from": "2019"}, [11]), ({"until": "2017"}, [12]), ({"from": "2018-02-10", "until": "2018"}, [12]),
                ({"from": "2019-06-30", "until": "2019-07"}, [11]), ({"from": "2019-07-01"}, [])):
            with self.subTest(**query):
                self.assertEqual(self.found(**query), expected)

    def test_a_date_that_is_none_is_said_and_left_out(self):
        response = self.get(self.browser, **{"from": "last year"})
        self.assertContains(response, "write a year")
        self.assertEqual(len(response.context["lines"]), 3)

    def test_a_number_finds_the_vial_first_and_the_record(self):
        self.assertEqual(self.found(q="500"), [11, 500])
        self.assertEqual(self.found(q="500", sort="oldest"), [11, 500])
        for text in ("Vial 500", "vial_500"):
            self.assertEqual(self.found(q=text), [11], text)
        for text in ("UFFE 500", "UFFE_500"):
            self.assertEqual(self.found(q=text), [500], text)

    def test_words_in_any_order_and_anywhere(self):
        for text in ("acorn quercinus", "Quercinus ACORN", "mill inventini doe", "freedonia FV7 oaks"):
            self.assertEqual(self.found(q=text), [11], text)
        self.assertEqual(self.found(q="quimby pinus"), [12])
        self.assertEqual(self.found(q="acorn pinus"), [])
        for text, expected in (("freedonia 2019", [11]), ("2018 pinus", [12]), ("freedonia 2018", [])):   # the year
            self.assertEqual(self.found(q=text), expected, text)

    def test_a_huge_number_finds_nothing(self):
        for text in ("9" * 30, "vial " + "9" * 30):
            response = self.get(self.browser, q=text)
            self.assertContains(response, "Nothing found")
        self.assertEqual(self.found(page="9" * 30), self.found())

    def test_sorting(self):
        for sort, expected in (("newest", [12, 11, 500]), ("oldest", [11, 12, 500]), ("species", [500, 12, 11]),
                               ("collected", [11, 12, 500]), ("country", [11, 12, 500]), ("nonsense", [12, 11, 500])):
            with self.subTest(sort):
                self.assertEqual(self.found(sort=sort), expected)

    def test_counts_and_a_way_to_clear(self):
        response = self.get(self.browser, country="Freedonia")
        self.assertEqual(response.context["counts"], {"samples": 1, "vials": 1})
        self.assertContains(response, "Clear all")
        self.assertContains(self.get(self.browser, q="nothing at all"), "Clear the search")

    def test_species_in_italics_without_the_author(self):
        self.assertContains(self.get(self.browser, q="quercinus"), "<i>Inventus quercinus</i> Nobody, 1900")


class PagingTests(BrowseCase):
    def test_fifty_a_page_and_the_search_stays_in_the_address(self):
        for number in range(1, 56):
            make_sample(uffeID=number, uffeVialID=number, country="Freedonia")
        make_sample(uffeID=99, country="Sylvania")
        response = self.get(self.browser, country="Freedonia", sort="oldest")
        self.assertEqual(len(response.context["lines"]), 50)
        self.assertContains(response, "?country=Freedonia&amp;sort=oldest&amp;page=2")
        self.assertEqual(self.found(country="Freedonia", sort="oldest", page="2"), [51, 52, 53, 54, 55])


class WhoSeesTheListTests(BrowseCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.open = make_sample(uffeID=1, uffeVialID=10, country="Freedonia", uffeLabNotes="zebrawood")
        cls.hidden = make_sample(
            uffeID=2, uffeVialID=20, uffeIsPublic=0, country="Secretland", stateProvince="Hidden State",
            scientificName="Occultus absconditus", recordedBy="Unseen, Ursula", associatedTaxa="Secret host",
            uffeProject="Secret project", samplingProtocol="secret trap", storageOrCultureMedium="secret jar")

    def test_who_may_open_it(self):
        self.assertEqual(self.client.get(reverse("samples")).status_code, 302)
        self.assertEqual(self.get(self.outsider).status_code, 403)
        self.assertEqual(self.found(self.browser), [1])
        self.assertEqual(self.found(self.insider), [2, 1])
        self.assertEqual(self.found(self.boss), [2, 1])

    def test_no_hint_of_a_private_sample(self):
        response = self.get(self.browser)
        self.assertEqual(response.context["counts"], {"samples": 1, "vials": 1})
        for name in ("Secret", "Hidden State", "Occultus", "Unseen", "zebrawood", "Lab notes", "not public"):
            self.assertNotContains(response, name)
        self.assertContains(self.get(self.insider), "Secret project")

    def test_no_search_or_filter_reaches_it(self):
        for query in ({"q": "20"}, {"q": "vial 20"}, {"q": "UFFE 2"}, {"q": "Occultus"}, {"q": "zebrawood"},
                      {"country": "Secretland"}, {"collector": "Unseen"}, {"name": "Occultus"}):
            with self.subTest(**query):
                self.assertEqual(self.found(**query), [])
        self.assertEqual(self.found(self.insider, q="zebrawood"), [1])

    def test_only_not_public(self):
        self.assertEqual(self.found(self.insider, private="1"), [2])
        self.assertContains(self.get(self.insider, private="1"), 'data-testid="not-public"')
        response = self.get(self.browser, private="1")
        self.assertEqual([line["sample"].uffeID for line in response.context["lines"]], [1])
        self.assertNotContains(response, "not public")

    def test_nothing_that_may_be_seen_looks_like_nothing_loaded(self):
        self.open.delete()
        self.assertContains(self.get(self.browser), "No samples yet")
