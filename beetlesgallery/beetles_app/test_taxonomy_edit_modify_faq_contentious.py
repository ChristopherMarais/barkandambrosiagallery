"""
Comprehensive tests for:
  1. Taxonomy Edit fact modal "Modify" / "Modification" wording & wrong-section tip
  2. Collapsible "How to use Taxonomy Edit" FAQ inside the /taxonomy/edit/ info dialog
  3. "Contentious (sources differ)" filter across Taxonomy Edit UI, versioned cache,
     filtered tree-data endpoint, detail panels, and unified search (alone and combined with flagged=1).

Uses strictly synthetic fictional taxa and facts (never real knowledge-graph data).
"""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import areas, knowledge, taxonomy_cache
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeConflict,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeRelease,
    KnowledgeSource,
    KnowledgeVote,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

User = get_user_model()
ROOT = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = ROOT / "templates"


class _FaqAndScriptParser(HTMLParser):
    """HTMLParser collecting FAQ <details> elements and inline <script> text without regexes."""

    def __init__(self):
        super().__init__()
        self.faq_items = []
        self.scripts = []
        self._in_script = False
        self._script_buf = []
        self._in_faq_details = None
        self._faq_depth = 0
        self._faq_text = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == "script" and not attr_map.get("src"):
            self._in_script = True
            self._script_buf = []
        if tag == "details" and "kg-faq-item" in (attr_map.get("class") or "").split():
            self._in_faq_details = {
                "testid": attr_map.get("data-testid", ""),
                "is_open": "open" in attr_map,
                "text": "",
            }
            self._faq_depth = 1
            self._faq_text = []
        elif self._in_faq_details is not None:
            self._faq_depth += 1

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._script_buf))
            self._in_script = False
            self._script_buf = []
        if self._in_faq_details is not None:
            self._faq_depth -= 1
            if self._faq_depth == 0:
                self._in_faq_details["text"] = " ".join("".join(self._faq_text).split())
                self.faq_items.append(self._in_faq_details)
                self._in_faq_details = None
                self._faq_text = []

    def handle_data(self, data):
        if self._in_script:
            self._script_buf.append(data)
        if self._in_faq_details is not None:
            self._faq_text.append(data)


def _collect_species_ids(tree_nodes):
    ids = []
    for node in tree_nodes:
        if node.get("level") == "species":
            ids.append(node.get("species_id"))
        else:
            ids.extend(_collect_species_ids(node.get("children") or ()))
    return ids


@override_settings(FACTS_IN_BACKGROUND=False)
class ModifyWordingAndEditFaqTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        taxonomy_cache.clear_local_cache()
        self.load(small_release())
        self.editor = User.objects.create_user("modify_faq_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)
        self.client.force_login(self.editor)

    def test_edit_fact_modal_uses_modify_wording_wrong_section_tip_and_submits_value_correct(self):
        resp = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        # Visible labels updated to Modify / Modification while preserving value="correct"
        self.assertIn('value="correct"', html)
        self.assertIn("<span>Modify</span>", html)
        self.assertIn("Reason for modification", html)
        self.assertIn("Save modification", html)
        self.assertNotIn("<span>Correct</span>", html)
        self.assertNotIn("Reason for correction", html)
        self.assertNotIn("Save correction", html)

        # Help line and concise wrong-section guidance tip
        self.assertIn("Edit the fields below. Only add a source if a new publication supports this change.", html)
        self.assertIn('data-testid="wrong-section-tip"', html)
        self.assertIn(
            "Wrong section (for example, a pathogen listed under Host plants)? "
            "Switch to Delete, then use Add fact in the right section.",
            html,
        )

        # Submitting kind="correct" saves a live modification cleanly
        save_res = self.client.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {
                "kind": "correct",
                "label": "Picea abies",
                "aspect": "breeding host",
                "note": "Updated host species from source table",
            },
        )
        self.assertEqual(save_res.status_code, 200)
        self.assertContains(save_res, "Saved.")
        self.assertTrue(
            KnowledgeEdit.objects.filter(
                fact_id="f1",
                kind=KnowledgeEdit.Kind.CORRECT,
                status=KnowledgeEdit.Status.ACCEPTED,
            ).exists()
        )

    def test_add_source_page_field_is_labeled_optional_and_saves_when_blank(self):
        resp = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Page (optional)", html)

        add_form = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "predicate": "has_host"})
        self.assertEqual(add_form.status_code, 200)
        self.assertContains(add_form, "Page (optional)")

        # Adding a source with blank page ("where") succeeds cleanly
        save_res = self.client.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {
                "kind": "source",
                "source": "https://example.org/new-beetle-study",
                "citation": "Smith, A. 2024. Host records of bark beetles. Journal of Entomology 12: 1-20.",
                "where": "",
                "note": "",
            },
        )
        self.assertEqual(save_res.status_code, 200)
        self.assertContains(save_res, "Saved.")
        self.assertTrue(
            KnowledgeEdit.objects.filter(
                fact_id="f1",
                kind=KnowledgeEdit.Kind.SOURCE,
                status=KnowledgeEdit.Status.ACCEPTED,
                where="",
            ).exists()
        )

    def test_taxonomy_edit_info_modal_renders_collapsible_how_to_edit_faq(self):
        edit_res = self.client.get(reverse("taxonomy_edit"))
        self.assertEqual(edit_res.status_code, 200)
        edit_html = edit_res.content.decode("utf-8")

        self.assertIn("How to use Taxonomy Edit", edit_html)
        self.assertIn('data-testid="taxonomy-edit-faq"', edit_html)
        self.assertIn("modify it, add a source, or delete it.", edit_html)

        parser = _FaqAndScriptParser()
        parser.feed(edit_html)

        self.assertEqual(len(parser.faq_items), 6)
        by_testid = {item["testid"]: item for item in parser.faq_items}
        expected_ids = {
            "faq-wrong-section",
            "faq-actions",
            "faq-contentious",
            "faq-flagged",
            "faq-taxonomy-drafts",
            "faq-locks",
        }
        self.assertEqual(set(by_testid), expected_ids)

        # Every FAQ item starts collapsed by default for clean minimalist scannability
        for testid, item in by_testid.items():
            self.assertFalse(item["is_open"], f"FAQ {testid} should start collapsed")

        # Key domain coverage across all 6 Q&As
        self.assertIn("Host plants", by_testid["faq-wrong-section"]["text"])
        self.assertIn("pathogen", by_testid["faq-wrong-section"]["text"])
        self.assertIn("Delete", by_testid["faq-wrong-section"]["text"])
        self.assertIn("Edit history", by_testid["faq-wrong-section"]["text"])

        for action_word in ("Validate", "Modify", "Add source", "Delete"):
            self.assertIn(action_word, by_testid["faq-actions"]["text"])

        self.assertIn("Contentious (sources differ)", by_testid["faq-contentious"]["text"])
        self.assertIn("Flagged for review", by_testid["faq-flagged"]["text"])
        self.assertIn("Species taxonomy", by_testid["faq-taxonomy-drafts"]["text"])
        self.assertIn("locked", by_testid["faq-locks"]["text"])

        # Zero prose em-dashes, en-dashes, or spaced hyphens in FAQ and edit form templates
        for item in parser.faq_items:
            self.assertNotIn("\u2014", item["text"])
            self.assertNotIn("\u2013", item["text"])
            self.assertNotIn(" - ", item["text"])

        form_src = (TEMPLATES / "beetles" / "includes" / "fact_change_form.html").read_text(encoding="utf-8")
        boxes_src = (TEMPLATES / "beetles" / "includes" / "fact_boxes.html").read_text(encoding="utf-8")
        for src in (form_src, boxes_src):
            self.assertNotIn("\u2014", src)
            self.assertNotIn("\u2013", src)
            self.assertNotIn("&mdash;", src)
            self.assertNotIn("&ndash;", src)
            self.assertNotIn(" - ", src)

        # Read-only browser keeps its read-only modal and omits the editor FAQ and Filters drawer
        self.client.force_login(self.user)
        ro_html = self.client.get(reverse("taxonomy_browser")).content.decode("utf-8")
        self.assertIn("How the taxonomy browser works", ro_html)
        self.assertNotIn('data-testid="taxonomy-edit-faq"', ro_html)
        self.assertNotIn('data-testid="taxonomy-contentious-filter"', ro_html)
        self.assertNotIn('data-testid="taxonomy-contentious-pill"', ro_html)

    def test_taxonomy_edit_filters_ui_wires_contentious_checkbox_pill_and_scripts(self):
        edit_html = self.client.get(reverse("taxonomy_edit")).content.decode("utf-8")
        plain = " ".join(strip_tags(edit_html).split())

        self.assertIn('data-testid="taxonomy-contentious-filter"', edit_html)
        self.assertIn('id="taxonomy-contentious-filter"', edit_html)
        self.assertIn('id="taxonomy-contentious-count"', edit_html)
        self.assertIn('data-testid="taxonomy-contentious-pill"', edit_html)
        self.assertIn('id="taxonomy-contentious-pill"', edit_html)
        self.assertIn('data-testid="taxonomy-flagged-pill"', edit_html)
        self.assertIn("Contentious (sources differ)", plain)

        parser = _FaqAndScriptParser()
        parser.feed(edit_html)
        joined_js = "\n".join(parser.scripts)
        for symbol in (
            "CONTENTIOUS_SUBJECTS",
            "contentiousOnly",
            "data-kg-contentious-filter",
            "contentious_subjects",
            "contentious_count",
            "highlightContentiousSections",
            "setTaxonomyFilters",
            '&contentious=1',
        ):
            self.assertIn(symbol, joined_js)


@override_settings(FACTS_IN_BACKGROUND=False)
class ContentiousFilterBackendAndCacheTests(PageBehaviourCase):
    """Verify contentious_facts_and_subjects(), caching, tree filtering, detail panel, and combined filters."""

    def setUp(self):
        super().setUp()
        cache.clear()
        taxonomy_cache.clear_local_cache()

        self.editor = User.objects.create_user("contentious_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)
        self.flagger = User.objects.create_user("contentious_flagger", password="pw")

        # Four synthetic species across three distinct subfamilies
        self.sp_conflict = make_taxon(
            "CON-1",
            scientific_name="Synthus conflictus",
            subfamily="Alphinae",
            tribe="Alphini",
            genus="Synthus",
            species="conflictus",
        )
        self.sp_both_ev = make_taxon(
            "CON-2",
            scientific_name="Synthus disputatus",
            subfamily="Betinae",
            tribe="Betini",
            genus="SynthusB",
            species="disputatus",
        )
        self.sp_flagged_clean = make_taxon(
            "CLN-1",
            scientific_name="Synthus purus",
            subfamily="Gamminae",
            tribe="Gammini",
            genus="SynthusC",
            species="purus",
        )
        self.sp_clean_only = make_taxon(
            "CLN-2",
            scientific_name="Synthus quietus",
            subfamily="Gamminae",
            tribe="Gammini",
            genus="SynthusC",
            species="quietus",
        )

        KnowledgeRelease.objects.create(version="v-synth-con", facts=5, sources=2)
        self.src_a = KnowledgeSource.objects.create(
            source_id="src:con-a",
            citation="Author A (2020). Synthetic study.",
            url="https://example.org/con-a",
            kind="paper",
        )
        self.src_b = KnowledgeSource.objects.create(
            source_id="src:con-b",
            citation="Author B (2021). Counter study.",
            url="https://example.org/con-b",
            kind="paper",
        )

        # CON-1: explicit KnowledgeConflict linking cf1 & cf2
        self.cf1 = KnowledgeFact.objects.create(
            fact_id="cf1",
            subject="species:CON-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="frons.surface",
            label="smooth",
            group="frons",
            region="head",
            aspect="surface",
            works=1,
            in_release=True,
        )
        self.cf2 = KnowledgeFact.objects.create(
            fact_id="cf2",
            subject="species:CON-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="frons.surface",
            label="granulate",
            group="frons",
            region="head",
            aspect="surface",
            works=1,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=self.cf1, source=self.src_a, supports=True)
        KnowledgeEvidence.objects.create(fact=self.cf2, source=self.src_b, supports=True)
        KnowledgeConflict.objects.create(
            conflict_id="conf-synth-1",
            subject="species:CON-1",
            kind="different character state",
            topic="frons surface",
            side_a="smooth",
            side_b="granulate",
            facts_a=["cf1"],
            facts_b=["cf2"],
        )

        # CON-2: NO KnowledgeConflict, disputed=False, against=0, ONLY supporting + contradicting KnowledgeEvidence
        self.ev_both_fact = KnowledgeFact.objects.create(
            fact_id="ev-both-1",
            subject="species:CON-2",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            target="plant:synth-1",
            label="Ficus synthetica",
            group="Moraceae",
            statement="Synthus disputatus has host plant Ficus synthetica",
            works=1,
            against=0,
            disputed=False,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=self.ev_both_fact, source=self.src_a, supports=True)
        KnowledgeEvidence.objects.create(fact=self.ev_both_fact, source=self.src_b, supports=False)

        # CLN-1 & CLN-2: purely clean non-conflicting facts
        self.clean_fact_1 = KnowledgeFact.objects.create(
            fact_id="clean-f1",
            subject="species:CLN-1",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            target="plant:synth-2",
            label="Quercus synthetica",
            group="Fagaceae",
            statement="Synthus purus has host plant Quercus synthetica",
            works=1,
            against=0,
            disputed=False,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=self.clean_fact_1, source=self.src_a, supports=True)

        self.clean_fact_2 = KnowledgeFact.objects.create(
            fact_id="clean-f2",
            subject="species:CLN-2",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            target="plant:synth-3",
            label="Betula synthetica",
            group="Betulaceae",
            statement="Synthus quietus has host plant Betula synthetica",
            works=1,
            against=0,
            disputed=False,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(fact=self.clean_fact_2, source=self.src_a, supports=True)

        # Flag BOTH CON-1 (contentious + flagged) and CLN-1 (flagged only, NOT contentious)
        KnowledgeVote.objects.create(fact=self.cf1, user=self.flagger, agrees=False, reason="doubtful")
        KnowledgeVote.objects.create(fact=self.clean_fact_1, user=self.flagger, agrees=False, reason="doubtful")

    def test_contentious_helper_caching_and_tree_detail_filtering(self):
        fact_ids, subjects = knowledge.contentious_facts_and_subjects()
        self.assertEqual(subjects, {"species:CON-1", "species:CON-2"})
        self.assertEqual(fact_ids, {"cf1", "cf2", "ev-both-1"})
        self.assertNotIn("species:CLN-1", subjects)
        self.assertNotIn("species:CLN-2", subjects)
        self.assertNotIn("clean-f1", fact_ids)
        self.assertNotIn("clean-f2", fact_ids)

        # Non-editor receives 0 contentious_count and empty contentious_subjects
        self.client.force_login(self.user)
        ov_user = self.client.get(reverse("taxonomy_overview"), {"edit": "1"}).json()
        self.assertEqual(ov_user["contentious_count"], 0)
        td_user = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"}).json()
        self.assertEqual(td_user["contentious_subjects"], [])

        # Editor receives cached contentious_count & contentious_subjects
        self.client.force_login(self.editor)
        ov_ed = self.client.get(reverse("taxonomy_overview"), {"edit": "1"}).json()
        self.assertEqual(ov_ed["contentious_count"], 2)
        self.assertEqual(ov_ed["flagged_count"], 2)

        # tree-data?edit=1 reuses the cached contentious_data without re-querying knowledge_conflict
        with CaptureQueriesContext(connection) as queries:
            td_all = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"}).json()
        self.assertEqual(td_all["contentious_subjects"], ["species:CON-1", "species:CON-2"])
        self.assertEqual(td_all["flagged_subjects"], ["species:CLN-1", "species:CON-1"])
        conflict_queries = [q["sql"] for q in queries if "knowledge_conflict" in q["sql"].lower()]
        self.assertEqual(conflict_queries, [])

        # Filtered tree with contentious=1 includes CON-1 (KnowledgeConflict) and CON-2 (supporting+contradicting evidence)
        # and EXCLUDES CLN-1 and CLN-2 (clean non-conflicting taxa)
        td_con = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1", "contentious": "1"}).json()
        self.assertEqual(sorted(_collect_species_ids(td_con["tree"])), ["CON-1", "CON-2"])
        self.assertEqual([sf["name"] for sf in td_con["tree"]], ["Alphinae", "Betinae"])
        self.assertEqual([sf["speciesCount"] for sf in td_con["tree"]], [1, 1])

        # Combined flagged=1 & contentious=1 returns ONLY CON-1 (matches BOTH)
        td_both = self.client.get(
            reverse("taxonomy_tree_data"), {"edit": "1", "flagged": "1", "contentious": "1"}
        ).json()
        self.assertEqual(_collect_species_ids(td_both["tree"]), ["CON-1"])
        self.assertEqual([sf["name"] for sf in td_both["tree"]], ["Alphinae"])
        self.assertEqual(td_both["tree"][0]["speciesCount"], 1)

        # Species detail panels mark contentious facts & expand "Where sources differ" when contentious=1
        panel_con1 = self.client.get(
            reverse("species_page", args=["CON-1"]), {"panel": "1", "edit": "1", "contentious": "1"}
        ).content.decode("utf-8")
        self.assertIn('id="kg-differ" data-testid="kg-section-differ" open', panel_con1)
        self.assertIn('data-fact="cf1" data-contentious="1"', panel_con1)
        self.assertIn('data-fact="cf2" data-contentious="1"', panel_con1)

        panel_con2 = self.client.get(
            reverse("species_page", args=["CON-2"]), {"panel": "1", "edit": "1", "contentious": "1"}
        ).content.decode("utf-8")
        self.assertIn('id="kg-differ" data-testid="kg-section-differ" open', panel_con2)
        self.assertIn('data-fact="ev-both-1" data-contentious="1"', panel_con2)
        self.assertIn("<em>sources differ</em>", panel_con2)

        panel_clean = self.client.get(
            reverse("species_page", args=["CLN-1"]), {"panel": "1", "edit": "1", "contentious": "1"}
        ).content.decode("utf-8")
        self.assertNotIn('data-contentious="1"', panel_clean)
        self.assertNotIn('id="kg-differ"', panel_clean)

    def test_search_all_supports_contentious_and_combined_flagged_filters(self):
        self.client.force_login(self.editor)

        # Query "Synthus" with contentious=1 returns only CON-1 and CON-2
        con_search = self.client.get(
            reverse("taxonomy_search_all"), {"q": "Synthus", "contentious": "1"}
        ).json()["results"]
        self.assertEqual({r["species_id"] for r in con_search if r["rank"] == "species"}, {"CON-1", "CON-2"})

        # Query "Synthus" with flagged=1 & contentious=1 returns ONLY CON-1
        both_search = self.client.get(
            reverse("taxonomy_search_all"), {"q": "Synthus", "flagged": "1", "contentious": "1"}
        ).json()["results"]
        self.assertEqual([r["species_id"] for r in both_search], ["CON-1"])

        # Empty query with contentious=1 / flagged=1&contentious=1 lists matching taxa cleanly
        empty_con = self.client.get(reverse("taxonomy_search_all"), {"contentious": "1"}).json()["results"]
        self.assertEqual({r["species_id"] for r in empty_con}, {"CON-1", "CON-2"})

        empty_both = self.client.get(
            reverse("taxonomy_search_all"), {"flagged": "1", "contentious": "1"}
        ).json()["results"]
        self.assertEqual([r["species_id"] for r in empty_both], ["CON-1"])

    def test_removing_contentious_fact_invalidates_cache_and_excludes_taxon(self):
        self.client.force_login(self.editor)
        self.assertEqual(taxonomy_cache.get_contentious_subjects(), ["species:CON-1", "species:CON-2"])

        # Deleting ev-both-1 via accepted REMOVE edit immediately drops CON-2 from contentious_subjects
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact=self.ev_both_fact,
            subject="species:CON-2",
            name="Synthus disputatus",
            predicate="has_host",
            user=self.editor,
            decided_by=self.editor,
        )
        self.assertEqual(taxonomy_cache.get_contentious_subjects(), ["species:CON-1"])
        td_con = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1", "contentious": "1"}).json()
        self.assertEqual(_collect_species_ids(td_con["tree"]), ["CON-1"])

        # Deleting one side of CON-1's conflict settles it too
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact=self.cf2,
            subject="species:CON-1",
            name="Synthus conflictus",
            predicate="has_character_state",
            user=self.editor,
            decided_by=self.editor,
        )
        self.assertEqual(taxonomy_cache.get_contentious_subjects(), [])
        ov_after = self.client.get(reverse("taxonomy_overview"), {"edit": "1"}).json()
        self.assertEqual(ov_after["contentious_count"], 0)
