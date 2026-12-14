"""
What a taxon is at a glance: the box, the map, the cards of a group's species, and getting from one page to the next.
"""
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge
from beetlesgallery.beetles_app.knowledge_glance import Glances
from beetlesgallery.beetles_app.models import KnowledgeTaxon, Synonym
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase
from beetlesgallery.beetles_app.testing import make_beetle, make_image, make_taxon


class GlanceCase(SimpleTestCase):
    def setUp(self):
        self.glances = Glances()
        self.n = 0

    def add(self, predicate, label="", works=1, *, subject="one", target="gbif:1", group="", region="", sex=""):
        self.n += 1
        fact_id = f"f{self.n}"
        self.glances.add((fact_id, subject, "", predicate, target, label, group, region, "", sex, "", "", works))
        return fact_id

    def group(self, *species):
        return self.glances.group("genus:X", [self.glances.species(one) for one in species])

    def place(self, code, works, *, name=None, region="Europe", subject="one", said=()):
        kind = "subdivision" if "-" in code else "country"
        fact_id = self.add("occurs_in", works=works, subject=subject, target=f"{kind}:{code}", group=name or code[:2], region=region)
        for relation in said:
            self.glances.source(fact_id, relation)
        return fact_id


class LooksTests(GlanceCase):
    def look(self, character, state, works=1, **more):
        self.add("has_character_state", state, works, target=character, **more)

    def test_what_most_works_say_in_the_order_of_a_description(self):
        self.look("frons.curvature", "convex")
        self.look("body.shape", "cylindrical")
        self.look("body.colour", "black")
        self.look("body.colour", "brown", 5)
        self.look("frons.setae", "long", 9)   # not something to see at first sight
        self.assertEqual(self.glances.species("one")["looks"], [["body", ["brown", "cylindrical"]], ["frons", ["convex"]]])

    def test_when_works_tie(self):
        self.look("body.colour", "yellow", sex="male")
        self.look("body.colour", "brown")
        self.assertEqual(self.glances.species("one")["looks"], [["body", ["brown"]]])   # not about one sex only
        self.look("body.shape", "odd", subject="two")
        self.look("body.shape", "stout", subject="two")
        self.look("body.shape", "stout", subject="three")
        self.assertEqual(self.glances.species("two")["looks"], [["body", ["stout"]]])   # what others look like too


class ListTests(GlanceCase):
    def test_whole_names_come_before_genera_and_other_words(self):
        self.add("has_host", "Pinus L.", 9)
        first = self.add("has_host", "Picea abies (L.) H.Karst.", 4)
        second = self.add("has_host", "Abies alba Mill.", 2)
        self.add("has_host", "One pine", 20, target="unmatched:plant:one pine")
        hosts = self.glances.species("one")["hosts"]
        self.assertEqual(hosts, {"n": 4, "top": [["Picea abies", first], ["Abies alba", second]], "genera": ["Pinus", "Picea", "Abies"]})

    def test_without_any_name_the_words_are_shown(self):
        fact = self.add("has_host", "conifers", target="unmatched:plant:conifers")
        self.assertEqual(self.glances.species("one")["hosts"]["top"], [["conifers", fact]])

    def test_a_group_counts_its_species(self):
        for subject, plants in (("one", ("Pinus radiata", "Pinus patula")), ("two", ("Pinus taeda", "Picea abies"))):
            for plant in plants:
                self.add("has_host", plant, subject=subject)
        self.add("has_natural_enemy", "Thanasimus formicarius", group="predatory beetles")
        group = self.group("one", "two", "three")
        self.assertEqual(group["species"], 3)
        self.assertEqual(group["hosts"]["top"], [["Pinus", 2], ["Picea", 1]])
        self.assertEqual(group["enemies"]["top"], [["predatory beetles", 1]])


class PlaceTests(GlanceCase):
    def status(self):
        return {code: one[2] for code, one in self.glances.species("one")["countries"].items()}

    def test_a_stray_mention_does_not_put_a_beetle_on_another_continent(self):
        self.place("SE", 100)
        self.place("BR", 1, region="South America")
        self.place("MX", 2, region="North America")
        known = self.glances.species("one")
        self.assertEqual(known["continents"], ["Europe"])
        self.assertEqual(self.status(), {"SE": "", "MX": "few", "BR": "few"})

    def test_a_little_known_beetle_keeps_all_its_places(self):
        self.place("SE", 2)
        self.place("BR", 1, region="South America")
        self.assertEqual(self.status(), {"SE": "", "BR": ""})
        self.assertEqual(self.glances.species("one")["continents"], ["Europe", "South America"])

    def test_a_country_is_known_through_its_states_too(self):
        self.place("US-CA", 8, name="United States")
        whole = self.place("US", 3, name="United States")
        self.assertEqual(self.glances.species("one")["countries"], {"US": [whole, "United States", "", "Europe"]})

    def test_the_fact_of_a_country_does_not_depend_on_the_order(self):
        """Loading reads the facts as they are in the file, an accepted update as the database gives them."""
        states = [("f1", 2), ("f2", 5), ("f3", 5)]
        found = set()
        for order in (states, states[::-1]):
            glances = Glances()
            for fact_id, works in order:
                glances.add((fact_id, "one", "", "occurs_in", "subdivision:US-CA", "", "United States", "Europe", "", "", "", "", works))
            found.add(glances.species("one")["countries"]["US"][0])
        self.assertEqual(found, {"f3"})

    def test_introduced_only_when_the_sources_say_so(self):
        self.place("CN", 5, said=["introduced"] + ["recorded"] * 25)             # one stray word
        self.place("GB", 5, said=["introduced"] * 3 + ["recorded"] * 25)
        self.place("NZ", 5, said=["introduced", "recorded"])
        self.place("DE", 5, said=["introduced"] * 3 + ["native"] * 4)
        self.assertEqual(self.status(), {"CN": "", "GB": "introduced", "NZ": "introduced", "DE": ""})

    def test_islands_are_not_called_seven_seas(self):
        self.place("MU", 1, region="Seven seas (open ocean)")
        self.assertEqual(self.glances.species("one")["continents"], ["Ocean islands"])

    def test_a_group_leaves_out_what_few_works_say(self):
        self.place("SE", 100)
        self.place("BR", 1, region="South America")
        self.place("SE", 1, subject="two")
        group = self.group("one", "two")
        self.assertEqual((group["countries"], group["continents"]), ({"SE": ["", "SE", 2, "Europe"]}, ["Europe"]))


class GlancePageTests(KnowledgeCase):
    def group(self, rank="genus", name="Testus"):
        return self.client.get(reverse("group_page", args=[rank, name]))

    def photo(self, taxon, name, beetles=1, checked=False):
        image = make_image(thumb_small=f"thumbs/{name}.jpg")
        for _ in range(beetles):
            make_beetle(image, taxon, "validated" if checked else None)

    def test_a_species_shows_its_main_facts_and_a_map(self):
        self.load()
        page = self.page()
        self.assertContains(page, 'data-testid="glance"')
        self.assertContains(page, "2.2 mm (2.0–2.5)")
        self.assertContains(page, '<button type="button" data-fact="f1"><i>Pinus radiata</i></button>', html=True)
        self.assertContains(page, 'world.svg#MX" class="kg-recorded" data-fact="f4"')
        self.assertEqual(page.context["glance"]["continents"], ["North America"])

    def test_a_group_shows_how_many_of_its_species(self):
        self.load()
        page = self.group()
        hosts = page.context["glance"]["lists"][0]
        self.assertEqual((hosts["title"], hosts["top"]), ("Host plants", [{"name": "Pinus", "italic": True, "species": 2}]))
        self.assertContains(page, "Darker: more species")

    def test_a_species_without_a_glance_still_opens(self):
        self.load()
        KnowledgeTaxon.objects.update(glance={})
        self.assertNotContains(self.page(), 'data-testid="map"')
        self.assertEqual(self.group().status_code, 200)

    def test_cards_say_what_each_species_is_and_those_with_a_photo_come_first(self):
        self.load()
        self.photo(self.one, "unus")
        page = self.group()
        one, two = page.context["children"]
        self.assertEqual((one["name"], one["length"], one["hosts"], one["continents"]),
                         ("Testus unus", "2.2 mm (2.0–2.5)", ["Pinus radiata"], ["North America"]))
        self.assertIn("thumbs/unus.jpg", one["thumb"])
        self.assertEqual((two["name"], two["thumb"]), ("Testus duo", ""))
        for word in ("testus", "pinus", "mexico", "north america"):   # what the filter box finds it by
            self.assertIn(word, one["find"])
        self.assertContains(page, "No photo yet")
        self.assertEqual([c["name"] for c in page.context["images"]], ["Testus unus"])

    def test_the_first_photo_is_a_checked_one_with_few_beetles(self):
        self.photo(self.one, "tray", beetles=3, checked=True)
        self.photo(self.one, "unchecked")
        self.photo(self.one, "single", checked=True)
        photos, n = knowledge.images("T-1")
        self.assertEqual(n, 3)
        self.assertEqual([p["thumb"].rsplit("/", 1)[1] for p in photos], ["single.jpg", "tray.jpg", "unchecked.jpg"])
        self.assertIn("single.jpg", self.group().context["children"][0]["thumb"])
        self.assertIn("thumbs/", self.group("tribe", "Testini").context["children"][0]["thumb"])

    def test_the_panel_leaves_the_photos_to_the_taxonomy_browser(self):
        self.load()
        self.photo(self.one, "unus")
        self.assertContains(self.page(), 'data-testid="taxon-images"')
        panel = self.page(panel=1)
        self.assertContains(panel, 'data-testid="glance"')
        self.assertNotContains(panel, 'data-testid="taxon-images"')


class GoToTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        Synonym.objects.create(taxon=self.one, name_id="N-9", described_scientific_name="Bostrichus priscus")

    def names(self, query):
        return [one["name"] for one in knowledge.find(query)]

    def test_previous_and_next_pass_over_the_undetermined_ones(self):
        make_taxon("T-3", scientific_name="Testus sp. undetermined", genus="Testus", tribe="Testini", subfamily="Scolytinae")
        make_taxon("T-4", scientific_name="Testini sp. undetermined", genus="Testini", tribe="Testini", subfamily="Scolytinae")
        make_taxon("T-5", scientific_name="Zetus unus", genus="Zetus", tribe="Testini", subfamily="Scolytinae")
        page = self.page("T-2")
        self.assertEqual((page.context["before"], page.context["after"]),
                         (None, {"name": "Testus unus", "link": reverse("species_page", args=["T-1"])}))
        self.assertIsNone(self.page("T-1").context["after"])
        genus = self.client.get(reverse("group_page", args=["genus", "Testus"]))
        self.assertEqual((genus.context["before"], genus.context["after"]["name"]), (None, "Zetus"))
        tribe = self.client.get(reverse("group_page", args=["tribe", "Testini"]))
        self.assertEqual([c["name"] for c in tribe.context["children"]], ["Testus", "Zetus", "Testini sp. undetermined"])
        self.assertEqual(self.page("T-3").status_code, 200)

    def test_the_search_box_finds_groups_species_and_old_names(self):
        self.assertEqual(self.names("test"), ["Testini", "Testus", "Testus duo", "Testus unus"])
        self.assertEqual(self.names("testus"), ["Testus", "Testus duo", "Testus unus"])
        self.assertEqual(self.names("unu"), ["Testus unus"])
        self.assertEqual(knowledge.find("priscus"), [{"name": "Testus unus", "link": reverse("species_page", args=["T-1"]),
                                                      "note": "described as Bostrichus priscus", "italic": True}])
        self.assertEqual((self.names("t"), self.names("nothing")), ([], []))

    def test_suggestions_and_enter(self):
        url = reverse("taxon_find")
        found = self.client.get(url, {"q": "unu", "list": 1})
        self.assertContains(found, reverse("species_page", args=["T-1"]))
        self.assertContains(self.client.get(url, {"q": "<b>", "list": 1}), "Nothing found for “&lt;b&gt;”")
        self.assertRedirects(self.client.get(url, {"q": "unu"}), reverse("species_page", args=["T-1"]), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(url, {"q": "nothing"}), reverse("taxonomy_browser"), fetch_redirect_response=False)
        self.client.logout()
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)
