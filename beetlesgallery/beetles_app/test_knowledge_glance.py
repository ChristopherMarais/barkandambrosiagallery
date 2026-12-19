"""
What a taxon is at a glance: the box, the map, the cards of a group's species, and getting from one page to the next.
"""
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import knowledge
from beetlesgallery.beetles_app.knowledge_glance import Glances
from beetlesgallery.beetles_app.models import (
    FactGameAnswer,
    FactGameReader,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
    KnowledgeTaxon,
    KnowledgeVote,
    Synonym,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.testing import make_beetle, make_image, make_taxon

User = get_user_model()
STATIC = Path(settings.BASE_DIR) / "beetlesgallery" / "static"


def _extract_section(html, marker, end_tag="</details>"):
    start = html.index(marker)
    end = html.index(end_tag, start) + len(end_tag)
    return html[start:end]


class GlanceCase(SimpleTestCase):
    def setUp(self):
        self.glances = Glances()
        self.n = 0

    def add(
        self,
        predicate,
        label="",
        works=1,
        *,
        subject="one",
        target="gbif:1",
        group="",
        region="",
        sex="",
        level="high",
        against=0,
        disputed=False,
    ):
        self.n += 1
        fact_id = f"f{self.n}"
        self.glances.add(
            (fact_id, subject, "", predicate, target, label, group, region, "", sex, "", level, works, against, disputed, True)
        )
        return fact_id

    def group(self, *species):
        return self.glances.group("genus:X", [self.glances.species(one) for one in species])

    def place(self, code, works, *, name=None, region="Europe", subject="one", said=(), level="high", against=0, disputed=False):
        kind = "subdivision" if "-" in code else "country"
        fact_id = self.add(
            "occurs_in",
            works=works,
            subject=subject,
            target=f"{kind}:{code}",
            group=name or code[:2],
            region=region,
            level=level,
            against=against,
            disputed=disputed,
        )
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

    def test_looks_only_accepts_high_confidence_undisputed_facts(self):
        self.look("body.colour", "black", 9, level="medium")
        self.look("body.shape", "elongate", 9, level="low")
        self.look("pronotum.shape", "quadrate", 9, level="doubted")
        self.look("elytra.shape", "parallel", 9, level="")
        self.look("frons.curvature", "concave", 9, level="high", disputed=True)
        self.look("elytral_declivity.slope", "steep", 9, level="high", against=1)
        self.assertNotIn("looks", self.glances.species("one"))
        self.look("body.colour", "brown", 2, level="high")
        self.assertEqual(self.glances.species("one")["looks"], [["body", ["brown"]]])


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

    def test_a_group_only_includes_unanimous_all_daughters_hosts_and_enemies(self):
        for subject, plants in (("one", ("Pinus radiata", "Pinus patula")), ("two", ("Pinus taeda", "Picea abies"))):
            for plant in plants:
                self.add("has_host", plant, subject=subject)
        self.add("has_natural_enemy", "Thanasimus formicarius", group="predatory beetles")
        # 2 of 3 species on Pinus and 1 of 3 on Picea / predatory beetles -> NONE reach 100% of all 3 daughters
        partial_group = self.group("one", "two", "three")
        self.assertEqual(partial_group["species"], 3)
        self.assertNotIn("hosts", partial_group)
        self.assertNotIn("enemies", partial_group)
        # Once the 3rd species also has Pinus (sourced, uncontested), 3 of 3 (100%) on Pinus qualifies, still not Picea
        self.add("has_host", "Pinus sylvestris", subject="three")
        full_group = self.group("one", "two", "three")
        self.assertEqual(full_group["species"], 3)
        self.assertEqual(full_group["hosts"]["top"], [["Pinus", 3]])
        self.assertNotIn("enemies", full_group)

    def test_unsourced_zero_works_facts_are_excluded_from_glances(self):
        self.add("has_host", "Pinus sylvestris L.", 0, level="high")
        self.add("has_character_state", "brown", 0, target="body.colour", level="high")
        self.place("DE", 0, name="Germany", region="Europe", level="high")
        self.assertEqual(self.glances.species("one"), {})

    def test_lists_exclude_non_high_confidence_and_disputed_facts(self):
        for bad_kwargs in (
            {"level": "medium"},
            {"level": "low"},
            {"level": "doubted"},
            {"level": ""},
            {"level": "high", "disputed": True},
            {"level": "high", "against": 1},
        ):
            self.add("has_host", "Quercus robur L.", 10, **bad_kwargs)
            self.add("recorded_on_plant", "Fagus sylvatica L.", 10, **bad_kwargs)
            self.add("has_fungal_associate", "Ophiostoma ulmi", 10, **bad_kwargs)
            self.add("has_natural_enemy", "Clerus mutillarius", 10, group="beetles", **bad_kwargs)
        self.assertEqual(self.glances.species("one"), {})

        good = self.add("has_host", "Pinus sylvestris L.", 2, level="high")
        self.assertEqual(self.glances.species("one")["hosts"]["top"], [["Pinus sylvestris", good]])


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

    def test_places_keep_non_disputed_countries_for_map_but_only_high_confidence_for_continents(self):
        self.place("DE", 5, name="Germany", region="Europe", level="medium")
        self.place("FR", 5, name="France", region="Europe", level="low")
        self.place("BR", 5, name="Brazil", region="South America", level="high", disputed=True)
        self.place("AR", 5, name="Argentina", region="South America", level="high", against=1)
        box = self.glances.species("one")
        self.assertEqual(sorted(box["countries"]), ["DE", "FR"])
        self.assertNotIn("continents", box)

        self.place("MX", 2, name="Mexico", region="North America", level="high")
        box2 = self.glances.species("one")
        self.assertEqual(sorted(box2["countries"]), ["DE", "FR", "MX"])
        self.assertEqual(box2["continents"], ["North America"])
        self.assertEqual(box2["hc_countries"], ["MX"])

        group = self.group("one")
        self.assertEqual(sorted(group["countries"]), ["DE", "FR", "MX"])
        self.assertEqual(group["continents"], ["North America"])
        self.assertEqual(group["high_conf_countries"], 1)

    def test_is_high_confidence_rules(self):
        base = dict(
            level="high",
            works=1,
            disputed=False,
            against=0,
            contentious=False,
            question=0,
            by_people=False,
            corrected_at=None,
            game_signal=None,
        )
        self.assertTrue(knowledge.is_high_confidence(SimpleNamespace(**base)))
        self.assertTrue(knowledge.is_high_confidence(SimpleNamespace(**{**base, "level": "", "by_people": True})))
        self.assertTrue(knowledge.is_high_confidence(SimpleNamespace(**{**base, "level": "medium", "corrected_at": timezone.now()})))
        self.assertTrue(
            knowledge.is_high_confidence(SimpleNamespace(**{**base, "level": "low", "game_signal": {"status": "confirmed"}}))
        )
        for bad in (
            {"works": 0},
            {"by_people": True, "works": 0},
            {"level": "medium"},
            {"level": "low"},
            {"level": "doubted"},
            {"level": ""},
            {"disputed": True},
            {"against": 1},
            {"contentious": True},
            {"question": 1},
            {"game_signal": {"status": "contested"}},
            {"by_people": True, "question": 1},
            {"by_people": True, "disputed": True},
            {"by_people": True, "contentious": True},
            {"game_signal": {"status": "contested"}, "by_people": True},
        ):
            with self.subTest(bad=bad):
                self.assertFalse(knowledge.is_high_confidence(SimpleNamespace(**{**base, **bad})))
        self.assertFalse(knowledge.is_high_confidence(None))


class GlancePageTests(KnowledgeCase):
    def _undisputed_release(self):
        """small_release() keeps f1 disputed (and opposed by f2 + doi:c); clear those when testing uncontested Summary display."""
        tables = small_release()
        tables["facts"] = [row for row in tables["facts"] if row["fact_id"] != "f2"]
        tables["evidence"] = [
            ev for ev in tables["evidence"] if not (ev["fact_id"] == "f1" and ev["role"] != "support") and ev["fact_id"] != "f2"
        ]
        for row in tables["facts"]:
            if row["fact_id"] == "f1":
                row["disputed"] = "False"
        return tables

    def group(self, rank="genus", name="Testus", **query):
        return self.client.get(reverse("group_page", args=[rank, name]), query)

    def photo(self, taxon, name, beetles=1, checked=False):
        image = make_image(thumb_small=f"thumbs/{name}.jpg")
        for _ in range(beetles):
            make_beetle(image, taxon, "validated" if checked else None)

    def test_a_species_shows_its_main_facts_in_glance_and_map_in_distribution(self):
        self.load(self._undisputed_release())
        for query in ({}, {"panel": "1"}):
            with self.subTest(query=query):
                page = self.page(**query)
                html = page.content.decode()
                self.assertContains(page, 'data-testid="glance"')
                self.assertContains(page, "2.2 mm (2.0–2.5)")
                self.assertContains(page, '<button type="button" data-fact="f1"><i>Pinus radiata</i></button>', html=True)
                self.assertEqual(page.context["glance"]["continents"], ["North America"])

                # Map is NOT inside At a glance, and IS inside the Distribution dropdown (#kg-places)
                glance_start = html.index('data-testid="glance"')
                places_start = html.index('id="kg-places"')
                glance_chunk = html[glance_start:places_start]
                places_chunk = _extract_section(html, 'id="kg-places"')
                self.assertNotIn('data-testid="map"', glance_chunk)
                self.assertIn('data-testid="map"', places_chunk)
                self.assertIn('world.svg#MX" class="kg-recorded" data-fact="f4"', places_chunk)
                if query:
                    glance_collapsible = _extract_section(html, 'data-testid="glance-collapsible"')
                    self.assertNotIn('data-testid="map"', glance_collapsible)

    def test_a_group_shows_only_unanimous_or_direct_facts_in_summary_and_keeps_map_in_distribution(self):
        self.load(self._undisputed_release())
        for query in ({}, {"panel": "1"}):
            with self.subTest(query=query):
                page = self.group(**query)
                html = page.content.decode()
                # Both T-1 and T-2 (100% of Testus) have high-confidence sourced uncontested Pinus -> shown in Summary with sources
                hosts = page.context["glance"]["lists"][0]
                self.assertEqual(hosts["title"], "Host plants")
                self.assertEqual(len(hosts["top"]), 1)
                self.assertEqual(hosts["top"][0]["name"], "Pinus")
                self.assertTrue(hosts["top"][0]["italic"])
                self.assertTrue(hosts["top"][0]["link"])
                self.assertEqual(hosts["top"][0]["works"], 2)
                # Distribution and Length are NOT unanimous across T-1 & T-2 -> omitted from Summary
                self.assertEqual(page.context["glance"]["continents"], [])
                self.assertEqual(page.context["glance"]["length"], "")
                places_chunk = _extract_section(html, 'id="kg-places"')
                self.assertIn('data-testid="map"', places_chunk)
                self.assertIn("Darker: more species", places_chunk)
                self.assertIn('<span class="digit-group">1</span> country', places_chunk)
                glance_start = html.index('data-testid="glance"')
                self.assertNotIn('data-testid="map"', html[glance_start:html.index('id="kg-places"')])

    def test_higher_taxon_summary_strictly_rejects_partial_contested_and_unsourced_data_even_over_stale_glance(self):
        """Render-time Summary for genus/tribe/subfamily rejects stale partial, contested, or unsourced facts."""
        self.load(self._undisputed_release())
        # Pollute genus:Testus KnowledgeTaxon.glance with stale partial hosts, continents, looks, and length
        kt_g = KnowledgeTaxon.objects.get(pk="genus:Testus")
        kt_g.length_min = 1.0
        kt_g.length_max = 3.0
        kt_g.length_mm = 2.0
        kt_g.glance = {
            **kt_g.glance,
            "hosts": {"n": 2, "top": [["Pinus", 2], ["Quercus", 1]], "genera": ["Pinus", "Quercus"]},
            "fungi": {"n": 1, "top": [["Ophiostoma", 1]], "genera": ["Ophiostoma"]},
            "continents": ["North America", "Europe"],
            "looks": [["body", ["purple"]]],
        }
        kt_g.save()

        # Polluted partial values NEVER render in Summary; only unanimous Pinus survives
        panel = self.group(panel=1)
        g_ctx = panel.context["glance"]
        g_html = _extract_section(panel.content.decode(), 'data-testid="glance-collapsible"')
        self.assertEqual([it["name"] for it in g_ctx["lists"][0]["top"]], ["Pinus"])
        self.assertEqual(len(g_ctx["lists"]), 1)
        self.assertEqual(g_ctx["continents"], [])
        self.assertEqual(g_ctx["length"], "")
        self.assertEqual(g_ctx["looks"], "")
        for leaked in ("Quercus", "Ophiostoma", "North America", "Europe", "purple", "1.0–3.0 mm", "2 species", "1 species"):
            self.assertNotIn(leaked, g_html)

        # Flagging f1 on ONE daughter species immediately removes Pinus from genus:Testus Summary!
        flagger = User.objects.create_user("summary_flagger", password="pw")
        KnowledgeVote.objects.create(fact_id="f1", user=flagger, agrees=False, reason="doubtful")
        panel_flagged = self.group(panel=1)
        self.assertEqual(panel_flagged.context["glance"]["lists"], [])
        self.assertNotIn("Pinus", _extract_section(panel_flagged.content.decode(), 'data-testid="glance-collapsible"'))

        # Direct sourced high-confidence facts on genus:Testus itself DO appear in Summary (even when daughters lack them)
        src = KnowledgeSource.objects.get(pk="doi:a")
        direct_host = KnowledgeFact.objects.create(
            fact_id="g-direct-host", subject="genus:Testus", section=KnowledgeFact.Section.HOSTS,
            predicate="has_host", target="gbif:901", label="Abies alba Mill.", group="Pinaceae",
            level="high", works=1, in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=direct_host, source=src, supports=True, url="https://example.org/direct-host")
        KnowledgeFact.objects.create(
            fact_id="g-direct-unsourced", subject="genus:Testus", section=KnowledgeFact.Section.HOSTS,
            predicate="has_host", target="gbif:902", label="Betula unsourced L.", group="Betulaceae",
            level="high", works=0, in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="g-direct-len", subject="genus:Testus", section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement", label="2.0–3.0 mm", aspect="body length",
            level="high", works=1, in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="g-direct-place", subject="genus:Testus", section=KnowledgeFact.Section.PLACES,
            predicate="occurs_in", target="country:DE", label="Germany", group="Germany", region="Europe",
            level="high", works=1, in_release=True,
        )
        panel_direct = self.group(panel=1)
        d_html = _extract_section(panel_direct.content.decode(), 'data-testid="glance-collapsible"')
        self.assertIn("Abies alba", d_html)
        self.assertNotIn("Betula unsourced", d_html)
        self.assertEqual(panel_direct.context["glance"]["length"], "2.0–3.0 mm")
        self.assertEqual(panel_direct.context["glance"]["continents"], ["Europe"])
        self.assertEqual(panel_direct.context["glance"]["high_conf_countries"], 1)

    def test_higher_taxon_summary_includes_unanimous_high_conf_length_appearance_and_distribution(self):
        """When ALL real daughter species share high-confidence sourced uncontested length, appearance, and distribution,
        all three render in the higher taxon's Summary."""
        tables = self._undisputed_release()
        # Remove T-2 size_outlier conflict c3 and add matching high-conf sourced length, body.colour, and country on T-1 & T-2
        tables["conflicts"] = [c for c in tables["conflicts"] if c["conflict_id"] != "c3"]
        tables["facts"] += [
            {"fact_id": "t2-len", "subject": "species:T-2", "predicate": "has_measurement", "object": "", "object_label": "",
             "measurement": "body_length||None|2.6|3.0", "statement": "", "relations": "", "level": "high",
             "n_independent": "1", "n_disputing": "0", "disputed": "False"},
            {"fact_id": "t1-col", "subject": "species:T-1", "predicate": "has_character_state", "object": "state:c",
             "object_label": "black", "measurement": "", "statement": "", "relations": "body.colour", "level": "high",
             "n_independent": "1", "n_disputing": "0", "disputed": "False"},
            {"fact_id": "t2-col", "subject": "species:T-2", "predicate": "has_character_state", "object": "state:c",
             "object_label": "black", "measurement": "", "statement": "", "relations": "body.colour", "level": "high",
             "n_independent": "1", "n_disputing": "0", "disputed": "False"},
            {"fact_id": "t2-mx", "subject": "species:T-2", "predicate": "occurs_in", "object": "country:MX",
             "object_label": "Mexico", "measurement": "", "statement": "", "relations": "recorded", "level": "high",
             "n_independent": "1", "n_disputing": "0", "disputed": "False"},
        ]
        tables["morph_entities"].append({"entity_id": "body", "label": "body", "region": "body"})
        tables["morph_attributes"].append({"attribute_id": "colour", "label": "colour"})
        tables["morph_characters"].append({"character_id": "body.colour", "entity_id": "body", "subpart_id": "", "attribute_id": "colour"})
        self.load(tables)

        panel = self.group(panel=1)
        g_ctx = panel.context["glance"]
        g_html = _extract_section(panel.content.decode(), 'data-testid="glance-collapsible"')
        self.assertEqual(g_ctx["length"], "2.0–3.0 mm")
        self.assertIn("2.0–3.0 mm", g_html)
        self.assertIn("black", g_html)
        self.assertEqual(g_ctx["continents"], ["North America"])
        self.assertEqual(g_ctx["high_conf_countries"], 1)
        self.assertIn("North America", g_html)
        self.assertIn('<span class="digit-group">1</span> country', g_html)

        # Adding a conflicting body.colour on ONE daughter species immediately blocks Appearance from Summary!
        KnowledgeFact.objects.create(
            fact_id="t2-col-conflict", subject="species:T-2", section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state", target="body.colour", label="brown", group="body",
            region="body", aspect="colour", level="high", works=1, in_release=True,
        )
        panel_conf = self.group(panel=1)
        self.assertEqual(panel_conf.context["glance"]["looks"], "")
        self.assertNotIn("black", _extract_section(panel_conf.content.decode(), 'data-testid="glance-collapsible"'))

    def test_a_species_without_a_glance_still_opens(self):
        self.load()
        KnowledgeTaxon.objects.update(glance={})
        self.assertNotContains(self.page(), 'data-testid="map"')
        self.assertEqual(self.group().status_code, 200)

    def test_cards_say_what_each_species_is_and_those_with_a_photo_come_first(self):
        self.load(self._undisputed_release())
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
        self.assertRedirects(
            self.client.get(reverse("species_page", args=["T-1"])),
            f"{reverse('taxonomy_browser')}?species=T-1",
            fetch_redirect_response=False,
        )
        panel = self.page(panel=1)
        self.assertContains(panel, 'data-testid="glance"')
        self.assertNotContains(panel, 'data-testid="taxon-images"')

    def test_map_only_species_omits_empty_at_a_glance_box_and_keeps_distribution_map(self):
        self.load()
        # Keep only a medium-confidence country on T-2 (so glance.countries exists, but 0 high-confidence facts and 0 conflicts)
        KnowledgeFact.objects.filter(subject="species:T-2").delete()
        KnowledgeFact.objects.create(
            fact_id="t2-de-med",
            subject="species:T-2",
            section=KnowledgeFact.Section.PLACES,
            predicate="occurs_in",
            target="country:DE",
            label="Germany",
            group="Germany",
            region="Europe",
            level="medium",
            works=1,
            in_release=True,
        )
        kt2 = KnowledgeTaxon.objects.get(pk="species:T-2")
        kt2.glance = {"countries": {"DE": ["t2-de-med", "Germany", "", "Europe"]}, "continents": ["Europe"]}
        kt2.length_mm = kt2.length_min = kt2.length_max = None
        kt2.save()
        # Clear T-2 size_outlier conflict so At a glance has zero items
        from beetlesgallery.beetles_app.models import KnowledgeConflict
        KnowledgeConflict.objects.filter(subject="species:T-2").delete()

        panel = self.page("T-2", panel=1)
        html = panel.content.decode()
        self.assertNotIn('data-testid="glance-collapsible"', html)
        self.assertEqual(panel.context["glance"]["continents"], [])
        self.assertEqual(panel.context["glance"]["high_conf_countries"], 0)
        places_chunk = _extract_section(html, 'id="kg-places"')
        self.assertIn('data-testid="map"', places_chunk)
        self.assertIn('world.svg#DE"', places_chunk)

    def test_render_time_confidence_filtering_across_all_categories(self):
        """Render-time filtering in knowledge.glance() enforces confidence even over stale KnowledgeTaxon.glance rows."""
        self.load(self._undisputed_release())
        src = KnowledgeSource.objects.get(pk="doi:a")
        editor = User.objects.create_user("glance_editor", password="pw")
        flagger = User.objects.create_user("glance_flagger", password="pw")
        proven1 = User.objects.create_user("glance_proven_1", password="pw")
        proven2 = User.objects.create_user("glance_proven_2", password="pw")
        FactGameReader.objects.create(player=proven1, proven=True)
        FactGameReader.objects.create(player=proven2, proven=True)

        # Create facts spanning every category and every confidence / exclusion reason on species:T-1
        created = [
            # Hosts: f1 is high-conf (we will flag it below to verify exclusion); add medium, low, doubted, disputed, against, contested, by_people, corrected, confirmed
            KnowledgeFact(
                fact_id="h-med", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:101", label="Quercus medium L.", group="Fagaceae", level="medium", works=5, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-low", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:102", label="Betula lowiana L.", group="Betulaceae", level="low", works=4, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-doubt", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:103", label="Fagus doubteda L.", group="Fagaceae", level="doubted", works=4, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-disp", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:104", label="Alnus disputata L.", group="Betulaceae", level="high", disputed=True, works=6, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-against", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:105", label="Ulmus contra L.", group="Ulmaceae", level="high", against=1, works=6, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-contested", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:106", label="Acer contestatum L.", group="Sapindaceae", level="high", works=6, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-people", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="people:abies curata", label="Abies curata", group="Pinaceae", level="", by_people=True, works=1, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-confirmed", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:107", label="Larix confirmata Mill.", group="Pinaceae", level="medium", works=2, in_release=True,
            ),
            KnowledgeFact(
                fact_id="h-corrected", subject="species:T-1", section=KnowledgeFact.Section.HOSTS, predicate="has_host",
                target="gbif:108", label="Picea originalis", group="Pinaceae", level="medium", works=2, in_release=True,
            ),
            # Fungi: one medium (excluded), one high (included)
            KnowledgeFact(
                fact_id="fu-med", subject="species:T-1", section=KnowledgeFact.Section.FUNGI, predicate="has_fungal_associate",
                target="gbif:201", label="Ceratocystis media", group="Ceratocystidaceae", level="medium", works=5, in_release=True,
            ),
            KnowledgeFact(
                fact_id="fu-high", subject="species:T-1", section=KnowledgeFact.Section.FUNGI, predicate="has_fungal_associate",
                target="gbif:202", label="Grosmannia alta", group="Ophiostomataceae", level="high", works=2, in_release=True,
            ),
            # Enemies: one low (excluded), one high (included)
            KnowledgeFact(
                fact_id="en-low", subject="species:T-1", section=KnowledgeFact.Section.ORGANISMS, predicate="has_natural_enemy",
                target="gbif:301", label="Predatorius dubius", group="beetles", level="low", works=4, in_release=True,
            ),
            KnowledgeFact(
                fact_id="en-high", subject="species:T-1", section=KnowledgeFact.Section.ORGANISMS, predicate="has_natural_enemy",
                target="gbif:302", label="Thanasimus certus", group="beetles", level="high", works=3, in_release=True,
            ),
            # Appearance (LOOKS): medium body.colour excluded, high body.shape included
            KnowledgeFact(
                fact_id="lk-med", subject="species:T-1", section=KnowledgeFact.Section.TRAITS, predicate="has_character_state",
                target="body.colour", label="purple", group="body", region="body", aspect="colour", level="medium", works=5, in_release=True,
            ),
            KnowledgeFact(
                fact_id="lk-high", subject="species:T-1", section=KnowledgeFact.Section.TRAITS, predicate="has_character_state",
                target="body.shape", label="cylindrical", group="body", region="body", aspect="shape", level="high", works=2, in_release=True,
            ),
            # Distribution: medium Brazil excluded from At a glance continents/count (still in #kg-places & map!)
            KnowledgeFact(
                fact_id="pl-med", subject="species:T-1", section=KnowledgeFact.Section.PLACES, predicate="occurs_in",
                target="country:BR", label="Brazil", group="Brazil", region="South America", level="medium", works=10, in_release=True,
            ),
        ]
        KnowledgeFact.objects.bulk_create(created)
        KnowledgeEvidence.objects.create(fact_id="fu-high", source=src, supports=True, url="https://example.org/fungi-high")

        # Flag f1 so even though f1 is level="high", flagging excludes it from At a glance
        KnowledgeVote.objects.create(fact_id="f1", user=flagger, agrees=False, reason="doubtful")

        # Editor-corrected fact h-corrected (level="medium" -> promoted to high-confidence via corrected_at!)
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact_id="h-corrected",
            subject="species:T-1",
            name="Testus unus",
            predicate="has_host",
            before={"label": "Picea originalis"},
            after={"label": "Picea correcta Mill."},
            user=editor,
            decided_by=editor,
            decided_at=timezone.now(),
        )

        # Fact Check proven-reader signals: h-confirmed -> confirmed; h-contested -> contested
        FactGameAnswer.objects.create(
            player=proven1, question="q-hc-1", fact_id="h-confirmed", subject="species:T-1",
            section="hosts", predicate="has_host", source_id="doi:a", choice=FactGameAnswer.Choice.YES,
        )
        FactGameAnswer.objects.create(
            player=proven1, question="q-hx-1", fact_id="h-contested", subject="species:T-1",
            section="hosts", predicate="has_host", source_id="doi:a", choice=FactGameAnswer.Choice.NO,
        )
        FactGameAnswer.objects.create(
            player=proven2, question="q-hx-2", fact_id="h-contested", subject="species:T-1",
            section="hosts", predicate="has_host", source_id="doi:a", choice=FactGameAnswer.Choice.ABSENT,
        )

        # Intentionally pollute KnowledgeTaxon.glance with stale low-confidence data to prove render-time enforcement!
        kt1 = KnowledgeTaxon.objects.get(pk="species:T-1")
        kt1.glance = {
            "hosts": {"n": 1, "top": [["Quercus medium", "h-med"]]},
            "looks": [["body", ["purple"]]],
            "continents": ["South America", "North America"],
            "countries": {
                "BR": ["pl-med", "Brazil", "", "South America"],
                "MX": ["f4", "Mexico", "", "North America"],
            },
        }
        kt1.save(update_fields=["glance"])

        panel = self.page("T-1", panel=1)
        html = panel.content.decode()
        glance_ctx = panel.context["glance"]
        glance_html = _extract_section(html, 'data-testid="glance-collapsible"')

        # Hosts in At a glance: ONLY the 3 qualifying facts (h-confirmed, h-corrected, h-people)
        hosts_row = next(item for item in glance_ctx["lists"] if item["title"] == "Host plants")
        self.assertEqual({one["fact"] for one in hosts_row["top"]}, {"h-confirmed", "h-corrected", "h-people"})
        for shown in ("Abies curata", "Larix confirmata", "Picea correcta"):
            self.assertIn(shown, glance_html)
        for hidden in (
            "Pinus radiata",
            "Quercus medium",
            "Betula lowiana",
            "Fagus doubteda",
            "Alnus disputata",
            "Ulmus contra",
            "Acer contestatum",
        ):
            self.assertNotIn(hidden, glance_html)

        # Fungi, Enemies, Appearance in At a glance: ONLY high-confidence facts
        self.assertIn("Grosmannia alta", glance_html)
        self.assertIn("https://example.org/fungi-high", glance_html)
        self.assertNotIn("Ceratocystis media", glance_html)

        self.assertIn("Pathogens, parasites and predators", glance_html)
        self.assertIn("Thanasimus certus", glance_html)
        self.assertNotIn("Predatorius dubius", glance_html)

        self.assertIn("cylindrical", glance_html)
        self.assertNotIn("purple", glance_html)

        # Distribution in At a glance: ONLY North America (1 country), while map in #kg-places keeps BOTH BR & MX!
        self.assertEqual(glance_ctx["continents"], ["North America"])
        self.assertEqual(glance_ctx["high_conf_countries"], 1)
        self.assertEqual(glance_ctx["n_countries"], 2)
        self.assertIn("North America", glance_html)
        self.assertNotIn("South America", glance_html)
        self.assertIn('<span class="digit-group">1</span> country in all', glance_html)

        places_html = _extract_section(html, 'id="kg-places"')
        self.assertIn('data-testid="map"', places_html)
        self.assertIn('world.svg#BR"', places_html)
        self.assertIn('world.svg#MX"', places_html)
        self.assertIn("South America", places_html)
        self.assertIn("Brazil", places_html)

        # Every excluded fact STILL remains visible in its full dropdown section below!
        hosts_html = _extract_section(html, 'id="kg-hosts"')
        for label in ("Pinus radiata", "Quercus medium", "Betula lowiana", "Fagus doubteda", "Alnus disputata", "Ulmus contra", "Acer contestatum"):
            self.assertIn(label, hosts_html)
        self.assertIn("Ceratocystis media", _extract_section(html, 'id="kg-fungi"'))
        self.assertIn("Predatorius dubius", _extract_section(html, 'id="kg-organisms"'))
        self.assertIn("purple", _extract_section(html, 'id="kg-traits"'))

        # Downgrading length fact f5 to medium hides Length from At a glance while keeping it in #kg-size!
        f5 = KnowledgeFact.objects.get(pk="f5")
        f5.level = "medium"
        f5.save(update_fields=["level"])
        panel_no_len = self.page("T-1", panel=1)
        self.assertEqual(panel_no_len.context["glance"]["length"], "")
        self.assertNotIn("2.2 mm", _extract_section(panel_no_len.content.decode(), 'data-testid="glance-collapsible"'))
        self.assertIn("2–2.5 mm", _extract_section(panel_no_len.content.decode(), 'id="kg-size"'))

    def test_disputed_fact_in_small_release_and_collected_on_fallback(self):
        # Raw small_release() has f1 with disputed=True: excluded from At a glance, still visible in #kg-hosts
        self.load()
        panel = self.page("T-1", panel=1)
        html = panel.content.decode()
        glance_html = _extract_section(html, 'data-testid="glance-collapsible"')
        self.assertNotIn("Pinus radiata", glance_html)
        self.assertIn("Pinus radiata", _extract_section(html, 'id="kg-hosts"'))

        # With 0 high-confidence has_host facts, a high-confidence recorded_on_plant renders as "Collected on"
        KnowledgeFact.objects.create(
            fact_id="col-high", subject="species:T-1", section=KnowledgeFact.Section.HOSTS,
            predicate="recorded_on_plant", target="gbif:401", label="Abies collecta Mill.",
            group="Pinaceae", level="high", works=2, in_release=True,
        )
        panel_col = self.page("T-1", panel=1)
        self.assertEqual([item["title"] for item in panel_col.context["glance"]["lists"]], ["Collected on"])
        self.assertIn("Abies collecta", _extract_section(panel_col.content.decode(), 'data-testid="glance-collapsible"'))

        # Adding a high-confidence has_host supersedes "Collected on" in At a glance
        KnowledgeFact.objects.create(
            fact_id="host-high", subject="species:T-1", section=KnowledgeFact.Section.HOSTS,
            predicate="has_host", target="gbif:402", label="Picea vera Mill.",
            group="Pinaceae", level="high", works=1, in_release=True,
        )
        panel_host = self.page("T-1", panel=1)
        self.assertEqual([item["title"] for item in panel_host.context["glance"]["lists"]], ["Host plants"])
        self.assertNotIn("Abies collecta", _extract_section(panel_host.content.decode(), 'data-testid="glance-collapsible"'))

    def test_higher_taxon_filters_own_looks_and_direct_facts_by_confidence(self):
        self.load(self._undisputed_release())
        # Add medium (excluded) and high (included) direct morphology + fungi facts on genus:Testus
        KnowledgeFact.objects.bulk_create([
            KnowledgeFact(
                fact_id="g-lk-med", subject="genus:Testus", section=KnowledgeFact.Section.TRAITS,
                predicate="has_character_state", target="body.colour", label="green",
                group="body", region="body", aspect="colour", level="medium", works=5, in_release=True,
            ),
            KnowledgeFact(
                fact_id="g-lk-high", subject="genus:Testus", section=KnowledgeFact.Section.TRAITS,
                predicate="has_character_state", target="pronotum.shape", label="stout",
                group="pronotum", region="thorax", aspect="shape", level="high", works=2, in_release=True,
            ),
            KnowledgeFact(
                fact_id="g-fu-med", subject="genus:Testus", section=KnowledgeFact.Section.FUNGI,
                predicate="has_fungal_associate", target="gbif:501", label="Fungus medius",
                group="FungiFam", level="medium", works=4, in_release=True,
            ),
            KnowledgeFact(
                fact_id="g-fu-high", subject="genus:Testus", section=KnowledgeFact.Section.FUNGI,
                predicate="has_fungal_associate", target="gbif:502", label="Fungus certus",
                group="FungiFam", level="high", works=3, in_release=True,
            ),
        ])
        kt_g = KnowledgeTaxon.objects.get(pk="genus:Testus")
        kt_g.glance["looks"] = [["body", ["green"]]]
        kt_g.save(update_fields=["glance"])

        page = self.group(panel=1)
        html = page.content.decode()
        glance_html = _extract_section(html, 'data-testid="glance-collapsible"')
        self.assertIn("stout", glance_html)
        self.assertNotIn("green", glance_html)
        self.assertIn("Fungus certus", glance_html)
        self.assertNotIn("Fungus medius", glance_html)
        self.assertIn("green", _extract_section(html, 'id="kg-traits"'))
        self.assertIn("Fungus medius", _extract_section(html, 'id="kg-fungi"'))

    def test_layout_css_single_column_glance_and_js_map_guard(self):
        css = (STATIC / "css" / "taxon_facts.css").read_text(encoding="utf-8")
        self.assertIn(".kg-glance-no-photo .kg-about { display: grid; grid-template-columns: 1fr; }", css)
        self.assertNotIn("minmax(0, 7fr) minmax(0, 5fr)", css)
        self.assertIn(".kg-map { margin: 0.25rem 0 0.9rem; max-width: 38rem; }", css)

        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        self.assertIn('el.closest("#fact-dialog, .kg-glance, .kg-map")', js)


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
        t1_browser = f"{reverse('taxonomy_browser')}?species=T-1"
        page = self.page("T-2")
        self.assertEqual((page.context["before"], page.context["after"]),
                         (None, {"name": "Testus unus", "link": t1_browser}))
        self.assertIsNone(self.page("T-1").context["after"])
        genus = self.client.get(reverse("group_page", args=["genus", "Testus"]))
        self.assertEqual((genus.context["before"], genus.context["after"]["name"]), (None, "Zetus"))
        tribe = self.client.get(reverse("group_page", args=["tribe", "Testini"]))
        self.assertEqual([c["name"] for c in tribe.context["children"]], ["Testus", "Zetus", "Testini sp. undetermined"])
        self.assertEqual(self.page("T-3").status_code, 200)

    def test_the_search_box_finds_groups_species_and_old_names(self):
        t1_browser = f"{reverse('taxonomy_browser')}?species=T-1"
        self.assertEqual(self.names("test"), ["Testini", "Testus", "Testus duo", "Testus unus"])
        self.assertEqual(self.names("testus"), ["Testus", "Testus duo", "Testus unus"])
        self.assertEqual(self.names("unu"), ["Testus unus"])
        self.assertEqual(knowledge.find("priscus"), [{"name": "Testus unus", "link": t1_browser,
                                                      "note": "described as Bostrichus priscus", "italic": True}])
        self.assertEqual((self.names("t"), self.names("nothing")), ([], []))

    def test_suggestions_and_enter(self):
        url = reverse("taxon_find")
        t1_browser = f"{reverse('taxonomy_browser')}?species=T-1"
        found = self.client.get(url, {"q": "unu", "list": 1})
        self.assertContains(found, t1_browser)
        self.assertContains(self.client.get(url, {"q": "<b>", "list": 1}), "Nothing found for “&lt;b&gt;”")
        self.assertRedirects(self.client.get(url, {"q": "unu"}), t1_browser, fetch_redirect_response=False)
        self.assertRedirects(self.client.get(url, {"q": "nothing"}), reverse("taxonomy_browser"), fetch_redirect_response=False)
        self.client.logout()
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)
