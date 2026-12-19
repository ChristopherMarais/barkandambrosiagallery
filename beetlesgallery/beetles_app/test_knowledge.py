"""
The facts on the species and group pages: loading a release of the knowledge graph, the pages, the pop-up with the
sources, and the CSV. The release here is a made-up one with a few rows per table.
"""
import csv
import gzip
import io
import tempfile
from pathlib import Path

from django.core.management import CommandError, call_command
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge, knowledge_load
from beetlesgallery.beetles_app.models import (KnowledgeConflict, KnowledgeDescription, KnowledgeEvidence, KnowledgeFact,
                                               KnowledgeKey, KnowledgeRelease, KnowledgeSource, Synonym, Taxon)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_taxon

FACT = {"object": "", "object_label": "", "measurement": "", "statement": "", "relations": "", "level": "medium",
        "n_independent": "1", "n_disputing": "0", "disputed": "False"}
EVIDENCE = {"role": "support", "url": "https://example.org/a", "year": "1990.0", "source_kind": "paper", "method": "llm_facts+checks",
            "locator": "p. 12", "relation": "host", "is_second_hand": "False"}


def fact(fact_id, predicate, subject="species:T-1", **more):
    return {**FACT, "fact_id": fact_id, "subject": subject, "predicate": predicate, **more}


def evidence(fact_id, source_id="doi:a", **more):
    return {**EVIDENCE, "fact_id": fact_id, "source_id": source_id, **more}


def small_release():
    """{table: rows}; a test changes what it needs before writing it."""
    return {
        "nodes": [
            {"node_id": "gbif:1", "node_type": "plant", "props": '{"gbif_family": "Pinaceae"}'},
            {"node_id": "gbif:2", "node_type": "fungus", "props": '{"gbif_family": "Ophiostomataceae", "gbif_kingdom": "Fungi"}'},
        ],
        "species": [{"species_id": "species:T-1", "name": "Testus unus", "genus": "Testus", "tribe": "Testini"},
                    {"species_id": "species:T-2", "name": "Testus duo", "genus": "Testus", "tribe": "Testini"}],
        "higher_taxa": [{"node_id": "genus:Testus", "name": "Testus", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"}],
        "size_estimates": [
            {"valid_species_id": "T-1", "est_mm": "2.25", "lo_mm": "2.0", "hi_mm": "2.5", "method": "measured"},
            {"valid_species_id": "T-2", "est_mm": "9", "lo_mm": "8", "hi_mm": "10", "method": "genus_prior"},
        ],
        "country_regions": [{"country_iso2": "MX", "country": "Mexico", "continent": "North America"}],
        "morph_entities": [{"entity_id": "elytral_declivity", "label": "elytral declivity", "region": "elytra"},
                           {"entity_id": "frons", "label": "frons", "region": "head"}],
        "morph_subparts": [{"subpart_id": "interstria_1", "label": "interstria 1 (sutural)"}],
        "morph_attributes": [{"attribute_id": "armature", "label": "armature"}, {"attribute_id": "shape", "label": "shape"},
                             {"attribute_id": "ratio", "label": "ratio"}],
        "morph_characters": [
            {"character_id": "elytral_declivity.interstria_1.armature", "entity_id": "elytral_declivity",
             "subpart_id": "interstria_1", "attribute_id": "armature"},
            {"character_id": "frons.shape", "entity_id": "frons", "subpart_id": "", "attribute_id": "shape"},
            {"character_id": "frons.ratio.num", "entity_id": "frons", "subpart_id": "", "attribute_id": "ratio"}],
        "facts": [
            fact("f1", "has_host", object="gbif:1", object_label="Pinus radiata D.Don", relations="breeding host; host",
                 statement="Testus unus has the host plant Pinus radiata", n_independent="3", level="high", disputed="True"),
            fact("f2", "not_a_host", object="gbif:1", object_label="Pinus radiata D.Don", relations="not a host",
                 statement="Testus unus is reported not to use the plant Pinus radiata"),
            fact("f3", "not_associated_with", object="gbif:2", object_label="Ophiostoma Syd.", relations="not associated"),
            fact("f4", "occurs_in", object="subdivision:MX-CHP", object_label="MX-CHP", relations="recorded; type locality",
                 level="high"),
            fact("f5", "has_measurement", measurement="body_length|female|None|2.0|2.50", level="high"),
            fact("f6", "has_character_state", object="state:x", object_label="tuberculate",
                 relations="elytral_declivity.interstria_1.armature", statement="Testus unus has ... tuberculate (female)"),
            fact("f7", "has_character_state", object="state:y", object_label="flat", relations="frons.shape",
                 statement="Testus unus has frons shape: flat"),
            fact("f8", "has_character_state", object="state:z", object_label="convex", relations="frons.shape",
                 statement="Testus unus has frons shape: convex"),
            fact("f9", "has_character_value", relations="frons.ratio.num", measurement="frons ratio|male|1.5|1.5|2.0",
                 statement="Testus unus frons ratio: 1.5-2 ratio (male)"),
            fact("g1", "has_host", subject="genus:Testus", object="gbif:1", object_label="Pinus L."),
            fact("s1", "has_host", subject="species:T-2", object="gbif:1", object_label="Pinus L.", level="high"),
        ],
        "evidence": [
            evidence("f1"), evidence("f1", locator="p. 13"), evidence("f1", "doi:b", url="javascript:alert(1)", locator="p. sec4"),
            evidence("f1", "doi:c", role="dispute"), evidence("f2", "doi:c"), evidence("g1"), evidence("s1"),
        ],
        "sources": [
            {"source_id": "doi:a", "citation": "Wood (1990). On &lt;i&gt;Testus&lt;/i&gt;", "year": "1990.0", "doi": "a", "url": "https://example.org/a"},
            {"source_id": "doi:b", "citation": "Schedl (1950). Beetles", "year": "", "doi": "", "url": "javascript:alert(1)"},
            {"source_id": "doi:c", "citation": "Blandford (1896). Not so", "year": "1896", "doi": "", "url": ""},
            {"source_id": "ncbi:nuccore", "citation": "NCBI", "year": "", "doi": "", "url": ""},
        ],
        "edges": [
            {"subject": "species:T-1", "predicate": "has_sequences", "object": "marker:COI", "source_id": "ncbi:nuccore",
             "url": "https://example.org/coi", "props": '{"n_records": 4}'},
            {"subject": "species:T-1", "predicate": "has_host", "object": "gbif:1", "source_id": "doi:a", "url": "", "props": ""},
        ],
        "conflicts": [
            {"conflict_id": "c1", "kind": "different character state", "subject": "species:T-1", "object": "character:frons.shape",
             "object_name": "frons shape", "summary": "", "side_a_label": "flat", "side_b_label": "convex"},
            {"conflict_id": "c2", "kind": "same work states both values", "subject": "species:T-1", "object": "character:x",
             "object_name": "x", "summary": "", "side_a_label": "a", "side_b_label": "b"},
            {"conflict_id": "c3", "kind": "size_outlier", "subject": "species:T-2", "object": "body_length", "object_name": "",
             "summary": "Testus duo body length: 9.00 mm in one work against 1.00-2.00 mm in 3 other works",
             "side_a_label": "this measurement", "side_b_label": "other works"},
        ],
        "conflict_links": [{"conflict_id": "c1", "role": "a", "fact_id": "f7"}, {"conflict_id": "c1", "role": "b", "fact_id": "f8"},
                           {"conflict_id": "c1", "role": "flagged", "fact_id": "f7"}],
        "key_catalog": [{"key_uid": "1", "bark_beetle_key": "True"}, {"key_uid": "2", "bark_beetle_key": "False"}],
        "species_keys": [
            {"species_id": "species:T-1", "key_id": "key:1", "key_title": "Key to Testus", "year": "1982", "complete_path": "True",
             "citation": "Wood (1982)", "url": "https://example.org/key"},
            {"species_id": "species:T-1", "key_id": "key:2", "key_title": "Key to the mites of Testus", "year": "1984",
             "complete_path": "True", "citation": "Moser (1984)", "url": ""},
        ],
        "descriptions": [
            {"species_id": "species:T-1", "source_id": "doi:a", "citation": "Wood (1990)", "pub_year": "1990", "url": "",
             "is_original_description": original, "is_morphological": "True", "is_duplicate": "False"} for original in ("False", "True")
        ] + [{"species_id": "species:T-1", "source_id": "doi:c", "citation": "A list of places", "pub_year": "1896", "url": "",
              "is_original_description": "False", "is_morphological": "False", "is_duplicate": "False"}],
    }


def write(folder, tables):
    for name, rows in tables.items():
        columns = list(dict.fromkeys(c for row in rows for c in row))
        with gzip.open(Path(folder) / f"{name}.csv.gz", "wt", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, columns)
            writer.writeheader()
            writer.writerows(rows)


class KnowledgeCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.one = make_taxon("T-1", scientific_name="Testus unus", scientific_name_authority="Wood, 1990", genus="Testus",
                              species="unus", tribe="Testini", subfamily="Scolytinae")
        self.two = make_taxon("T-2", scientific_name="Testus duo", genus="Testus", species="duo", tribe="Testini",
                              subfamily="Scolytinae")
        self.client.force_login(self.user)

    def load(self, tables=None, version="v1"):
        with tempfile.TemporaryDirectory() as folder:
            write(folder, tables or small_release())
            call_command("load_knowledge", folder, release=version, stdout=io.StringIO())

    def page(self, species_id="T-1", **query):
        params = {"panel": "1", **query}
        return self.client.get(reverse("species_page", args=[species_id]), params)


class LoadTests(KnowledgeCase):
    def row(self, fact_id, *fields):
        return KnowledgeFact.objects.values_list(*fields).get(pk=fact_id)

    def test_each_kind_of_fact_becomes_words(self):
        self.load()
        shown = ("section", "label", "group", "region", "aspect", "sex")
        self.assertEqual(self.row("f1", *shown), ("hosts", "Pinus radiata D.Don", "Pinaceae", "", "breeding host", ""))
        self.assertEqual(self.row("f3", *shown), ("fungi", "Ophiostoma Syd.", "Ophiostomataceae", "", "not associated", ""))
        self.assertEqual(self.row("f4", *shown), ("places", "Chiapas", "Mexico", "North America", "type locality", ""))
        self.assertEqual(self.row("f5", *shown), ("size", "2–2.5 mm", "", "", "body length", "female"))
        self.assertEqual(self.row("f6", *shown), ("traits", "tuberculate", "elytral declivity", "elytra", "interstria 1 armature", "female"))
        self.assertEqual(self.row("f9", *shown), ("traits", "1.5–2", "frons", "head", "ratio", "male"))
        self.assertEqual(self.row("dna:species:T-1:marker:COI", *shown), ("dna", "COI", "", "", "4 sequences", ""))

    def test_sources_are_counted_once_and_say_where(self):
        self.load()
        rows = KnowledgeEvidence.objects.filter(fact="f1").order_by("source_id").values_list("source_id", "supports", "where", "by_computer")
        self.assertEqual(list(rows), [("doi:a", True, "p. 12", True), ("doi:b", True, "section 4", True), ("doi:c", False, "p. 12", True)])
        source = KnowledgeSource.objects.get(pk="doi:a")
        self.assertEqual((source.citation, source.kind, source.year), ("Wood (1990). On Testus", "paper", 1990))

    def test_only_web_addresses_become_links(self):
        self.load()
        self.assertEqual(KnowledgeSource.objects.get(pk="doi:b").url, "")
        self.assertFalse(KnowledgeEvidence.objects.filter(url__startswith="javascript").exists())

    def test_only_differences_between_sources_are_kept(self):
        self.load()
        self.assertEqual(set(KnowledgeConflict.objects.values_list("conflict_id", flat=True)), {"c1", "c3"})
        size = KnowledgeConflict.objects.get(pk="c3")
        self.assertEqual((size.side_a, size.side_b), ("9.00 mm", "1.00-2.00 mm in 3 other works"))

    def test_keys_to_other_animals_and_texts_that_describe_nothing_are_left_out(self):
        self.load()
        self.assertEqual([k.title for k in KnowledgeKey.objects.all()], ["Key to Testus"])
        self.assertEqual([(d.citation, d.original) for d in KnowledgeDescription.objects.all()], [("Wood (1990)", True)])

    def test_a_new_release_updates_facts_in_place_and_hides_the_ones_it_dropped(self):
        self.load()
        newer = small_release()
        newer["facts"] = [f for f in newer["facts"] if f["fact_id"] != "f2"]
        newer["evidence"] = [e for e in newer["evidence"] if e["fact_id"] != "f2"]
        newer["facts"][0]["n_independent"] = "5"
        self.load(newer, "v2")
        self.assertEqual(self.row("f1", "works", "in_release"), (5, True))
        self.assertEqual(self.row("f2", "in_release"), (False,))
        self.assertEqual(KnowledgeEvidence.objects.filter(fact="f1").count(), 3)
        self.assertEqual(KnowledgeEvidence.objects.filter(fact="f2").count(), 1)   # kept with the hidden fact
        self.assertEqual(knowledge.release().version, "v2")
        self.load()   # and it comes back when a release has it again
        self.assertEqual(self.row("f2", "in_release"), (True,))

    def test_a_release_that_fails_changes_nothing(self):
        self.load()
        for table, row, message in (("evidence", evidence("no-such-fact"), "does not have"),
                                    ("facts", fact("new", "eats"), "does not know yet: eats")):
            with self.subTest(message):
                broken = small_release()
                broken[table].append(row)
                with self.assertRaisesMessage(CommandError, message):
                    self.load(broken, "v2")
                self.assertEqual(knowledge.release().version, "v1")
                self.assertEqual(KnowledgeEvidence.objects.filter(fact="f1").count(), 3)

    def test_another_folder_is_refused_in_words(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesMessage(CommandError, "facts.csv.gz"):
            call_command("load_knowledge", folder, release="v1", stdout=io.StringIO())
        self.assertFalse(KnowledgeRelease.objects.exists())

    def test_a_new_species_list_does_not_delete_facts(self):
        self.load()
        Taxon.objects.all().delete()
        self.assertTrue(KnowledgeFact.objects.filter(subject="species:T-1").exists())


class SpeciesPageTests(KnowledgeCase):
    def test_the_page_shows_images_names_and_facts(self):
        self.load()
        make_beetle(taxon=self.one)
        Synonym.objects.create(taxon=self.one, name_id="N-9", described_scientific_name="Bostrichus unus")
        page = self.page()
        for text in ("Pinus radiata", "Chiapas", "tuberculate", "2.2 mm",
                     "Key to Testus", "First description", "COI"):
            self.assertContains(page, text)
        self.assertContains(page, 'data-fact="f1"')
        self.assertEqual(page.context["authority"], "Wood, 1990")
        self.assertEqual(page.context["n_images"], 1)
        self.assertRedirects(
            self.client.get(reverse("species_page", args=["T-1"])),
            f"{reverse('taxonomy_browser')}?species=T-1",
            fetch_redirect_response=False,
        )

    def test_where_sources_differ(self):
        self.load()
        both = self.page().context["conflicts"]
        self.assertEqual([(c["topic"], [s["says"] for s in c["sides"]]) for c in both],
                         [("Pinus radiata", ["a host", "not a host"]), ("frons shape", ["flat", "convex"])])

    def test_without_a_release_the_page_still_shows_the_species(self):
        self.assertRedirects(
            self.client.get(reverse("species_page", args=["T-1"])),
            f"{reverse('taxonomy_browser')}?species=T-1",
            fetch_redirect_response=False,
        )
        self.assertEqual(self.page(panel=1).content.strip(), b"")

    def test_a_species_with_no_facts_says_so(self):
        tables = small_release()
        tables["facts"] = [f for f in tables["facts"] if f["fact_id"] != "s1"]
        tables["evidence"] = [e for e in tables["evidence"] if e["fact_id"] != "s1"]
        self.load({**tables, "size_estimates": [], "conflicts": tables["conflicts"][:1]})
        self.assertContains(self.page("T-2"), 'data-testid="no-facts"')

    def test_hidden_facts_are_not_shown(self):
        self.load()
        KnowledgeFact.objects.filter(pk="f7").update(in_release=False)
        self.assertNotContains(self.page(), 'data-fact="f7"')

    def test_the_panel_is_the_facts_only(self):
        self.load()
        panel = self.page(panel=1)
        self.assertContains(panel, 'data-testid="taxon-facts"')
        self.assertNotContains(panel, "<html")

    def test_unknown_species(self):
        self.assertEqual(self.client.get(reverse("species_page", args=["nope"])).status_code, 404)
        self.assertEqual(self.page("nope").status_code, 404)

    def test_the_pages_need_an_account_like_the_taxonomy_browser(self):
        self.load()
        self.client.logout()
        for url in (reverse("species_page", args=["T-1"]), reverse("species_csv", args=["T-1"]), reverse("fact_card", args=["f1"]),
                    reverse("group_page", args=["genus", "Testus"]), reverse("group_csv", args=["genus", "Testus"])):
            self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)


class GroupPageTests(KnowledgeCase):
    def test_a_genus_has_its_own_facts_and_lists_its_species(self):
        self.load()
        page = self.client.get(reverse("group_page", args=["genus", "testus"]))
        self.assertContains(page, 'data-fact="g1"')
        self.assertEqual([f.pk for part in page.context["lists"] for f in part["facts"]], ["g1"])
        self.assertNotContains(page, 'data-fact="f6"')
        self.assertEqual([c["name"] for c in page.context["children"]], ["Testus duo", "Testus unus"])

    def test_a_tribe_lists_genera_and_a_subfamily_tribes(self):
        for rank, name, below in (("tribe", "Testini", "Testus"), ("subfamily", "Scolytinae", "Testini")):
            page = self.client.get(reverse("group_page", args=[rank, name]))
            self.assertEqual([c["name"] for c in page.context["children"]], [below])

    def test_unknown_group(self):
        self.assertEqual(self.client.get(reverse("group_page", args=["genus", "Nope"])).status_code, 404)


class FactCardTests(KnowledgeCase):
    def test_sources_for_and_against_and_the_other_side(self):
        self.load()
        card = self.client.get(reverse("fact_card", args=["f1"]))
        self.assertContains(card, "Wood (1990). On Testus")
        self.assertEqual((len(card.context["sources"]), len(card.context["against"])), (2, 1))
        self.assertContains(card, "it is not a host")
        self.assertContains(card, "A computer read this")
        other = self.client.get(reverse("fact_card", args=["f7"]))
        self.assertEqual([f.pk for f in other.context["others"]], ["f8"])
        # a source on the same side is not "another source that says otherwise"
        KnowledgeConflict.objects.filter(pk="c1").update(facts_a=["f7", "f6"])
        other = self.client.get(reverse("fact_card", args=["f7"]))
        self.assertEqual([f.pk for f in other.context["others"]], ["f8"])

    def test_an_id_with_a_slash_opens_too(self):
        tables = small_release()
        tables["edges"][0]["object"] = "marker:mRNA/EST"
        self.load(tables)
        self.assertContains(self.client.get("/taxonomy/facts/dna%3Aspecies%3AT-1%3Amarker%3AmRNA%2FEST/"), "mRNA/EST")


class DownloadTests(KnowledgeCase):
    def rows(self, url):
        text = b"".join(self.client.get(url).streaming_content).decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text)))

    def test_a_species_with_its_sources(self):
        self.load()
        rows = self.rows(reverse("species_csv", args=["T-1"]))
        self.assertEqual(len(rows), 10)
        host = next(r for r in rows if r["fact_id"] == "f1")
        self.assertEqual((host["taxon"], host["section"], host["independent_works"], host["sources_disagree"], host["release"]),
                         ("Testus unus", "Host plants", "3", "yes", "v1"))
        self.assertIn("Schedl (1950). Beetles", host["sources"])
        self.assertNotIn("Blandford", host["sources"])   # it says otherwise

    def test_a_genus_comes_with_its_species(self):
        self.load()
        rows = self.rows(reverse("group_csv", args=["genus", "Testus"]))
        self.assertEqual({r["taxon_id"] for r in rows}, {"genus:Testus", "species:T-1", "species:T-2"})

    def test_a_whole_subfamily_is_too_large(self):
        self.load()
        self.assertEqual(self.client.get(reverse("group_csv", args=["subfamily", "Scolytinae"])).status_code, 404)


class TidyTests(KnowledgeCase):
    def test_names_are_split_from_their_authors(self):
        for label, name in (("Pinus radiata D.Don", "Pinus radiata"), ("Wolbachia Hertig, 1936", "Wolbachia"),
                            ("Tomicobia seitneri (Ruschka, 1924)", "Tomicobia seitneri"), ("Pinaceae", ""), ("blue-stain fungi", ""),
                            ("ItEPV", "")):
            with self.subTest(label=label):
                self.assertEqual(knowledge.split_name(label)[0], name)

    def test_a_year_in_place_of_a_page_is_dropped(self):
        self.assertEqual(knowledge_load.where({"locator": "p. 1982", "year": "1982.0"}), "")
        self.assertEqual(knowledge_load.where({"locator": "p. title+abstract", "year": "2001"}), "abstract")
        self.assertEqual(knowledge_load.where({"locator": "key couplet 1, lead 2 (group lead)", "year": ""}), "key couplet 1, lead 2")
