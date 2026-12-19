"""Strict taxonomic fact rules (knowledge_shared.py): 100% unanimous upward aggregation only, zero downward inheritance."""
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge, knowledge_edits as edits
from beetlesgallery.beetles_app.knowledge_shared import Shared, common, steps
from beetlesgallery.beetles_app.models import (
    FactGameAnswer,
    FactGameReader,
    KnowledgeConflict,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
    KnowledgeTaxon,
    KnowledgeVote,
    Taxon,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, evidence, fact, small_release
from beetlesgallery.beetles_app.test_knowledge_edits import EditCase
from beetlesgallery.beetles_app.testing import make_taxon

User = get_user_model()

PINE, SPRUCE = (("species", "Pinus radiata"), ("genus", "Pinus"), ("family", "Pinaceae")), (("genus", "Picea"), ("family", "Pinaceae"))

CLUTTER_PHRASES = (
    "across species",
    "Across species",
    "species with records",
    "from genus",
    "from its genus",
    "Shared by its species",
    "Shared by species",
    "kg-pill-above",
    "kg-agg-heading",
    'data-testid="inherited-trait-pill"',
    'data-testid="of-genus"',
)


class RuleTests(SimpleTestCase):
    def test_a_partner_from_exact_to_wide(self):
        self.assertEqual(steps("gbif:1", "Pinus radiata D.Don", "Pinaceae", "hosts"), PINE)
        self.assertEqual(steps("gbif:1", "Pinaceae", "Pinaceae", "hosts"), (("family", "Pinaceae"),))
        self.assertEqual(steps("text:conifers", "conifers", "", "hosts"), ())
        self.assertEqual(steps("gbif:9", "Thanasimus formicarius (L.)", "predatory beetles", "enemies")[-1], ("kind", "predatory beetles"))

    def test_what_all_have_is_said_as_exactly_as_they_agree(self):
        self.assertEqual(common([{PINE}, {PINE}, {PINE}]), {"of": 3, "all": [["species", "Pinus radiata", 3]], "most": []})
        self.assertEqual(common([{PINE}, {PINE}, {SPRUCE}]), {"of": 3, "all": [["family", "Pinaceae", 3]], "most": []})
        self.assertEqual(common([{PINE}, {PINE}]), {"of": 2, "all": [["species", "Pinus radiata", 2]], "most": []})
        self.assertEqual(common([{PINE}]), {"of": 1, "all": [["species", "Pinus radiata", 1]], "most": []})

    def test_partial_agreement_is_never_aggregated(self):
        # 4 of 5 (80%) on Pinus radiata is NOT aggregated; only 5 of 5 (100%) on Pinaceae survives
        found = common([{PINE}] * 4 + [{SPRUCE}])
        self.assertEqual(found, {"of": 5, "all": [["family", "Pinaceae", 5]], "most": []})
        self.assertEqual(common([{PINE}] * 3 + [{SPRUCE}]), {"of": 4, "all": [["family", "Pinaceae", 4]], "most": []})
        # Missing even one species in the group returns None
        self.assertIsNone(common([{PINE}, {PINE}, {PINE}], total=4))
        self.assertIsNone(common([], total=0))
        self.assertIsNone(common([]))

    def test_a_species_with_records_of_another_kind_of_plant_blocks_unanimity(self):
        self.assertIsNone(common([{PINE}, {PINE}, {()}]))

    def test_missing_record_on_even_one_species_blocks_group_aggregation(self):
        shared = Shared()
        for i in range(3):
            shared.add(f"species:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high")
            shared.add(f"species:{i}", "has_character_state", "frons.shape", "flat", "frons", "head", "shape", "", "high")
        # 3 of 4 species: neither hosts nor traits reach 100%
        self.assertEqual(shared.group({f"species:{i}": {} for i in range(4)}), {})
        # Once the 4th species also has both records, 4 of 4 (100%) is aggregated
        shared.add("species:3", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high")
        shared.add("species:3", "has_character_state", "frons.shape", "flat", "frons", "head", "shape", "", "high")
        grouped = shared.group({f"species:{i}": {} for i in range(4)})
        self.assertEqual(grouped["hosts"], {"of": 4, "all": [["species", "Pinus radiata", 4]], "most": []})
        self.assertEqual(grouped["traits"], [["frons.shape", "", "head", "frons", "shape", "flat", 4, 4]])

    def test_doubted_unsourced_and_contested_facts_are_blocked_from_shared(self):
        shared = Shared()
        for i in range(3):
            shared.add(f"species:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "doubted")
            shared.add(f"species:{i}", "has_host", "gbif:2", "Abies alba Mill.", "Pinaceae", "", "", "", "high", works=0)
            shared.add(f"genus:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high")
        self.assertEqual(shared.partners, {})

        # Disputed / against / opposing not_a_host on even ONE species blocks the claim for the whole group
        s2 = Shared()
        for i in range(2):
            s2.add(f"species:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high", works=2, fact_id=f"h{i}")
            s2.add(f"species:{i}", "has_character_state", "frons.shape", "flat", "frons", "head", "shape", "", "high", works=2, fact_id=f"t{i}")
        s2.add("species:1", "not_a_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "medium", works=1, fact_id="nh1")
        s2.add("species:1", "has_character_state", "frons.shape", "convex", "frons", "head", "shape", "", "medium", works=1, fact_id="tc1")
        self.assertEqual(s2.group({"species:0": {}, "species:1": {}}), {})

        # Conflict on an intermediate daughter taxon (e.g. a genus inside a tribe) also blocks parent rollup
        s3 = Shared()
        for i in range(2):
            s3.add(f"species:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high", works=2)
        s3.add("genus:A", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high", works=2, disputed=True)
        self.assertEqual(s3.group({"species:0": {}, "species:1": {}}, daughter_subjects={"genus:A"}), {})

    def test_a_country_hardly_any_work_names_does_not_count(self):
        boxes = {f"species:{i}": {"countries": {"MX": ["f", "Mexico", "few" if i == 0 else "", "North America"]}} for i in range(3)}
        self.assertNotIn("places", Shared().lists(boxes))
        boxes["species:0"]["countries"]["MX"][2] = "introduced"
        self.assertEqual(Shared().lists(boxes)["places"], {"of": 3, "all": [["country", "Mexico", 3]], "most": []})

    def test_traits_require_100_percent_of_all_species_for_same_character_and_sex(self):
        shared = Shared()
        for i, (state, sex) in enumerate([("flat", ""), ("flat", ""), ("flat", ""), ("convex", "male")]):
            shared.add(f"species:{i}", "has_character_state", "frons.shape", state, "frons", "head", "shape", sex, "medium")
        self.assertEqual(shared.traits([f"species:{i}" for i in range(4)]), [])
        shared.add("species:3", "has_character_state", "frons.shape", "flat", "frons", "head", "shape", "", "medium")
        self.assertEqual(
            shared.traits([f"species:{i}" for i in range(4)]),
            [["frons.shape", "", "head", "frons", "shape", "flat", 4, 4]],
        )


def unanimous_release():
    """Testus with 4 real species (T-1..T-4): ALL 4 share uncontested sourced Pinaceae host, Mexico place, and flat frons."""
    tables = small_release()
    tables["nodes"].append({"node_id": "gbif:3", "node_type": "plant", "props": '{"gbif_family": "Pinaceae"}'})
    # Clear f1 dispute / opposing f2 and f8 so all 4 species genuinely agree with sources & zero conflicts
    tables["facts"] = [f for f in tables["facts"] if f["fact_id"] not in ("f2", "f8")]
    for row in tables["facts"]:
        if row["fact_id"] == "f1":
            row["disputed"] = "False"
    tables["evidence"] = [
        ev for ev in tables["evidence"] if not (ev["fact_id"] == "f1" and ev["role"] != "support") and ev["fact_id"] != "f2"
    ]
    tables["conflicts"], tables["conflict_links"] = tables["conflicts"][1:], [
        {"conflict_id": "c3", "role": "flagged", "fact_id": "s1"}]
    # Give T-2 the same frons.shape=flat and Mexico occurrence so all 4 species agree 100%
    tables["facts"] += [
        fact("t2", "has_character_state", subject="species:T-2", object="state:y", object_label="flat", relations="frons.shape",
             statement="Testus duo has frons shape: flat"),
        fact("p2", "occurs_in", subject="species:T-2", object="country:MX", object_label="Mexico", relations="recorded"),
    ]
    tables["evidence"] += [evidence("f4"), evidence("f7"), evidence("t2"), evidence("p2")]
    for i in (3, 4):
        tables["species"].append({"species_id": f"species:T-{i}", "name": f"Testus no{i}", "genus": "Testus", "tribe": "Testini"})
        tables["facts"] += [
            fact(f"h{i}", "has_host", subject=f"species:T-{i}", object="gbif:3", object_label="Picea abies (L.) H.Karst."),
            fact(f"t{i}", "has_character_state", subject=f"species:T-{i}", object="state:y", object_label="flat", relations="frons.shape",
                 statement=f"Testus no{i} has frons shape: flat"),
            fact(f"p{i}", "occurs_in", subject=f"species:T-{i}", object="country:MX", object_label="Mexico", relations="recorded"),
        ]
        tables["evidence"] += [evidence(f"h{i}"), evidence(f"t{i}"), evidence(f"p{i}")]
    return tables


def family_release():
    """Testus with 5 species (T-1..T-5): T-1..T-4 share Pinaceae & T-1/T-3/T-4 share flat frons, while T-5 has NO records."""
    tables = small_release()
    tables["nodes"].append({"node_id": "gbif:3", "node_type": "plant", "props": '{"gbif_family": "Pinaceae"}'})
    tables["facts"] = [f for f in tables["facts"] if f["fact_id"] != "f8"]
    tables["conflicts"], tables["conflict_links"] = tables["conflicts"][1:], [
        {"conflict_id": "c3", "role": "flagged", "fact_id": "s1"}]
    for i in (3, 4, 5):
        tables["species"].append({"species_id": f"species:T-{i}", "name": f"Testus no{i}", "genus": "Testus", "tribe": "Testini"})
    for i in (3, 4):
        tables["facts"] += [
            fact(f"h{i}", "has_host", subject=f"species:T-{i}", object="gbif:3", object_label="Picea abies (L.) H.Karst."),
            fact(f"t{i}", "has_character_state", subject=f"species:T-{i}", object="state:y", object_label="flat", relations="frons.shape",
                 statement=f"Testus no{i} has frons shape: flat")]
        tables["evidence"] += [evidence(f"h{i}"), evidence(f"t{i}")]
    return tables


class UnanimousFamilyCase(KnowledgeCase):
    def setUp(self):
        super().setUp()
        for i in (3, 4):
            make_taxon(f"T-{i}", scientific_name=f"Testus no{i}", genus="Testus", species=f"no{i}", tribe="Testini", subfamily="Scolytinae")
        # Undetermined placeholder row must NEVER block 100% unanimity across real species
        make_taxon("T-9", scientific_name="Testus sp. undetermined", genus="Testus", tribe="Testini", subfamily="Scolytinae")

    def shared(self, subject="genus:Testus"):
        return KnowledgeTaxon.objects.get(pk=subject).glance["shared"]

    def genus(self, **query):
        return self.client.get(reverse("group_page", args=["genus", "Testus"]), query)

    def behind(self, **query):
        return self.client.get(reverse("group_shared", args=["genus", "Testus"]), query)


class FamilyCase(UnanimousFamilyCase):
    def setUp(self):
        super().setUp()
        make_taxon("T-5", scientific_name="Testus no5", genus="Testus", species="no5", tribe="Testini", subfamily="Scolytinae")


class GenusTests(UnanimousFamilyCase):
    def setUp(self):
        super().setUp()
        self.load(unanimous_release())

    def test_unanimous_facts_are_computed_when_a_release_is_loaded(self):
        shared = self.shared()
        self.assertEqual(shared["hosts"], {"of": 4, "all": [["family", "Pinaceae", 4]], "most": []})
        self.assertEqual(shared["places"], {"of": 4, "all": [["country", "Mexico", 4]], "most": []})
        self.assertEqual(shared["traits"], [["frons.shape", "", "head", "frons", "shape", "flat", 4, 4]])
        self.assertNotIn("fungi", shared)

    def test_working_it_out_again_gives_the_same(self):
        before = self.shared()
        edits.refresh_groups(["species:T-1"], ["species:T-1"])
        self.assertEqual(self.shared(), before)

    def test_groups_loaded_before_this_existed_get_it_at_the_first_update(self):
        before, row = self.shared(), KnowledgeTaxon.objects.get(pk="genus:Testus")
        del row.glance["shared"]
        row.save()
        self.assertNotContains(self.genus(), 'data-testid="shared-section-hosts"')
        edits.refresh_groups(["species:T-1"], [])
        self.assertEqual(self.shared(), before)

    def test_nothing_of_it_becomes_a_fact(self):
        self.assertFalse(KnowledgeFact.objects.filter(subject="genus:Testus").exclude(pk="g1").exists())

    def test_unanimous_higher_taxon_facts_show_sources_and_zero_clutter(self):
        for page in (self.genus(), self.genus(panel=1)):
            html = page.content.decode()
            for phrase in CLUTTER_PHRASES:
                self.assertNotIn(phrase, html)
            self.assertNotIn('id="kg-shared"', html)
            self.assertContains(page, 'data-testid="shared-section-hosts"', count=1)
            self.assertContains(page, 'data-testid="shared-section-places"', count=1)
            self.assertContains(page, 'data-testid="shared-trait-pill"', count=1)
            # Real source counts and clickable primary source links appear on unanimous items
            self.assertIn("Pinaceae", html)
            self.assertIn("Mexico", html)
            self.assertIn("flat", html)
            self.assertIn("https://example.org/a", html)
            # Hosts section has 1 direct fact (g1: Pinus) + 1 unanimous fact (Pinaceae) = 2 facts
            self.assertIn('<span class="digit-group">2</span> facts', html)
            # Distribution has 1 unanimous place (Mexico) = 1 place
            self.assertIn('<span class="digit-group">1</span> place', html)
            # Morphology has 1 unanimous trait (flat) = 1 trait
            self.assertIn('<span class="digit-group">1</span> trait', html)
            # Pinaceae is supported by doi:a + doi:b (2 distinct supporting sources)
            self.assertIn('<span class="digit-group">2</span> sources', html)
            # Mexico and flat are supported by doi:a (1 distinct supporting source)
            self.assertIn('<span class="digit-group">1</span> source', html)

    def test_unanimous_items_deduplicate_against_direct_higher_taxon_facts(self):
        # Add direct Pinaceae host, Mexico place, and flat frons trait on genus:Testus itself
        KnowledgeFact.objects.create(
            fact_id="g-pinaceae", subject="genus:Testus", section=KnowledgeFact.Section.HOSTS,
            predicate="has_host", target="gbif:99", label="Pinaceae", group="Pinaceae", works=2, in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="g-mx", subject="genus:Testus", section=KnowledgeFact.Section.PLACES,
            predicate="occurs_in", target="country:MX", label="Mexico", group="Mexico", region="North America",
            works=1, in_release=True,
        )
        KnowledgeFact.objects.create(
            fact_id="g-flat", subject="genus:Testus", section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state", target="frons.shape", label="flat", group="frons", region="head",
            aspect="shape", works=1, in_release=True,
        )
        page = self.genus(panel=1)
        self.assertNotContains(page, 'data-testid="shared-section-hosts"')
        self.assertNotContains(page, 'data-testid="shared-section-places"')
        self.assertNotContains(page, 'data-testid="shared-trait-pill"')
        self.assertContains(page, 'data-fact="g-pinaceae"')
        self.assertContains(page, 'data-fact="g-mx"')
        self.assertContains(page, 'data-fact="g-flat"')

    def test_clicking_unanimous_fact_shows_supporting_sources_and_species(self):
        page = self.behind(kind="hosts", level="family", value="Pinaceae")
        html = page.content.decode()
        self.assertIn('data-dialog-title="Fact sources"', html)
        self.assertIn('data-testid="sharing-sources"', html)
        self.assertIn("Wood (1990). On Testus", html)
        self.assertIn("https://example.org/a", html)
        self.assertIn("Schedl (1950). Beetles", html)
        self.assertEqual(len(page.context["sources"]), 2)
        self.assertEqual(page.context["has"], [("Testus duo", "s1"), ("Testus no3", "h3"), ("Testus no4", "h4"), ("Testus unus", "f1")])
        self.assertContains(page, 'data-fact="h3"')

        page = self.behind(kind="hosts", level="species", value="Picea abies")
        self.assertEqual((page.context["n_has"], page.context["others"]), (2, ["Testus duo", "Testus unus"]))

        page = self.behind(kind="traits", level="state", value="flat", character="frons.shape")
        self.assertEqual([one for one, _ in page.context["has"]], ["Testus duo", "Testus no3", "Testus no4", "Testus unus"])
        self.assertContains(page, "frons, shape")
        self.assertContains(page, 'data-testid="sharing-sources"')

        page = self.behind(kind="places", level="country", value="Mexico")
        self.assertEqual(page.context["n_has"], 4)
        self.assertContains(page, 'data-testid="sharing-sources"')
        self.assertContains(page, "https://example.org/a")

    def test_clicking_map_country_matches_by_iso_code_and_includes_direct_group_sources(self):
        from beetlesgallery.beetles_app.knowledge_models import KnowledgeEvidence, KnowledgeSource

        # Rename one species' stored country label while keeping ISO code MX to verify code-based lookup
        kt3 = KnowledgeTaxon.objects.get(pk="species:T-3")
        kt3.glance["countries"]["MX"][1] = "United Mexican States"
        kt3.save()

        # Add a direct higher-taxon country fact with its own source so direct group citations also appear
        direct_src = KnowledgeSource.objects.create(
            source_id="doi:mx-group", citation="Atkinson (2024). Bark beetles of Mexico.", doi="10.1000/mx-group", year=2024
        )
        direct_fact = KnowledgeFact.objects.create(
            fact_id="g-mx-direct", subject="genus:Testus", section=KnowledgeFact.Section.PLACES,
            predicate="occurs_in", target="country:MX", label="Mexico", group="Mexico", region="North America",
            level="high", works=1, in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=direct_fact, source=direct_src, supports=True, url="https://example.org/mx-group", year=2024,
        )

        page = self.behind(kind="places", level="country", value="Mexico", code="MX")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["n_has"], 4)
        self.assertContains(page, "Atkinson (2024). Bark beetles of Mexico.")
        self.assertContains(page, "https://example.org/mx-group")

    def test_every_line_on_the_page_leads_to_all_species(self):
        shown = self.genus().context["shared"]
        lines = [one for row in shown["lists"] for one in row["all"]] + [one for _, some in shown["parts"] for one in some]
        self.assertEqual(len(lines), 3)
        for one in lines:
            with self.subTest(one["name"]):
                page = self.client.get(one["link"])
                self.assertEqual((page.context["n_has"], page.context["n_others"]), (4, 0))

    def test_stale_partial_and_most_entries_in_db_are_strictly_filtered_at_render_time(self):
        # Simulate an already-loaded DB with old 80% ("most") and partial-coverage ("of < total_species") rows
        row = KnowledgeTaxon.objects.get(pk="genus:Testus")
        row.glance["shared"] = {
            "hosts": {"of": 3, "all": [["family", "Fagaceae", 3]], "most": [["genus", "Quercus", 2]]},
            "fungi": {"of": 4, "all": [], "most": [["genus", "Ophiostoma", 3]]},
            "places": {"of": 3, "all": [["country", "Brazil", 3]], "most": []},
            "traits": [
                ["frons.shape", "", "head", "frons", "shape", "rugose", 3, 4],   # n < of (75%)
                ["body.colour", "", "body", "body", "colour", "black", 3, 3],    # of < 4 (partial coverage)
            ],
        }
        row.save(update_fields=["glance"])

        for page in (self.genus(), self.genus(panel=1)):
            self.assertNotContains(page, 'data-testid="shared-section-hosts"')
            self.assertNotContains(page, 'data-testid="shared-section-fungi"')
            self.assertNotContains(page, 'data-testid="shared-section-places"')
            self.assertNotContains(page, 'data-testid="shared-trait-pill"')
            self.assertEqual(page.context["shared_places"], [])
            # Distribution still renders when glance.countries holds the group map, with zero stale shared rows
            self.assertContains(page, 'id="kg-places"')
            self.assertContains(page, 'data-testid="map"')
            self.assertNotContains(page, 'id="kg-traits"')
            self.assertNotContains(page, "Fagaceae")
            self.assertNotContains(page, "Quercus")
            self.assertNotContains(page, "Ophiostoma")
            self.assertNotContains(page, "Brazil")
            self.assertNotContains(page, "rugose")
            self.assertNotContains(page, "black")
            self.assertEqual(page.context["shared"]["lists"], [])
            self.assertEqual(page.context["shared"]["parts"], [])

        # Clearing map countries too omits #kg-places completely
        row.glance.pop("countries", None)
        row.save(update_fields=["glance"])
        for page in (self.genus(), self.genus(panel=1)):
            self.assertNotContains(page, 'id="kg-places"')

    def test_unknown_lines_are_not_found(self):
        for query in ({}, {"kind": "nonsense", "level": "x", "value": "y"}, {"kind": "hosts", "level": "family", "value": "Fagaceae"}):
            self.assertEqual(self.behind(**query).status_code, 404)

    def test_it_needs_an_account(self):
        self.client.logout()
        self.assertEqual(self.behind(kind="hosts", level="family", value="Pinaceae").status_code, 302)


class PartialCoverageAndNoDownwardInheritanceTests(FamilyCase):
    def setUp(self):
        super().setUp()
        self.load(family_release())

    def test_partial_coverage_genus_aggregates_nothing(self):
        # 4 of 5 species share Pinaceae and 3 of 5 share flat frons: neither is 100%, so shared is empty
        self.assertEqual(self.shared(), {})
        for page in (self.genus(), self.genus(panel=1)):
            self.assertNotContains(page, 'data-testid="shared-section-hosts"')
            self.assertNotContains(page, 'data-testid="shared-trait-pill"')
            # Only direct genus fact g1 (Pinus L.) appears; zero species-derived rows
            self.assertEqual(page.context["lists"][0]["shared"], [])
            self.assertEqual([f.pk for f in page.context["lists"][0]["facts"]], ["g1"])
            for phrase in CLUTTER_PHRASES:
                self.assertNotContains(page, phrase)

    def test_species_never_inherits_traits_or_hints_from_genus(self):
        # Even when genus:Testus has direct facts (g1) AND stale shared traits/hosts, T-5 inherits NOTHING
        row = KnowledgeTaxon.objects.get(pk="genus:Testus")
        row.glance["shared"] = {
            "hosts": {"of": 5, "all": [["family", "Pinaceae", 5]], "most": []},
            "traits": [["frons.shape", "", "head", "frons", "shape", "flat", 5, 5]],
        }
        row.save(update_fields=["glance"])

        for page in (self.page("T-5"), self.page("T-5", panel=1)):
            html = page.content.decode()
            facts_html = html[html.index('data-testid="taxon-facts"'):]
            self.assertEqual(page.context["n_from_group"], 0)
            self.assertEqual(page.context["hints"], [])
            self.assertEqual(page.context["lists"], [])
            self.assertEqual(page.context["traits"], [])
            self.assertEqual(page.context["n_facts"], 0)
            self.assertIn("morphology", page.context["gaps"])
            self.assertIn("host plants", page.context["gaps"])
            self.assertIn('data-testid="no-facts"', facts_html)
            self.assertNotIn('id="kg-traits"', facts_html)
            self.assertNotIn("Pinaceae", facts_html)
            self.assertNotIn("frons", facts_html)
            self.assertNotIn("flat", facts_html)
            self.assertNotIn('data-fact="g1"', facts_html)
            for phrase in CLUTTER_PHRASES:
                self.assertNotIn(phrase, facts_html)

        # Direct helper calls also return empty
        sp5 = Taxon.objects.get(valid_species_id="T-5")
        self.assertEqual(knowledge.inherited(sp5, [], genus_shares=row.glance["shared"]), [])
        self.assertEqual(knowledge.hints(sp5, {KnowledgeFact.Section.HOSTS}, genus_shares=row.glance["shared"]), {})

    def test_species_with_no_facts_never_shows_direct_genus_facts_as_hints(self):
        self.load(small_release())
        KnowledgeFact.objects.filter(pk="s1").update(in_release=False)
        page = self.page("T-2")
        self.assertEqual(page.context["hints"], [])
        self.assertNotContains(page, "Sources say of its genus")
        self.assertNotContains(page, 'data-fact="g1"')
        self.assertNotContains(page, 'data-testid="of-genus"')

    def test_the_download_has_only_what_sources_say(self):
        text = b"".join(self.client.get(reverse("species_csv", args=["T-5"])).streaming_content).decode()
        self.assertNotIn("flat", text)

    def test_a_species_without_a_genus(self):
        Taxon.objects.filter(valid_species_id="T-5").update(genus="")
        self.assertEqual(self.page("T-5").status_code, 200)


@override_settings(FACTS_IN_BACKGROUND=False)
class UpdateTests(UnanimousFamilyCase, EditCase):
    def setUp(self):
        super().setUp()
        self.load(unanimous_release())
        self.as_editor()

    def test_removing_one_species_host_clears_unanimous_genus_host(self):
        self.assertIn("hosts", self.shared())
        self.send("h3", "remove", note="Another beetle")
        # 3 of 4 species is no longer 100% unanimous
        self.assertNotIn("hosts", self.shared())
        self.assertIn("traits", self.shared())
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')

    def test_removing_one_species_trait_clears_unanimous_genus_trait(self):
        self.assertIn("traits", self.shared())
        self.send("t3", "remove", note="Another beetle")
        self.assertNotIn("traits", self.shared())
        self.assertIn("hosts", self.shared())
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-trait-pill"')

    def test_adding_a_species_without_records_clears_unanimity_on_refresh(self):
        make_taxon("T-5", scientific_name="Testus no5", genus="Testus", species="no5", tribe="Testini", subfamily="Scolytinae")
        # Even before refresh, render-time filter blocks stale 4-of-4 entries because Taxon now has 5 real species
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-trait-pill"')
        # After refresh, stored glance["shared"] is also empty
        edits.refresh_groups(["species:T-1"], [])
        self.assertEqual(self.shared(), {})

    def test_live_daughter_contest_conflict_or_missing_source_blocks_parent_immediately(self):
        # Baseline: all 4 species unanimously share Pinaceae, Mexico, and flat frons
        self.assertContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')
        self.assertContains(self.genus(panel=1), 'data-testid="shared-section-places"')
        self.assertContains(self.genus(panel=1), 'data-testid="shared-trait-pill"')

        # 1. Contradicting evidence (supports=False) on ONE daughter species blocks Pinaceae immediately (even before refresh!)
        src_c = KnowledgeSource.objects.get(pk="doi:c")
        dispute_ev = KnowledgeEvidence.objects.create(fact_id="h3", source=src_c, supports=False)
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')
        dispute_ev.delete()
        self.assertContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')

        # 2. Unresolved user flag (KnowledgeVote agrees=False) on ONE daughter species blocks Mexico immediately
        flagger = User.objects.create_user("shared_flagger", password="pw")
        vote = KnowledgeVote.objects.create(fact_id="p3", user=flagger, agrees=False, reason="doubtful")
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-section-places"')
        vote.delete()
        self.assertContains(self.genus(panel=1), 'data-testid="shared-section-places"')

        # 3. Proven-reader Fact Check contested signal on ONE daughter species blocks flat frons immediately
        r1 = User.objects.create_user("shared_reader_1", password="pw")
        r2 = User.objects.create_user("shared_reader_2", password="pw")
        FactGameReader.objects.create(player=r1, proven=True)
        FactGameReader.objects.create(player=r2, proven=True)
        a1 = FactGameAnswer.objects.create(
            player=r1, question="sq-1", fact_id="t3", subject="species:T-3",
            section="traits", predicate="has_character_state", source_id="doi:a", choice=FactGameAnswer.Choice.NO,
        )
        a2 = FactGameAnswer.objects.create(
            player=r2, question="sq-2", fact_id="t3", subject="species:T-3",
            section="traits", predicate="has_character_state", source_id="doi:a", choice=FactGameAnswer.Choice.ABSENT,
        )
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-trait-pill"')
        a1.delete()
        a2.delete()
        self.assertContains(self.genus(panel=1), 'data-testid="shared-trait-pill"')

        # 4. Unsettled KnowledgeConflict referencing ONE daughter species' fact blocks it immediately
        conf = KnowledgeConflict.objects.create(
            conflict_id="c-live-host", subject="species:T-4", kind="host conflict", topic="Picea abies",
            side_a="host", side_b="not host", facts_a=["h4"], facts_b=[],
        )
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')
        conf.delete()
        self.assertContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')

        # 5. Missing source (works=0 and zero supporting evidence) on ONE daughter species blocks it immediately
        KnowledgeEvidence.objects.filter(fact_id="h4").delete()
        KnowledgeFact.objects.filter(pk="h4").update(works=0)
        self.assertNotContains(self.genus(panel=1), 'data-testid="shared-section-hosts"')
        # Refresh also persists the exclusion
        edits.refresh_groups(["species:T-4"], [])
        self.assertNotIn("hosts", self.shared())

    def test_sharing_excludes_blocked_species_citations_and_keeps_valid_country_with_doubted_subdivision(self):
        # Species T-4 has an extra supporting host fact with its own source; blocking T-4 must exclude BOTH its facts' citations
        extra_src = KnowledgeSource.objects.create(
            source_id="doi:extra-leak", citation="Leak (2025). Must not appear.", doi="10.1000/leak", year=2025,
        )
        extra_host = KnowledgeFact.objects.create(
            fact_id="h4-extra", subject="species:T-4", section=KnowledgeFact.Section.HOSTS,
            predicate="has_host", target="gbif:3", label="Picea abies", group="Pinaceae", works=1, in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=extra_host, source=extra_src, supports=True, url="https://example.org/leak", year=2025)
        dispute_src = KnowledgeSource.objects.get(pk="doi:c")
        KnowledgeEvidence.objects.create(fact_id="h4", source=dispute_src, supports=False)

        host_popup = self.behind(kind="hosts", level="family", value="Pinaceae")
        self.assertEqual(host_popup.status_code, 200)
        self.assertNotIn("Leak (2025). Must not appear.", host_popup.content.decode("utf-8"))

        # Valid uncontested country:DE fact plus a separate doubted subdivision:DE-BY fact must NOT 404 on country map click
        de_src = KnowledgeSource.objects.create(
            source_id="doi:de-ok", citation="Mueller (2024). German beetles.", doi="10.1000/de-ok", year=2024,
        )
        de_country = KnowledgeFact.objects.create(
            fact_id="p-de-country", subject="species:T-1", section=KnowledgeFact.Section.PLACES,
            predicate="occurs_in", target="country:DE", label="Germany", group="Germany", region="Europe",
            works=1, in_release=True,
        )
        de_sub = KnowledgeFact.objects.create(
            fact_id="p-de-sub", subject="species:T-1", section=KnowledgeFact.Section.PLACES,
            predicate="occurs_in", target="subdivision:DE-BY", label="Bavaria", group="Germany", region="Europe",
            works=1, in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=de_country, source=de_src, supports=True, url="https://example.org/de", year=2024)
        KnowledgeEvidence.objects.create(fact=de_sub, source=de_src, supports=True, url="https://example.org/de", year=2024)
        KnowledgeEvidence.objects.create(fact=de_sub, source=dispute_src, supports=False)

        de_popup = self.behind(kind="places", level="country", value="Germany", code="DE")
        self.assertEqual(de_popup.status_code, 200)
        self.assertContains(de_popup, "Mueller (2024). German beetles.")

    def test_summary_length_does_not_link_to_non_body_length_measurement(self):
        # Replace T-1 size facts with a non-body-length measurement (pronotum width)
        KnowledgeFact.objects.filter(subject="species:T-1", section=KnowledgeFact.Section.SIZE).delete()
        pw_fact = KnowledgeFact.objects.create(
            fact_id="pw-1", subject="species:T-1", section=KnowledgeFact.Section.SIZE,
            predicate="has_measurement", target="", label="1.1 mm", aspect="pronotum width",
            level="high", works=2, in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=pw_fact, source=KnowledgeSource.objects.get(pk="doi:a"), supports=True,
            url="https://example.org/pw", year=1990,
        )
        summary = self.page("T-1").context["glance"]
        self.assertEqual(summary["length"], "")
        self.assertEqual(summary["length_fact_id"], "")
        self.assertEqual(summary["length_source_url"], "")

