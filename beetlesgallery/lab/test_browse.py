"""The list of samples: search, filters, order, and that a private sample gives no hint of itself."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import browse, views
from .models import Name, Project, Vial
from .testing import make_sample, make_species, person
from .visible import visible_samples, with_everything


class BrowseCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.browser = person("browser", SAMPLES_BROWSE)
        self.insider = person("insider", SAMPLES_PRIVATE)
        self.boss = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw")

    def get(self, user, **query):
        self.client.force_login(user)
        return self.client.get(reverse("samples"), query)

    def found(self, user=None, **query):
        """The record numbers in the list, in their order."""
        response = self.get(user or self.browser, **query)
        self.assertEqual(response.status_code, 200)
        return [line["sample"].pk for line in response.context.get("lines", [])]


class SearchTests(BrowseCase):
    def setUp(self):
        super().setUp()
        make_species("Inventus quercinus", genus="Inventus", tribe="Inventini", subfamily="Inventinae",
                     scientific_name_authority="Nobody, 1900")
        self.oaks = Project.objects.create(name="Oaks")
        make_sample(id=11, vial=500, species="Inventus quercinus", country="Freedonia", stateProvince="North",
                    county="Acorn", locality="Old Mill", recordedBy="Doe, Jane; Roe, Rick",
                    associatedTaxa="Quercus alba", project=self.oaks, samplingProtocol="Trapping",
                    preparations="ethanol", eventDate="2019-06", fieldNumber="FV7")
        make_sample(id=12, vial=600, scientificName="Fictus minor", country="Sylvania", stateProvince="South",
                    associatedCollectors="Quimby, Zed", associatedTaxa="Pinus", samplingProtocol="flying",
                    preparations="pin", eventDate="2017-01-05/2018-02")
        make_sample(id=500)

    def test_each_filter(self):
        for query, expected in (
                ({"subfamily": "Inventinae"}, [11]), ({"tribe": "Inventini"}, [11]), ({"genus": "inventus"}, [11]),
                ({"species": "Inventus quercinus"}, [11]), ({"species": "quercinus"}, [11]),
                ({"identification": "unlisted"}, [12]), ({"identification": "none"}, [500]),
                ({"country": "Freedonia"}, [11]), ({"state": "South"}, [12]), ({"collector": "Roe, Rick"}, [11]),
                ({"collector": "Quimby"}, [12]), ({"host": "quercus"}, [11]), ({"project": str(self.oaks.pk)}, [11]),
                ({"project": "nonsense"}, []), ({"protocol": "Trapping"}, [11]), ({"kept": "pin"}, [12]),
                ({"from": "2019"}, [11]), ({"until": "2017"}, [12]), ({"from": "2018-02-10", "until": "2018"}, [12]),
                ({"from": "2019-06-30", "until": "2019-07"}, [11]), ({"from": "2019-07-01"}, [])):
            with self.subTest(**query):
                self.assertEqual(self.found(**query), expected)

    def test_a_species_of_our_list_is_not_another_that_begins_the_same(self):
        """It is that one with its subspecies. A part of a name finds everything with it."""
        for number, name in ((21, "Fictus pini"), (22, "Fictus pini minimus"), (23, "Fictus pinicola")):
            make_sample(id=number, species=name)
        for said, expected in (("Fictus pini", [22, 21]), (" fictus  PINI ", [22, 21]), ("Fictus pini minimus", [22]), ("Fictus pinicola", [23]),
                               ("pini", [23, 22, 21]), ("Fictus pin", [23, 22, 21]), ("Fictus pinus", [])):
            self.assertEqual(self.found(species=said), expected, said)

    def test_a_date_that_is_none_is_said_and_nothing_is_listed(self):
        response = self.get(self.browser, **{"from": "last year"})
        self.assertContains(response, "Write it like 14 Jun 2019.")
        self.assertNotIn("sample-list", response.content.decode())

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
        self.assertEqual(self.found(q="fictus"), [12])   # a name that is not in our list
        self.assertEqual(self.found(q="acorn pinus"), [])
        for text, expected in (("freedonia 2019", [11]), ("2018 pinus", [12]), ("freedonia 2018", [])):   # the year
            self.assertEqual(self.found(q=text), expected, text)

    def test_very_many_words(self):
        rows = visible_samples(self.browser)
        joins = [str(browse.search(rows, words, False).query).count(" JOIN ") for words in ("mill", "mill doe acorn oaks")]
        self.assertEqual(joins[0], joins[1])   # with a join for each word, the database soon needs minutes
        for words, said in (("mill " * browse.MOST_WORDS, []),
                            ("mill " * browse.MOST_WORDS + "pinus", ["Only the first 20 words were searched for."])):
            context = self.get(self.browser, q=words).context
            self.assertEqual(([line["sample"].pk for line in context["lines"]], context["problems"]), ([11], said))

    def test_a_huge_number_finds_nothing(self):
        for huge in ("9" * 12, "9" * 30, "9" * 5000):
            for query in ({"q": huge}, {"q": f"vial {huge}"}, {"event": huge}, {"project": huge}, {"name": huge}):
                self.assertContains(self.get(self.browser, **query), "Nothing found")
            self.assertEqual(self.found(page=huge), self.found())

    def test_sorting(self):
        for sort, expected in (("newest", [12, 11, 500]), ("oldest", [11, 12, 500]), ("species", [12, 11, 500]),
                               ("collected", [11, 12, 500]), ("country", [11, 12, 500]), ("nonsense", [12, 11, 500])):
            with self.subTest(sort):
                self.assertEqual(self.found(sort=sort), expected)

    def test_counts_and_a_way_to_clear(self):
        response = self.get(self.browser, country="Freedonia")
        self.assertEqual(response.context["counts"], {"samples": 1, "vials": 1})
        self.assertContains(response, "Clear all")
        self.assertContains(self.get(self.browser, q="nothing at all"), "Clear the search")

    def test_species_of_our_list_and_names_that_are_not_in_it(self):
        response = self.get(self.browser)
        self.assertContains(response, f'href="{reverse("taxonomy_browser")}?species=made-up%20Inventus%20quercinus"')
        self.assertContains(response, '<i>Inventus quercinus</i> <span class="font-normal text-gray-500">Nobody, 1900</span></a>')
        self.assertContains(response, "<i>Fictus minor</i>")
        self.assertContains(response, "not in our list<", count=1)
        self.assertContains(response, "Not identified")

    def test_only_a_genus_is_known(self):
        make_sample(id=13, species="Inventus sp. undetermined")
        self.assertContains(self.get(self.browser, q="13"), "<i>Inventus</i> sp. undetermined")
        self.assertNotIn("Inventus sp. undetermined", self.get(self.browser).context["choices"]["species"])

    def test_the_choices_narrow_each_other(self):
        offered = self.get(self.browser, country="Freedonia").context["choices"]
        self.assertEqual(offered["state"], ["North"])
        self.assertEqual(offered["genus"], ["Inventus"])
        self.assertEqual(offered["collector"], ["Doe, Jane", "Quimby, Zed", "Roe, Rick"])
        self.assertEqual(offered["project"], [(str(self.oaks.pk), "Oaks")])

    def test_one_collecting_event(self):
        make_sample(id=14, vial=501, country="Freedonia")
        event = make_sample(id=15, vial=502, locality="Ford", eventDate="2020-03-04").vial.event
        other = make_sample(id=16, vial=503)
        other.vial.event = event
        other.vial.save()
        response = self.get(self.browser, event="16")
        self.assertEqual([line["sample"].pk for line in response.context["lines"]], [16, 15])
        self.assertContains(response, "Ford, 4 Mar 2020")
        self.assertContains(response, 'name="event" value="16"')   # it stays when another filter is applied

    def test_all_samples_with_a_name_of_the_lab(self):
        """The way from the page Names to the samples behind a name."""
        name = Name.objects.create(id=77, name="Fictus minorr")
        make_sample(id=17, name=name, scientificName="Fictus minorr")
        make_sample(id=18, name=name, scientificName="Fictus minorr", public=False)
        self.assertEqual((self.found(name="77"), self.found(self.insider, name="77"), self.found(name="78"), self.found(name="x")),
                         ([17], [18, 17], [], []))
        response = self.get(self.browser, name="77")
        self.assertContains(response, "Name at the lab: <strong>Fictus minorr</strong>")
        self.assertContains(response, 'name="name" value="77"')   # it stays when another filter is applied
        hidden = make_sample(id=19, name=Name.objects.create(id=78, name="Occultus absconditus"), public=False)
        self.assertNotContains(self.get(self.browser, name="78"), "Occultus")
        self.assertContains(self.get(self.insider, name="78"), "Occultus absconditus")
        self.assertEqual(hidden.pk, 19)

    def test_a_copy_is_loaded_in_between(self):
        """The list is made with several queries. A sample that is not public any more after the first one is left out."""
        def hide_one(samples):
            Vial.objects.filter(number=500).update(public_from=None)
            return with_everything(samples)

        with mock.patch.object(views, "with_everything", hide_one):
            self.assertEqual(self.found(), [12, 500])

    def test_as_many_queries_for_many_rows_as_for_few(self):
        self.client.force_login(self.insider)

        def queries():
            with CaptureQueriesContext(connection) as made:
                self.client.get(reverse("samples"), {"q": "freedonia"})
            return len(made)

        queries()
        few = queries()
        for number in range(20):
            make_sample(id=2000 + number, vial=700 + number, species=f"Inventus number{number}", country="Freedonia")
        queries()   # the first look after new species asks for the list again
        self.assertEqual(queries(), few)


class PagingTests(BrowseCase):
    def test_fifty_a_page_and_the_search_stays_in_the_address(self):
        for number in range(1, 56):
            make_sample(id=number, vial=number, country="Freedonia")
        make_sample(id=99, country="Sylvania")
        response = self.get(self.browser, country="Freedonia", sort="oldest")
        self.assertEqual(len(response.context["lines"]), 50)
        self.assertContains(response, "?country=Freedonia&amp;sort=oldest&amp;page=2")
        self.assertEqual(self.found(country="Freedonia", sort="oldest", page="2"), [51, 52, 53, 54, 55])
        chips = self.get(self.browser, country="Freedonia", sort="oldest", page="2").context["chips"]
        self.assertEqual([chip["without"] for chip in chips], ["sort=oldest"])   # another list begins at its first page


class WhoSeesTheListTests(BrowseCase):
    def setUp(self):
        super().setUp()
        self.open = make_sample(id=1, vial=10, country="Freedonia", labNotes="zebrawood", locality="Old Mill")
        self.hidden = make_sample(
            id=2, vial=20, public=False, country="Secretland", stateProvince="Hidden State",
            species="Occultus absconditus", recordedBy="Unseen, Ursula", associatedTaxa="Secret host",
            project="Secret project", samplingProtocol="secret method", preparations="secret jar", eventDate="1999")

    def test_who_may_open_it(self):
        self.assertEqual(self.client.get(reverse("samples")).status_code, 302)
        self.assertEqual(self.get(self.user).status_code, 403)
        self.assertEqual(self.found(self.browser), [1])
        self.assertEqual(self.found(self.insider), [2, 1])
        self.assertEqual(self.found(self.boss), [2, 1])

    def test_no_hint_of_a_private_sample(self):
        response = self.get(self.browser)
        self.assertEqual(response.context["counts"], {"samples": 1, "vials": 1})
        for name in ("Secret", "secret", "Hidden State", "Occultus", "Madeupini", "Unseen", "zebrawood", "Lab notes",
                     "not public"):
            self.assertNotContains(response, name)
        self.assertContains(self.get(self.insider), "Secret project")

    def test_no_search_or_filter_reaches_it(self):
        project = str(self.hidden.vial.project_id)
        for query in ({"q": "20"}, {"q": "vial 20"}, {"q": "UFFE 2"}, {"q": "Occultus"}, {"q": "zebrawood"},
                      {"q": "1999"}, {"country": "Secretland"}, {"collector": "Unseen"}, {"genus": "Occultus"},
                      {"project": project}, {"event": "2"}, {"from": "1999", "until": "1999"}):
            with self.subTest(**query):
                response = self.get(self.browser, **query)
                self.assertEqual(response.context["counts"], {"samples": 0, "vials": 0})
                for name in ("Secret project", "Hidden State"):
                    self.assertNotContains(response, name)
        self.assertEqual(self.found(self.insider, q="zebrawood"), [1])

    def test_an_event_of_public_and_private_vials(self):
        self.hidden.vial.event = self.open.vial.event
        self.hidden.vial.save()
        self.assertEqual(self.found(event="1"), [1])
        self.assertEqual(self.found(event="2"), [])   # asking by the private record finds nothing
        self.assertEqual(self.found(self.insider, event="2"), [2, 1])

    def test_only_not_public(self):
        self.open.vial.__class__.objects.filter(pk=self.open.vial_id).update(
            public_from=timezone.now().date() + timedelta(days=3))
        self.assertEqual(self.found(self.insider, private="1"), [2, 1])
        self.assertContains(self.get(self.insider, private="1"), 'data-testid="not-public"')
        self.assertEqual(self.found(), [])

    def test_the_filter_for_not_public_is_only_for_who_sees_them(self):
        response = self.get(self.browser, private="1")
        self.assertEqual([line["sample"].pk for line in response.context["lines"]], [1])
        self.assertNotContains(response, "not public")

    def test_nothing_that_may_be_seen_looks_like_nothing_loaded(self):
        self.open.delete()
        self.assertContains(self.get(self.browser), "No samples yet")
