"""What a second look at Samples found, about the search: a species with its author, a country by all of its names, and a year alone."""
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .test_browse import BrowseCase
from .test_reading_list import said, without_tokens
from .testing import make_sample, make_species


class SearchCase(BrowseCase):
    def questions(self, text):
        """How many questions the page asks the database for this search."""
        self.get(self.browser, q=text)
        with CaptureQueriesContext(connection) as made:
            self.client.get(reverse("samples"), {"q": text})
        return len(made)


class AuthorTests(SearchCase):
    """The list says who described a species, so people type that too, or copy it. What is written about a sample hardly ever does."""

    def setUp(self):
        super().setUp()
        for name, author, more in (
                ("Fictus minor", "(Nobody, 1900)", {}), ("Fictus abietis", "Nobody & Somebody, 1912", {}), ("Novus minor", None, {}),
                ("Fictus abietis minimus", "Anybody, 1950", {"species": "abietis", "subspecies": "minimus"}),
                ("Fictus albus albus", "Nóbody de Example, 1901", {"species": "albus", "subspecies": "albus"})):
            make_species(name, scientific_name_authority=author, **more)
        for number, name, when in ((1, "Fictus minor", "2019-06"), (2, "Fictus minor", "1900"), (3, "Fictus abietis", "2019-07"),
                                   (4, "Fictus abietis minimus", ""), (5, "Fictus albus albus", "")):
            make_sample(id=number, vial=number, species=name, eventDate=when)
        make_sample(id=6, vial=6, species="Novus minor", recordedBy="Nobody, Ann", eventDate="2019")

    def test_all_of_that_species(self):
        for text in ("Fictus minor (Nobody, 1900)", "fictus minor nobody 1900", "Fictus minor Nobody", "Fictus minor (Nobody", "Fictus minor 1900",
                     "Fictus minor, (Nobody, 1900),", "F. minor (Nobody, 1900)"):
            self.assertEqual(self.found(q=text), [2, 1], text)

    def test_two_authors_or_only_the_first(self):
        for text in ("Fictus abietis Nobody & Somebody, 1912", "Fictus abietis Nobody and Somebody 1912", "Fictus abietis Nobody", "Fictus abietis Nobody, 1912"):
            self.assertEqual(self.found(q=text), [4, 3], text)

    def test_a_subspecies(self):
        """Some species are in our list only as the subspecies that has the same name."""
        for text, expected in (("Fictus abietis minimus Anybody, 1950", [4]), ("Fictus abietis Anybody, 1950", []),
                               ("Fictus albus albus Nóbody de Example, 1901", [5]), ("Fictus albus Nobody de Example", [5])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_another_year_is_when_it_was_collected(self):
        for text, expected in (("Fictus minor 2019", [1]), ("Fictus minor (Nobody, 1900) 2019", [1]), ("Fictus minor Nobody June 2019", [1]),
                               ("Fictus minor (Nobody, 1900) 2018", []), ("2019 Fictus minor (Nobody, 1900)", [1]), ("Fictus minor 1912", [])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_somebody_else_is_still_looked_for(self):
        """Who described a species is not searched: Nobody collected one beetle, and has described many."""
        for text, expected in (("Nobody", [6]), ("minor Nobody", [6]), ("Novus minor Nobody", [6]), ("Fictus Nobody", []), ("Fictus minor Somebody", []),
                               ("Fictus minor Nob", []), ("Fictus minor mill Nobody", [])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_the_filter_too(self):
        self.assertEqual(self.found(species="Fictus minor (Nobody, 1900)"), [2, 1])

    def test_at_the_most_one_question_more(self):
        self.assertEqual(self.questions("Fictus minor"), self.questions("Fictus"))
        self.assertLessEqual(self.questions("Fictus minor (Nobody, 1900)"), self.questions("Fictus") + 1)


class CountryTests(SearchCase):
    def setUp(self):
        super().setUp()
        for number, (country, state, place) in enumerate((
                ("United States", "Florida", "Example Creek"), ("USA", "Georgia", "Example Creek"), ("Georgia", "", ""), ("Papua New Guinea", "", ""),
                ("PNG", "", ""), ("Guinea", "", ""), ("England", "", ""), ("United Kingdom", "Scotland", ""), ("Brazil", "Rio de Janeiro", ""),
                ("Costa Rica", "", "La Muestra"), ("U.S. Virgin Islands", "", ""), ("Australia", "New South Wales", "")), 1):
            make_sample(id=number, vial=number, country=country, stateProvince=state, locality=place, eventDate="2019")
        make_sample(id=20, vial=20, species="Fictus musanus", locality="Dukula")   # "usa" and "uk"

    def test_by_all_of_its_names(self):
        for expected, texts in (([2, 1], ("USA", "usa", "US", "United States", "united states of america", "USA 2019")),
                                ([8, 7], ("UK", "United Kingdom", "Great Britain")), ([5, 4], ("PNG", "Papua New Guinea", "papua new guinea, 2019")),
                                ([11], ("US Virgin Islands", "Virgin Islands (US)"))):
            for text in texts:
                self.assertEqual(self.found(q=text), expected, text)

    def test_with_other_words(self):
        for text, expected in (("Florida, United States", [1]), ("Florida USA", [1]), ("Example Creek USA 2019", [2, 1]), ("USA 2018", []), ("USA Fictus", []),
                               ("Georgia", [3, 2]), ("Georgia, USA", [2])):   # a state and a country
            self.assertEqual(self.found(q=text), expected, text)

    def test_never_in_the_middle_of_a_word(self):
        make_sample(id=21, vial=21, occurrenceRemarks="sent to the USA, in May")
        self.assertEqual(self.found(q="USA"), [21, 2, 1])
        self.assertEqual((self.found(q="musan"), self.found(q="duk")), ([20], [20]))   # any other word still can be a part of one

    def test_words_that_only_look_like_a_country(self):
        """In a list of codes "de" is Germany, "la" is Laos and "in" is India."""
        for text, expected in (("Rio de Janeiro", [9]), ("La Muestra", [10]), ("Guinea", [6, 4]), ("New Guinea", [4]), ("de", [20, 9]), ("la", [20, 11, 10, 8, 7]),
                               ("in", [20, 11, 8, 6, 4])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_a_part_of_a_country_is_not_all_of_it(self):
        for text, expected in (("Scotland", [8]), ("England", [7]), ("(England)", []), ("New South Wales", [12]), ("Northern Ireland", [])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_a_private_one_gives_no_hint(self):
        before = [without_tokens(self.get(self.browser, q=text)) for text in ("USA", "Chile", "Lao PDR")]
        for number, country in ((30, "U.S.A."), (31, "Chile"), (32, "Laos")):
            make_sample(id=number, vial=number, country=country, public=False)
        self.assertEqual([without_tokens(self.get(self.browser, q=text)) for text in ("USA", "Chile", "Lao PDR")], before)
        self.assertEqual([self.found(self.insider, q=text) for text in ("USA", "Chile", "Lao PDR")], [[30, 2, 1], [31], [32]])

    def test_a_question_or_two_more(self):
        one = self.questions("Freedonia")   # nothing here has that
        for text, more in (("Chile", 1), ("Chile, Peru", 1), ("Example Creek Chile", 2)):   # with three words it can be a species with its author
            self.assertLessEqual(self.questions(text), one + more, text)
        make_sample(id=30, vial=30, country="Chile", public=False)
        self.assertEqual(self.questions("Chile"), self.questions("Peru"))   # neither is there, for this person


class YearAloneTests(SearchCase):
    """A number alone is that of a vial or a record. When there is none, it was most likely a year."""

    def setUp(self):
        super().setUp()
        for number, when, country in ((1, "2015-06", "Freedonia"), (2, "2014/2016", "Sylvania"), (3, "2017", "Freedonia")):
            make_sample(id=number, vial=number, eventDate=when, country=country)
        make_sample(id=4, vial=4, eventDate="2015-07-01", public=False)
        make_sample(id=5, vial=5, eventDate="2001", public=False)

    def test_the_samples_of_that_year_instead_of_nothing(self):
        for user, line, expected in ((self.browser, "No public vial has this number.", [2, 1]), (self.insider, "There is no vial 2015.", [4, 2, 1])):
            page = self.get(user, q="2015")
            self.assertIn(f"{line} {len(expected)} samples collected in 2015", said(page))
            self.assertContains(page, '<a href="?from=2015&amp;until=2015" class="btn-secondary h-11">')
            self.assertNotContains(page, "Nothing found")
            self.assertEqual(self.found(user, **{"from": "2015", "until": "2015"}), expected)   # as many as it says

    def test_the_filters_stay(self):
        page = self.get(self.browser, q="2015", country="Freedonia", sort="oldest")
        self.assertIn("1 sample collected in 2015", said(page))
        self.assertContains(page, '"?country=Freedonia&amp;sort=oldest&amp;from=2015&amp;until=2015"')
        page = self.get(self.browser, q="2015", country="Sylvania", **{"from": "2017", "until": "2017"})
        self.assertContains(page, '"?country=Sylvania&amp;from=2015&amp;until=2015"')

    def test_nothing_from_that_year(self):
        for user, text in ((self.browser, "2001"), (self.browser, "1999"), (self.browser, "vial 2015"), (self.browser, "UFFE 2015"), (self.insider, "1999")):
            page = self.get(user, q=text)
            self.assertContains(page, "Nothing found")
            self.assertNotContains(page, "as-a-year", msg_prefix=text)

    def test_the_vial_is_there(self):
        """Then the list is about that one, and the year is only a line above it."""
        make_sample(id=6, vial=2015, country="Sylvania")
        page = self.get(self.browser, q="2015")
        self.assertEqual([line["sample"].pk for line in page.context["lines"]], [6])
        self.assertIn("Samples collected in 2015", said(page))
        self.assertNotContains(page, 'class="btn-secondary h-11">2')
        self.assertContains(self.get(self.browser, q="2015", country="Freedonia"), "Nothing found")   # it is there, but not in this country

    def test_a_vial_that_was_removed(self):
        """Then it is one of the two, so the page leads to both of them."""
        make_sample(id=6, vial=2015, gone_since="2020-01-01T00:00Z")
        page = self.get(self.insider, q="2015")
        self.assertIn("Everything in vial 2015 was removed. 3 samples collected in 2015 But there is something among the samples that were removed .", said(page))
        self.assertContains(page, '<p class="mt-3 text-sm text-gray-700">But there is')   # below the others, and not in the middle
        self.assertNotContains(page, "Nothing found")
        self.assertIn("No public vial has this number. 2 samples collected in 2015", said(self.get(self.browser, q="2015")))
        self.assertNotContains(self.get(self.browser, q="2015"), "removed")

    def test_the_address_means_what_it_did(self):
        """A download, or an edit of all of them, is of what the list shows."""
        self.assertEqual(self.found(q="2015"), [])
        self.client.force_login(self.boss)
        self.assertRedirects(self.client.get(reverse("samples_edit_all"), {"q": "2015"}), f"{reverse('samples')}?q=2015", fetch_redirect_response=False)

    def test_no_question_more(self):
        self.assertLessEqual(self.questions("2015"), 10)
