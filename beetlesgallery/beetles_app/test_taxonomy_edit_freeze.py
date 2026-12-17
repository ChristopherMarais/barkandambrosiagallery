"""Regression tests for the Taxonomy Edit (/taxonomy/edit/) browser-freeze hotfix and caching."""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import areas, taxonomy_cache
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeEdit,
    KnowledgeFact,
    KnowledgeRelease,
    KnowledgeVote,
    Synonym,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

User = get_user_model()

STATIC_JS_DIR = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js"
TEMPLATES_DIR = Path(settings.BASE_DIR) / "beetlesgallery" / "templates"


def _extract_js_function(src: str, fn_name: str) -> str:
    """Extract a top-level function body from JS source by brace matching."""
    match = re.search(rf"function\s+{re.escape(fn_name)}\s*\([^)]*\)\s*\{{", src)
    if not match:
        raise AssertionError(f"Function {fn_name} not found in JS source")
    start = match.start()
    depth = 0
    for idx in range(match.end() - 1, len(src)):
        ch = src[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start : idx + 1]
    raise AssertionError(f"Unbalanced braces while parsing {fn_name}")


class TaxonomyEditFreezeStaticTests(SimpleTestCase):
    def test_species_draft_pauses_drains_and_coalesces_panel_observer(self):
        src = (STATIC_JS_DIR / "species_draft.js").read_text(encoding="utf-8")

        pause_fn = _extract_js_function(src, "withPanelObserverPaused")
        self.assertIn("obs.disconnect()", pause_fn)
        self.assertIn("obs.takeRecords()", pause_fn)
        self.assertIn("finally", pause_fn)
        self.assertIn("observePanel()", pause_fn)

        decorate_fn = _extract_js_function(src, "decorateDetailPanel")
        self.assertIn("withPanelObserverPaused", decorate_fn)
        self.assertIn("cancelScheduledDecorate()", decorate_fn)

        start_obs_fn = _extract_js_function(src, "startPanelObserver")
        self.assertIn("scheduleDecorateDetailPanel()", start_obs_fn)
        self.assertNotIn("decorateDetailPanel()", start_obs_fn)

        sched_fn = _extract_js_function(src, "scheduleDecorateDetailPanel")
        self.assertIn("requestAnimationFrame", sched_fn)
        self.assertIn("state.decoratePending", sched_fn)

        stop_obs_fn = _extract_js_function(src, "stopPanelObserver")
        self.assertIn("cancelScheduledDecorate()", stop_obs_fn)
        self.assertIn("disconnect()", stop_obs_fn)
        self.assertIn("takeRecords()", stop_obs_fn)

    def test_species_draft_decorators_are_idempotent_with_render_keys(self):
        src = (STATIC_JS_DIR / "species_draft.js").read_text(encoding="utf-8")

        tax_fn = _extract_js_function(src, "decorateTaxonomyDetails")
        self.assertIn("data-sd-render-key", tax_fn)
        self.assertIn('getAttribute("data-sd-render-key") === renderKey', tax_fn)

        syn_fn = _extract_js_function(src, "decorateSynonymsSection")
        self.assertIn("data-sd-render-key", syn_fn)
        self.assertIn('getAttribute("data-sd-render-key") === loadingKey', syn_fn)
        self.assertIn('getAttribute("data-sd-render-key") === renderKey', syn_fn)

    def test_species_draft_activate_guards_reentry_and_has_no_em_or_en_dashes(self):
        src = (STATIC_JS_DIR / "species_draft.js").read_text(encoding="utf-8")

        activate_fn = _extract_js_function(src, "activate")
        self.assertIn("state.active", activate_fn)

        self.assertNotIn("\u2014", src, "species_draft.js must not contain em-dashes")
        self.assertNotIn("\u2013", src, "species_draft.js must not contain en-dashes")

    def test_no_other_script_uses_unsafe_mutation_observer(self):
        """Ensure MutationObserver only appears in the guarded species_draft.js module."""
        matches = []
        for root in (STATIC_JS_DIR, TEMPLATES_DIR):
            for path in root.rglob("*"):
                if not path.is_file() or path.name.endswith(".min.js"):
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                if "MutationObserver" in text:
                    matches.append(path.name)
        self.assertEqual(matches, ["species_draft.js"])

    def test_taxon_facts_lead_morph_pins_cleans_up_detached_global_listeners(self):
        src = (STATIC_JS_DIR / "taxon_facts.js").read_text(encoding="utf-8")
        pins_fn = _extract_js_function(src, "initLeadMorphPins")
        self.assertIn("wrap.isConnected", pins_fn)
        self.assertIn("removeEventListener", pins_fn)


class TaxonomyEditEndpointsAndCacheTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.t1 = make_taxon(
            "SYN-1",
            scientific_name="Testus alpha",
            subfamily="Testinae",
            tribe="Testini",
            genus="Testus",
            species="alpha",
        )
        cls.t2 = make_taxon(
            "SYN-2",
            scientific_name="Testus beta",
            subfamily="Testinae",
            tribe="Testini",
            genus="Testus",
            species="beta",
        )
        Synonym.objects.create(
            taxon=cls.t1,
            name_id="SYN-OLD-1",
            described_scientific_name="Oldus alpha",
            genus="Oldus",
            species="alpha",
            year="1901",
        )
        cls.facts_editor = User.objects.create_user("tax-freeze-facts-ed", password="pw")
        AreaGrant.objects.create(user=cls.facts_editor, area=areas.FACTS)
        cls.species_editor = User.objects.create_user("tax-freeze-sp-ed", password="pw")
        AreaGrant.objects.create(user=cls.species_editor, area=areas.SPECIES)

    def setUp(self):
        super().setUp()
        cache.clear()
        taxonomy_cache.clear_local_cache()

    def test_taxonomy_edit_shell_and_draft_status_endpoints_load_cleanly(self):
        for account, expect_can_edit_species in (
            (self.superuser, True),
            (self.species_editor, True),
            (self.facts_editor, False),
        ):
            self.client.force_login(account)

            page = self.client.get(reverse("taxonomy_edit"))
            self.assertEqual(page.status_code, 200)
            html = page.content.decode("utf-8")
            self.assertIn("data-kg-edit", html)
            self.assertIn("js/species_draft.js", html)

            status_res = self.client.get(reverse("species_draft_status"))
            self.assertEqual(status_res.status_code, 200)
            data = status_res.json()
            self.assertEqual(data["can_edit_species"], expect_can_edit_species)

        # When no active draft exists, status endpoint queries species_draft_session once (no redundant review_draft query)
        self.client.force_login(self.superuser)
        with CaptureQueriesContext(connection) as queries:
            sp_status = self.client.get(reverse("species_draft_status"), {"species_id": "SYN-1"})
        self.assertEqual(sp_status.status_code, 200)
        payload = sp_status.json()
        self.assertTrue(payload["can_edit_species"])
        self.assertEqual(payload["species"]["valid_species_id"], "SYN-1")
        self.assertEqual(len(payload["synonyms"]), 1)
        draft_session_queries = [q["sql"] for q in queries if "species_draft_session" in q["sql"].lower()]
        self.assertEqual(len(draft_session_queries), 1)

    def test_overview_and_tree_data_share_versioned_flagged_subjects_cache(self):
        KnowledgeRelease.objects.create(version="v-syn-freeze", facts=2, sources=1)
        KnowledgeFact.objects.create(
            fact_id="syn-f1",
            subject="species:SYN-1",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            label="Hostus one",
            statement="Host: Hostus one",
        )
        KnowledgeFact.objects.create(
            fact_id="syn-f2",
            subject="species:SYN-2",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            label="Hostus two",
            statement="Host: Hostus two",
        )
        KnowledgeVote.objects.create(fact_id="syn-f1", user=self.user, agrees=False, reason="doubtful")

        self.client.force_login(self.superuser)

        # Prime overview + tree payloads first
        ov1 = self.client.get(reverse("taxonomy_overview"), {"edit": "1"})
        self.assertEqual(ov1.status_code, 200)
        self.assertEqual(ov1.json()["flagged_count"], 1)

        # tree-data?edit=1 reuses cached flagged_subjects without re-querying knowledge_vote
        with CaptureQueriesContext(connection) as queries:
            td1 = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"})
        self.assertEqual(td1.status_code, 200)
        self.assertEqual(td1.json()["flagged_subjects"], ["species:SYN-1"])
        vote_queries = [q["sql"] for q in queries if "knowledge_vote" in q["sql"].lower()]
        self.assertEqual(len(vote_queries), 0, f"Expected cached flagged_subjects, got queries: {vote_queries}")

        # Adding a new flag immediately invalidates facts_ver and updates both endpoints
        KnowledgeVote.objects.create(fact_id="syn-f2", user=self.user, agrees=False, reason="needs_detail")
        ov2 = self.client.get(reverse("taxonomy_overview"), {"edit": "1"})
        td2 = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"})
        self.assertEqual(ov2.json()["flagged_count"], 2)
        self.assertEqual(td2.json()["flagged_subjects"], ["species:SYN-1", "species:SYN-2"])

        # Accepting a removal edit immediately invalidates facts_ver as well
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
            fact_id="syn-f2",
            subject="species:SYN-2",
            name="Testus beta",
            predicate="has_host",
            user=self.superuser,
            decided_by=self.superuser,
        )
        self.assertEqual(self.client.get(reverse("taxonomy_overview"), {"edit": "1"}).json()["flagged_count"], 1)
        self.assertEqual(
            self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"}).json()["flagged_subjects"],
            ["species:SYN-1"],
        )
