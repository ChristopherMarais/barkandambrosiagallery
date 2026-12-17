"""
Tests for expanded Taxonomy Browser full-text search (synonyms, authority, and all KG text tables)
and progressive low-res -> high-res loading of taxon images (subfamily cards, daughter-taxa cards,
and species thumbnail grids).

Uses tiny synthetic fixtures only (never real knowledge-graph data).
"""
from pathlib import Path

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import areas, knowledge
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeConflict,
    KnowledgeDescription,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeSource,
    Synonym,
    Taxon,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()
STATIC_JS = Path(__file__).resolve().parent.parent / "static" / "js"


class ExpandedTaxonomySearchTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        # Populate authority, subtribe, subspecies, and original genus on synthetic taxa
        Taxon.objects.filter(pk=self.one.pk).update(
            scientific_name_authority="(Eichhoff, 1868)",
            authority="Eichhoff",
            authority_year="1868",
            subtribe="Testina",
            original_genus="Prototestus",
        )
        Taxon.objects.filter(pk=self.two.pk).update(
            scientific_name_authority="Chapuis, 1869",
            authority="Chapuis",
            authority_year="1869",
            subspecies="minor",
        )
        # Synonyms with both described names AND synonym authority/year
        Synonym.objects.create(
            taxon=self.one,
            name_id="SYN-AUTH-1",
            described_scientific_name="Bostrichus vetustus",
            described_scientific_name_authority="Ratzeburg, 1837",
            genus="Bostrichus",
            species="vetustus",
            authority="Ratzeburg",
            year="1837",
        )
        Synonym.objects.create(
            taxon=self.two,
            name_id="SYN-AUTH-2",
            described_scientific_name="Tomicus obsoletus",
            authority="Schedl",
            year="1951",
        )
        # Additional KG text tables: keys, descriptions (with year), conflicts, publications + DOIs, sex/target facts
        KnowledgeDescription.objects.create(
            subject="species:T-2",
            citation="Wood, S. L. Monograph of Synthetic Bark Beetles",
            year=1982,
            original=True,
        )
        KnowledgeKey.objects.create(
            subject="species:T-1",
            title="Key to Synthetic Scolytinae of Central Uplands",
            citation="Bright, D. E. Taxonomic Keys",
            year=1993,
            complete=True,
        )
        KnowledgeConflict.objects.create(
            conflict_id="conf-synth-1",
            subject="species:T-2",
            kind="different character state",
            topic="elytral declivity armature",
            side_a="quadrispinose margin",
            side_b="unarmed smooth slope",
            facts_a=["f1"],
            facts_b=["f2"],
        )
        src = KnowledgeSource.objects.create(
            source_id="src-synth-doi",
            citation="Jordal, B. H. Phylogeny of Synthetic Ambrosia Beetles",
            year=2014,
            doi="10.1234/synth.beetle.2014",
            kind="paper",
        )
        fact_sex = KnowledgeFact.objects.create(
            fact_id="f-sex-target",
            subject="species:T-2",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="char:frons_setae",
            label="dense golden brush",
            group="head",
            region="head",
            aspect="frons vestiture",
            sex="female",
            statement="Testus duo female head frons vestiture dense golden brush",
            works=3,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=fact_sex, source=src, supports=True, year=2014)

    def _search(self, q):
        res = self.client.get(reverse("taxonomy_search_all"), {"q": q})
        self.assertEqual(res.status_code, 200)
        return res.json()["results"]

    def test_searches_taxon_authority_year_subtribe_subspecies_and_id(self):
        # Authority name and multi-token authority + year (with comma/parens)
        by_author = self._search("Eichhoff")
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Authority" for r in by_author))
        by_author_year = self._search("Eichhoff, 1868")
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Authority" for r in by_author_year))
        # Multi-token spanning species name + authority
        by_name_auth = self._search("Testus Chapuis")
        self.assertTrue(any(r["species_id"] == "T-2" and r["match_reason"] == "Authority" for r in by_name_auth))
        # Subtribe, original genus, subspecies, accepted ID
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Subtribe" for r in self._search("Testina")))
        self.assertTrue(
            any(r["species_id"] == "T-1" and r["match_reason"] == "Original genus" for r in self._search("Prototestus"))
        )
        self.assertTrue(any(r["species_id"] == "T-2" for r in self._search("minor")))
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Accepted ID" for r in self._search("T-1")))

    def test_searches_synonym_names_and_synonym_authorities(self):
        by_syn_name = self._search("vetustus")
        self.assertTrue(
            any(
                r["species_id"] == "T-1"
                and r["match_reason"] == "Synonym"
                and "Bostrichus vetustus" in r["snippet"]
                and "Ratzeburg, 1837" in r["snippet"]
                for r in by_syn_name
            )
        )
        by_syn_auth = self._search("Ratzeburg, 1837")
        self.assertTrue(
            any(
                r["species_id"] == "T-1"
                and r["match_reason"] == "Synonym authority"
                and "Bostrichus vetustus" in r["snippet"]
                for r in by_syn_auth
            )
        )
        # Synonym where authority & year live in separate columns
        by_schedl = self._search("Schedl 1951")
        self.assertTrue(
            any(
                r["species_id"] == "T-2"
                and r["match_reason"] == "Synonym authority"
                and "Tomicus obsoletus" in r["snippet"]
                for r in by_schedl
            )
        )

    def test_searches_all_kg_text_tables_and_multi_word_terms(self):
        # KnowledgeKey (title, citation, and citation + year)
        by_key_title = self._search("Central Uplands")
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Key" for r in by_key_title))
        by_key_author_year = self._search("Bright 1993")
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Key" for r in by_key_author_year))

        # KnowledgeDescription (multi-token author + year)
        by_desc_year = self._search("Wood 1982")
        self.assertTrue(any(r["species_id"] == "T-2" and r["match_reason"] == "Description" for r in by_desc_year))

        # KnowledgeConflict (topic, side_a, side_b)
        by_conflict_side = self._search("quadrispinose")
        self.assertTrue(
            any(r["species_id"] == "T-2" and r["match_reason"] == "Sources differ" for r in by_conflict_side)
        )
        by_conflict_topic = self._search("declivity armature")
        self.assertTrue(
            any(r["species_id"] == "T-2" and r["match_reason"] == "Sources differ" for r in by_conflict_topic)
        )

        # KnowledgeSource via KnowledgeEvidence (citation + year AND DOI)
        by_pub_cit = self._search("Jordal 2014")
        self.assertTrue(any(r["species_id"] == "T-2" and r["match_reason"] == "Publication" for r in by_pub_cit))
        by_pub_doi = self._search("10.1234/synth.beetle.2014")
        self.assertTrue(
            any(
                r["species_id"] == "T-2"
                and r["match_reason"] == "Publication"
                and "10.1234/synth.beetle.2014" in r["snippet"]
                for r in by_pub_doi
            )
        )

        # KnowledgeFact sex + body-part multi-token match
        by_sex_trait = self._search("female golden brush")
        self.assertTrue(any(r["species_id"] == "T-2" and r["match_reason"] == "Morphology" for r in by_sex_trait))

    def test_searches_live_accepted_editor_corrections_and_excludes_removed_facts(self):
        editor = User.objects.create_user("search_editor", password="pw")
        AreaGrant.objects.create(user=editor, area=areas.FACTS)
        fact = KnowledgeFact.objects.create(
            fact_id="f-edit-unique",
            subject="species:T-1",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            target="gbif:999",
            label="Abies uniquefir",
            group="Pinaceae",
            aspect="host",
            statement="Testus unus has the host plant Abies uniquefir",
            works=2,
            in_release=True,
        )
        # Accepted correction replaces label
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact=fact,
            subject=fact.subject,
            name="Testus unus",
            predicate=fact.predicate,
            before={"label": fact.label},
            after={"label": "Cedrus atlantica"},
            user=editor,
            decided_by=editor,
        )
        # New corrected text IS found; old superseded text is NOT returned
        corrected_res = self._search("Cedrus atlantica")
        self.assertTrue(
            any(r["species_id"] == "T-1" and "Cedrus atlantica" in r["snippet"] for r in corrected_res)
        )
        old_res = self._search("Abies uniquefir")
        self.assertFalse(any(r["species_id"] == "T-1" for r in old_res))

        # Accepted removal hides the fact from search
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact=fact,
            subject=fact.subject,
            name="Testus unus",
            predicate=fact.predicate,
            user=editor,
            decided_by=editor,
        )
        self.assertFalse(any(r["species_id"] == "T-1" for r in self._search("Cedrus atlantica")))

    def test_balanced_buckets_prevent_authority_from_starving_kg_hits_and_queries_stay_bounded(self):
        # Create 25 species sharing the same author PLUS 1 KG publication hit on T-2
        for i in range(25):
            make_taxon(
                f"AUTH-{i}",
                scientific_name=f"Authgenus sp{i}",
                subfamily="Scolytinae",
                tribe="Testini",
                genus="Authgenus",
                species=f"sp{i}",
                scientific_name_authority="SharedAuthor, 1900",
                authority="SharedAuthor",
                authority_year="1900",
            )
        src = KnowledgeSource.objects.create(
            source_id="src-shared-author",
            citation="SharedAuthor (1900). Monograph of Testus duo",
            year=1900,
            kind="paper",
        )
        KnowledgeEvidence.objects.create(fact=KnowledgeFact.objects.get(pk="f-sex-target"), source=src, supports=True)

        with CaptureQueriesContext(connection) as queries:
            results = knowledge.search_all("SharedAuthor", limit=12)
        self.assertLessEqual(len(queries), 16)
        reasons = {r["match_reason"] for r in results}
        self.assertIn("Authority", reasons)
        self.assertIn("Publication", reasons)

    def test_browser_payload_exposes_authority_subtribe_and_original_genus_and_unions_tree_results(self):
        res = self.client.get(reverse("taxonomy_browser"))
        self.assertEqual(res.status_code, 200)
        tree_res = self.client.get(reverse("taxonomy_tree_data"))
        self.assertEqual(tree_res.status_code, 200)
        sp_map = tree_res.json()["species_map"]
        self.assertEqual(sp_map["T-1"]["scientificNameAuthority"], "(Eichhoff, 1868)")
        self.assertEqual(sp_map["T-1"]["subtribe"], "Testina")
        self.assertEqual(sp_map["T-1"]["originalGenus"], "Prototestus")

        html = res.content.decode()
        self.assertIn("filterTreeMerged", html)
        self.assertIn("treeCoversResults", html)
        self.assertIn("ref.scientificNameAuthority", html)
        self.assertIn("ref.originalGenus", html)


class ProgressiveTaxonImagesTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.sp = make_taxon(
            "IMG-1",
            scientific_name="Sharpus clarus",
            genus="Sharpus",
            tribe="Sharpini",
            subfamily="Sharpinae",
            species="clarus",
        )
        self.asset = make_image(
            thumb_small="thumbnails/ab/cd/sharp_96.webp",
            image_file="originals/ab/cd/sharp.jpg",
            image_sha256="a" * 64,
        )
        make_beetle(self.asset, self.sp, bbox="validated", aspect="dorsal")

    def test_subfamily_cards_and_daughter_cards_render_progressive_full_src(self):
        browser_html = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertNotIn("/media/originals/", browser_html)
        self.assertIn('setAttribute("data-full-src"', browser_html)
        self.assertIn("window.progressiveImages(detailPlaceholder)", browser_html)
        self.assertIn("window.progressiveImages(container)", browser_html)
        self.assertIn("window.progressiveImages(section)", browser_html)

        overview = self.client.get(reverse("taxonomy_overview")).json()["subfamilies"]
        sharp = next(sf for sf in overview if sf["name"] == "Sharpinae")
        self.assertEqual(sharp["thumb"], "/media/thumbnails/ab/cd/sharp_96.webp")
        self.assertEqual(sharp["full"], self.asset.card_preview_url)
        self.assertNotIn("/media/originals/", sharp["full"])

        for rank, name in (("subfamily", "Sharpinae"), ("tribe", "Sharpini"), ("genus", "Sharpus")):
            panel = self.client.get(reverse("group_page", args=[rank, name]), {"panel": "1"}).content.decode()
            self.assertIn('src="/media/thumbnails/ab/cd/sharp_96.webp"', panel)
            self.assertIn(f'data-full-src="{self.asset.card_preview_url}"', panel)
            self.assertNotIn("/media/originals/", panel)

    def test_species_images_endpoint_returns_both_thumb_url_and_full_url(self):
        # Second image with only image_file (no thumb_small) should still return full_url (card preview)
        full_only = make_image(
            thumb_small="",
            image_file="originals/ef/01/fullonly.jpg",
            image_sha256="b" * 64,
        )
        make_beetle(full_only, self.sp, bbox="validated", aspect="lateral")

        res = self.client.get(reverse("species_images"), {"species_id": "IMG-1"})
        self.assertEqual(res.status_code, 200)
        imgs = res.json()["images"]
        self.assertEqual(len(imgs), 2)
        self.assertEqual(imgs[0]["thumb_url"], "/media/thumbnails/ab/cd/sharp_96.webp")
        self.assertEqual(imgs[0]["full_url"], self.asset.card_preview_url)
        self.assertIsNone(imgs[1]["thumb_url"])
        self.assertEqual(imgs[1]["full_url"], full_only.card_preview_url)

    def test_progressive_image_script_is_viewport_aware_and_concurrency_capped(self):
        script = (STATIC_JS / "progressive_image.js").read_text(encoding="utf-8")
        self.assertIn("IntersectionObserver", script)
        self.assertIn("MAX_CONCURRENT = 4", script)
        self.assertIn('closest("[hidden]")', script)
        self.assertIn("img.isConnected", script)
        self.assertIn('full.decoding = "async"', script)

