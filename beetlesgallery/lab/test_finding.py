"""Finding samples the way people from a lab type it: names in short, lists of numbers, typing mistakes, and a state by all of its names."""
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_DOWNLOAD, TAXONOMY_BROWSE
from beetlesgallery.beetles_app.models import AreaGrant

from . import browse
from .test_browse import BrowseCase
from .test_reading_list import said, without_tokens
from .test_table import rows_in
from .testing import make_sample, person


class NamesInShortTests(BrowseCase):
    def setUp(self):
        super().setUp()
        make_sample(id=1, vial=1, species="Fictus affinis")
        make_sample(id=2, vial=2, species="Novus affinis")
        make_sample(id=3, vial=3, scientificName="Fictilis affinis")   # not in our list
        make_sample(id=4, vial=4, species="Novus minor", identificationRemarks="or F. affinis")
        make_sample(id=5, vial=5, species="Fictus minor", locality="St. Fictus")
        make_sample(id=6, vial=6, species="Novus albus", locality="Fort minor")   # no name

    def test_a_genus_in_short(self):
        for text, expected in (("F. affinis", [4, 3, 1]), ("f. affinis", [4, 3, 1]), ("Fict. affinis", [3, 1]), ("Fictu. affinis", [1]),
                               ("N. affinis", [2]), ("affinis F. minor", [4]), ("F. minor", [5, 4]), ("F. minor mill", [])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_a_dot_somewhere_else(self):
        """Only before a word in small letters it is the beginning of a name."""
        for text, expected in (("St. Fictus", [5]), ("minor N.", []), ("F. 2017", [])):
            self.assertEqual(self.found(q=text), expected, text)


class NumbersTests(BrowseCase):
    def setUp(self):
        super().setUp()
        for number, vial in ((500, 10), (501, 10), (502, 11), (503, 12), (12, None)):
            make_sample(id=number, vial=vial)

    def test_several_numbers(self):
        for text, expected in (("11, 10", [502, 501, 500]), ("10 11", [502, 501, 500]), ("#11", [502]), ("#11;#500", [502, 500]), ("vial 10, vial 11", [502, 501, 500]),
                               ("vials 11,12", [503, 502]), ("UFFE 501, 12", [501, 12]), ("uffe_501 UFFE_502", [502, 501]), ("11,", [502]), ("12, 500", [503, 500, 12])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_the_vials_come_first(self):
        make_sample(id=10, vial=13)
        for text, expected in (("10", [501, 500, 10]), ("11, 10", [502, 501, 500, 10])):
            self.assertEqual(self.found(q=text), expected, text)

    def test_which_of_them_are_not_there(self):
        for text, missing in (("10, 98, 11, 99, 98", "98, 99"), ("vials 10, 500", "500"), ("uffe 500, 11", "11"), ("98 99", "98, 99")):
            page = self.get(self.browser, q=text)
            self.assertIn(f"Not found: {missing}.", said(page), text)
        for text in ("10, 500", "vials 10, 11", "10"):
            self.assertNotContains(self.get(self.browser, q=text), 'data-testid="no-vial"')

    def test_nobody_hears_of_a_private_one(self):
        before = without_tokens(self.get(self.browser, q="10, 98"))
        make_sample(id=700, vial=98, public=False)
        self.assertEqual(without_tokens(self.get(self.browser, q="10, 98")), before)
        self.assertNotIn("Not found", said(self.get(self.insider, q="10, 98")))

    def test_a_vial_that_was_looked_for_opens_at_the_top(self):
        """There it says which vial it is, and from where. A row of a longer list opens at its beetle."""
        page, top, beetle = self.get(self.browser, q="10"), reverse("samples_vial", args=[10]), f'{reverse("samples_vial", args=[10])}#record-501"'
        self.assertContains(page, f'href="{top}"')
        self.assertNotContains(page, beetle)
        for query in ({"q": "501"}, {}):
            self.assertContains(self.get(self.browser, **query), beetle)


class PlaceNameTests(BrowseCase):
    def setUp(self):
        super().setUp()
        for number, (country, state, day) in enumerate((
                ("Papua New Guinea", "Jiwaka Province", "2015"), ("Papua New Guinea", "Jiwaka Province", "2016"), ("PNG", "Jiwaka", "2014"),
                ("Papua New Guinea", "Gulf", ""), ("United States", "Florida", "2017"), ("Freedonia", "Jíwaka", "2018")), 1):
            make_sample(id=number, vial=number, country=country, stateProvince=state, eventDate=day)

    def test_one_entry_for_each(self):
        offered = self.get(self.browser).context["choices"]
        self.assertEqual(offered["country"], ["Freedonia", "Papua New Guinea", "United States"])
        self.assertEqual(offered["state"], ["Florida", "Gulf", "Jiwaka Province"])

    def test_it_finds_every_way_in_which_it_was_written(self):
        make_sample(id=7, vial=7, country="Chile")   # nobody wrote down the state: that is no "Province" either
        for query, expected in (({"state": "Jiwaka Province"}, [6, 3, 2, 1]), ({"state": "jiwaka"}, [6, 3, 2, 1]), ({"country": "PNG"}, [4, 3, 2, 1]),
                                ({"country": "Papua New Guinea", "state": "Jiwaka"}, [3, 2, 1]), ({"state": "Province"}, []), ({"country": "Nowhere"}, [])):
            self.assertEqual(self.found(**query), expected, query)

    def test_the_way_that_was_asked_for_is_the_one_in_the_list(self):
        page = self.get(self.browser, country="PNG", state="Jiwaka")
        self.assertContains(page, '<option value="PNG" selected>PNG</option>')
        self.assertContains(page, '<option value="Jiwaka" selected>Jiwaka</option>')
        self.assertEqual(page.context["choices"]["country"], ["Freedonia", "PNG", "United States"])
        self.assertEqual(page.context["choices"]["state"], ["Gulf", "Jiwaka"])
        self.assertContains(self.get(self.browser, state="Nowhere"), '<option value="Nowhere" selected>')

    def test_what_is_offered_below_a_name_in_small_letters(self):
        make_sample(id=7, vial=7, species="Fictus affinis"), make_sample(id=8, vial=8, species="Novus affinis")
        for asked in ({"genus": "fictus"}, {"genus": "Fictus"}):
            self.assertEqual(self.get(self.browser, **asked).context["choices"]["species"], ["Fictus affinis"], asked)

    def test_a_private_one_does_not_say_how_it_is_written(self):
        for number in range(10, 14):
            make_sample(id=number, vial=number, country="Freedonia", stateProvince="Florida State", public=False)
        self.assertEqual(self.get(self.browser).context["choices"]["state"], ["Florida", "Gulf", "Jiwaka Province"])
        self.assertEqual(self.get(self.insider).context["choices"]["state"], ["Florida State", "Gulf", "Jiwaka Province"])
        self.assertEqual(self.found(state="Florida State"), [5])

    def test_nor_does_it_take_longer_than_one_that_nobody_wrote(self):
        make_sample(id=20, vial=20, country="Sylvania", stateProvince="Secret", public=False)
        self.get(self.browser)
        for name, there in (("country", "Sylvania"), ("state", "Secret")):
            asked = []
            for said_as in (there, "Nowhere"):
                with CaptureQueriesContext(connection) as queries:
                    self.assertEqual(self.found(**{name: said_as}), [])
                asked.append(len(queries))
            self.assertEqual(*asked, name)

    def test_the_countries_of_a_species(self):
        found = browse.by_country(browse.narrow(rows := browse.Sample.objects.all(), {}, rows, True, self.boss)[0])
        self.assertEqual([(row["country"], row["samples"], row["first_day"].year, row["last_day"].year) for row in found],
                         [("Papua New Guinea", 4, 2014, 2016), ("Freedonia", 1, 2018, 2018), ("United States", 1, 2017, 2017)])
        for number, (country, day) in enumerate((("PNG", "2019"), ("PNG", ""), *[("Freedonia", "")] * 4), 11):   # more than each way of writing the other one, and fewer than both
            make_sample(id=number, country=country, eventDate=day)
        self.assertEqual([(row["country"], row["samples"], row["last_day"].year) for row in browse.by_country(browse.Sample.objects.all())],
                         [("Papua New Guinea", 6, 2019), ("Freedonia", 5, 2018), ("United States", 1, 2017)])


class DidYouMeanTests(BrowseCase):
    def setUp(self):
        super().setUp()
        make_sample(id=1, vial=1, species="Fictus affinis", country="Freedonia", recordedBy="Doe, Jane", eventDate="2017")
        make_sample(id=2, vial=2, species="Occultus absconditus", country="Secretland", public=False)

    def meant(self, user=None, **query):
        page = self.get(user or self.browser, **query)
        self.assertEqual(page.context["lines"], [])
        return page.context["meant"] if page.context["among_meant"] else ""

    def test_a_typing_mistake(self):
        for text, meant in (("fictus afinis", "fictus affinis"), ("Fictsu affinis", "Fictus affinis"), ("affinis freedonai 2017", "affinis Freedonia 2017"),
                            ("ficuts, afinis", "Fictus affinis"),
                            ("fict afinis", "fict affinis"), ("something else", ""), ("zz", "")):   # "fict" is a part of a word that is there
            self.assertEqual(self.meant(q=text), meant, text)
        self.assertEqual(self.get(self.browser, q="something else").context["meant"], "")   # not the same once more

    def test_one_click_away(self):
        page = self.get(self.browser, q="fictus afinis", country="Freedonia")
        self.assertContains(page, '<a href="?q=fictus+affinis&amp;country=Freedonia"')
        self.assertIn("Did you mean fictus affinis ?", said(page).replace("affinis?", "affinis ?"))
        self.assertFalse(self.meant(q="fictus afinis", country="Sylvania"))   # there it finds nothing either

    def test_not_what_is_only_in_a_private_one(self):
        self.assertFalse(self.meant(q="ocultus"))
        self.assertEqual(self.meant(self.insider, q="ocultus"), "Occultus")

    def test_not_next_to_a_list(self):
        """Then nobody has to look for it either."""
        make_sample(id=3, vial=3, locality="Afinis")
        for text in ("affinis", "afinis"):
            page = self.get(self.browser, q=text)
            self.assertNotContains(page, "did-you-mean")
            self.assertFalse(page.context["meant"], text)


class ListTests(BrowseCase):
    def test_what_is_only_among_the_removed_ones(self):
        make_sample(id=1, vial=1, species="Fictus affinis", gone_since="2020-01-01T00:00Z")
        make_sample(id=2, vial=2, species="Novus minor")
        link = '<a href="?q=affinis&amp;removed=1" class="underline hit-area" data-testid="among-removed">'
        self.assertContains(self.get(self.insider, q="affinis"), link)
        for user, text in ((self.insider, "alius"), (self.insider, "minor"), (self.browser, "affinis")):
            self.assertNotContains(self.get(user, q=text), "among-removed")

    def test_everybody_who_collected_it(self):
        make_sample(id=1, vial=1, recordedBy="Doe, Jane", associatedCollectors="Roe, Rick; Poe, Ann")
        make_sample(id=2, vial=2, recordedBy="Doe, Jane")
        page = said(self.get(self.browser))
        self.assertIn("Doe, Jane with Roe, Rick; Poe, Ann", page)
        self.assertEqual(page.count("with Roe"), 1)

    def test_the_table_has_the_same_rows(self):
        make_sample(id=1, vial=1, country="Freedonia", stateProvince="North Province")
        make_sample(id=2, vial=2, country="Freedonia", stateProvince="North")
        taker = person("taker", SAMPLES_DOWNLOAD)
        self.client.force_login(taker)
        table = rows_in(b"".join(self.client.get(reverse("samples_table"), {"state": "North"}).streaming_content))
        self.assertEqual([row["catalogNumber"] for row in table], [2, 1])

    def test_the_page_of_a_species_counts_like_the_list(self):
        for number, country in ((1, "United States"), (2, "USA"), (3, "USA")):
            make_sample(id=number, vial=number, species="Fictus affinis", country=country)
        AreaGrant.objects.create(user=self.browser, area=TAXONOMY_BROWSE)
        self.client.force_login(self.browser)
        page = self.client.get(reverse("species_page", args=["made-up Fictus affinis"]), {"panel": "1"})
        self.assertContains(page, "?species=Fictus+affinis&amp;country=USA")
        self.assertIn("USA 3 samples", said(page))
        self.assertEqual(self.found(species="Fictus affinis", country="USA"), [3, 2, 1])
