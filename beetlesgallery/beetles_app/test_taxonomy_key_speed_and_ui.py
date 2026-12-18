"""
Tests for Identification Key UI fixes, selective key-only cache invalidation,
0-query caching, embedded warm first paint, and background/CLI precomputation.

Uses strictly synthetic fictional taxa and facts (never real KG data or counts).
"""
import ast
from html.parser import HTMLParser
from io import StringIO
import json
from pathlib import Path
import re
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import (
    knowledge_edits,
    knowledge_key_builder as builder,
)
from beetlesgallery.beetles_app.models import (
    KnowledgeComment,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeRelease,
    KnowledgeSource,
    KnowledgeVote,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

ROOT = Path(settings.BASE_DIR) / "beetlesgallery"


def _make_source(
    source_id="src:key-speed-1",
    citation="Synth Author (2025). Synthetic beetle study.",
    url="https://example.org/synth-study",
):
    obj, _ = KnowledgeSource.objects.get_or_create(
        source_id=source_id,
        defaults={"citation": citation, "year": 2025, "url": url, "kind": "paper"},
    )
    return obj


def _make_fact(
    fact_id,
    subject,
    *,
    section="traits",
    predicate="has_character_state",
    target="",
    label="",
    group="frons",
    region="head",
    aspect="curvature",
    sex="",
    level="high",
    works=2,
    couplet_where="",
    source=None,
):
    fact = KnowledgeFact.objects.create(
        fact_id=fact_id,
        subject=subject,
        section=section,
        predicate=predicate,
        target=target or f"{group}.{aspect}".replace(" ", "_"),
        label=label,
        group=group,
        region=region,
        aspect=aspect,
        sex=sex,
        statement=f"{subject} {group} {aspect}: {label}",
        level=level,
        works=works,
        in_release=True,
    )
    if source is not None or couplet_where:
        src = source or _make_source()
        KnowledgeEvidence.objects.create(
            fact=fact,
            source=src,
            supports=True,
            url=src.url,
            year=src.year,
            where=couplet_where,
        )
    return fact


class _JsonScriptExtractor(HTMLParser):
    """Extract JSON payload text from a specific script id without script regexes."""

    def __init__(self, target_id):
        super().__init__()
        self.target_id = target_id
        self._capture = False
        self._chunks = []
        self.found = False

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == self.target_id:
            self._capture = True
            self.found = True

    def handle_data(self, data):
        if self._capture:
            self._chunks.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._capture:
            self._capture = False

    @property
    def text(self):
        return "".join(self._chunks)


class KeyUiAndStaticGuardTests(SimpleTestCase):
    """Static checks for badge copy, .hidden cascade fix, loading spinner, copy clarity, and deploy warming."""

    def test_template_has_in_development_badge_copy_clarity_and_loading_spinner(self):
        tpl = (ROOT / "templates" / "beetles" / "taxonomy_key.html").read_text(encoding="utf-8")
        match = re.search(
            r'<span[^>]*data-testid="tk-preview-badge"[^>]*>(.*?)</span>',
            tpl,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(match, "Expected tk-preview-badge span in taxonomy_key.html")
        badge_text = match.group(1).strip()
        self.assertEqual(badge_text, "In development")
        self.assertNotIn("Superuser preview", tpl)
        self.assertIn('json_script:"tk-initial-step"', tpl)

        # Updated plain terminology & info dialog explanation
        self.assertIn("Filter by description", tpl)
        self.assertIn('placeholder="Search descriptions or states"', tpl)
        self.assertIn('placeholder="Search species"', tpl)
        self.assertIn('aria-label="Search likely species"', tpl)
        self.assertIn("Terms in this description", tpl)
        self.assertNotIn("Filter by any trait", tpl)
        self.assertNotIn('placeholder="Filter species"', tpl)
        self.assertNotIn("Matrix trait filter", tpl)

        # Initial loading indicator stays visible when no warm payload is embedded
        self.assertIn('class="tk-status-row{% if initial_step_payload %} hidden{% endif %}"', tpl)
        self.assertIn("automatically calculates the ratios", tpl)

    def test_css_forces_hidden_and_hidden_attr_to_override_unlayered_display_rules(self):
        css = (ROOT / "static" / "css" / "taxonomy_key.css").read_text(encoding="utf-8")
        self.assertRegex(
            css,
            r"\.tk-page\s+\.hidden\s*,\s*\.tk-page\s+\[hidden\]\s*\{[^}]*display:\s*none\s*!important\s*;",
        )

    def test_region_navigation_tabs_use_distinct_underlined_menu_style_from_state_pills(self):
        css = (ROOT / "static" / "css" / "taxonomy_key.css").read_text(encoding="utf-8")
        tabs_match = re.search(r"\.tk-region-tabs\s*\{([^}]*)\}", css)
        tab_match = re.search(r"\.tk-region-tab\s*\{([^}]*)\}", css)
        active_match = re.search(r"\.tk-region-tab\.is-active\s*\{([^}]*)\}", css)
        pill_match = re.search(r"\.tk-state-pill\s*\{([^}]*)\}", css)
        self.assertIsNotNone(tabs_match)
        self.assertIsNotNone(tab_match)
        self.assertIsNotNone(active_match)
        self.assertIsNotNone(pill_match)

        self.assertIn("border-bottom: 1px solid var(--color-gray-200)", tabs_match.group(1))
        self.assertIn("flex-wrap: nowrap", tabs_match.group(1))
        self.assertIn("border-bottom: 2px solid transparent", tab_match.group(1))
        self.assertIn("background: transparent", tab_match.group(1))
        self.assertNotIn("9999px", tab_match.group(1))
        self.assertIn("border-bottom-color: var(--color-gray-900)", active_match.group(1))
        self.assertIn("background: transparent", active_match.group(1))
        self.assertIn("border-radius: 9999px", pill_match.group(1))

    def test_js_uses_dynamic_csrf_abort_controller_pageshow_guard_and_description_copy(self):
        js = (ROOT / "static" / "js" / "taxonomy_key.js").read_text(encoding="utf-8")
        self.assertIn("function getCsrfToken()", js)
        self.assertIn('meta[name="csrf-token"]', js)
        self.assertIn('input[name="csrfmiddlewaretoken"]', js)
        self.assertIn("staging_csrftoken", js)
        self.assertIn("csrftoken", js)
        self.assertIn('"X-CSRFToken": getCsrfToken()', js)
        self.assertIn("AbortController", js)
        self.assertIn("window.setTabLoading", js)
        self.assertIn("function readEmbeddedInitialStep()", js)
        self.assertIn('document.getElementById("tk-initial-step")', js)

        # pageshow must ONLY clear loading on bfcache restore when no request is in flight
        self.assertIn('window.addEventListener("pageshow", function (event)', js)
        self.assertIn("if (event.persisted && !state.activeController)", js)

        # Description copy, search copy, and auto-ratio size measurements UI
        self.assertIn('plural(catalog.length, "description", "descriptions")', js)
        self.assertIn("No descriptions match this search.", js)
        self.assertIn("No species match this search.", js)
        self.assertNotIn("No traits match this filter.", js)
        self.assertNotIn("No species match this filter.", js)
        self.assertIn("function renderSizeMeasurementsCard(", js)
        self.assertIn("Auto-calculated: ", js)
        self.assertIn("Apply measurements", js)

    def test_deploy_and_staging_scripts_queue_warm_key_cache_async(self):
        repo_root = Path(settings.BASE_DIR)
        for rel in (
            Path("scripts") / "staging_deploy.sh",
            Path("scripts") / "staging_refresh.sh",
            Path(".github") / "workflows" / "deploy.yml",
        ):
            text = (repo_root / rel).read_text(encoding="utf-8")
            with self.subTest(file=rel.as_posix()):
                self.assertIn("warm_key_cache --async", text)
                self.assertLess(text.index("warm_taxonomy_cache --async"), text.index("warm_key_cache --async"))
        self.assertEqual(builder.CACHE_TTL_SECONDS, 7 * 86400)

    def test_zero_dashes_in_key_ui_copy(self):
        tpl = (ROOT / "templates" / "beetles" / "taxonomy_key.html").read_text(encoding="utf-8")
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;", " - "):
            self.assertNotIn(forbidden, tpl, f"Forbidden dash {forbidden!r} in taxonomy_key.html")

        js = (ROOT / "static" / "js" / "taxonomy_key.js").read_text(encoding="utf-8")
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;"):
            self.assertNotIn(forbidden, js, f"Forbidden dash {forbidden!r} in taxonomy_key.js")
        for match in re.finditer(r'"([^"]*)"|\'([^\']*)\'', js):
            literal = match.group(1) if match.group(1) is not None else match.group(2)
            self.assertNotIn(" - ", literal, f"Spaced hyphen in taxonomy_key.js: {literal!r}")

        for rel in (
            Path("beetles_app") / "knowledge_key_views.py",
            Path("beetles_app") / "management" / "commands" / "warm_key_cache.py",
        ):
            src = (ROOT / rel).read_text(encoding="utf-8")
            for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;"):
                self.assertNotIn(forbidden, src, f"Forbidden dash {forbidden!r} in {rel}")
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotIn(" - ", node.value, f"Spaced hyphen in {rel}: {node.value!r}")


class KeySelectiveInvalidationTests(PageBehaviourCase):
    """Verify taxonomy_key:ver ONLY bumps on key-relevant changes and ignores unrelated facts/votes/comments."""

    def setUp(self):
        super().setUp()
        cache.clear()
        builder.clear_local_cache()
        builder.register_signals()
        KnowledgeRelease.objects.create(version="v0.0-synth-sel")
        self.sp1 = make_taxon(
            valid_species_id="SEL-1",
            scientific_name="Selectus primus",
            genus="Selectus",
            tribe="Selectini",
            subfamily="Selectinae",
        )
        self.sp2 = make_taxon(
            valid_species_id="SEL-2",
            scientific_name="Selectus secundus",
            genus="Selectus",
            tribe="Selectini",
            subfamily="Selectinae",
        )
        self.trait_fact = _make_fact("sel-t1", "species:SEL-1", label="concave")
        _make_fact("sel-t2", "species:SEL-2", label="convex")

    def test_unrelated_facts_votes_comments_and_waiting_edits_do_not_bump_key_version(self):
        ver_before = builder.get_key_version()

        # Unrelated sections: hosts, places, fungi, organisms, dna
        host_fact = _make_fact(
            "sel-host-1",
            "species:SEL-1",
            section="hosts",
            predicate="has_host",
            label="SynthPinus",
            group="Pinaceae",
            region="",
            aspect="host",
        )
        place_fact = _make_fact(
            "sel-place-1",
            "species:SEL-1",
            section="places",
            predicate="in_place",
            label="Synthland",
            group="Synthland",
            region="Europe",
            aspect="native",
        )
        _make_fact(
            "sel-fungus-1",
            "species:SEL-1",
            section="fungi",
            predicate="associated_with_fungus",
            label="SynthFungus",
            group="fungi",
            region="",
            aspect="symbiont",
        )
        _make_fact(
            "sel-enemy-1",
            "species:SEL-1",
            section="organisms",
            predicate="has_enemy",
            label="SynthWasp",
            group="parasitoid",
            region="",
            aspect="enemy",
        )
        _make_fact(
            "sel-dna-1",
            "species:SEL-1",
            section="dna",
            predicate="has_sequence",
            label="COI-SYNTH",
            group="COI",
            region="",
            aspect="barcode",
        )
        self.assertEqual(builder.get_key_version(), ver_before)

        # Updating & deleting unrelated facts must not bump
        host_fact.label = "SynthPicea"
        host_fact.save()
        place_fact.delete()
        self.assertEqual(builder.get_key_version(), ver_before)

        # Votes and comments on a trait fact must not bump
        vote = KnowledgeVote.objects.create(fact=self.trait_fact, user=self.user, agrees=True)
        vote.agrees = False
        vote.save()
        KnowledgeComment.objects.create(fact=self.trait_fact, user=self.user, text="Synthetic note")
        self.assertEqual(builder.get_key_version(), ver_before)

        # Non-couplet evidence must not bump
        src = _make_source("src:non-couplet")
        KnowledgeEvidence.objects.create(
            fact=self.trait_fact,
            source=src,
            supports=True,
            where="page 14",
        )
        self.assertEqual(builder.get_key_version(), ver_before)

        # Waiting (unaccepted) edit on a trait fact must not bump
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.WAITING,
            fact=self.trait_fact,
            subject="species:SEL-1",
            name="Selectus primus",
            predicate="has_character_state",
            before={"label": "concave"},
            after={"label": "flat"},
            user=self.user,
        )
        self.assertEqual(builder.get_key_version(), ver_before)

        # Accepting an unrelated hosts edit via knowledge_edits.accept must not bump key version
        host_edit = KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.WAITING,
            fact=host_fact,
            subject="species:SEL-1",
            name="Selectus primus",
            predicate="has_host",
            before={"label": "SynthPicea"},
            after={"label": "SynthAbies"},
            user=self.user,
        )
        with override_settings(FACTS_IN_BACKGROUND=False):
            refused = knowledge_edits.accept([host_edit], self.superuser)
        self.assertEqual(refused, [])
        self.assertEqual(builder.get_key_version(), ver_before)

    def test_key_relevant_changes_always_bump_key_version(self):
        # 1. Saving a traits fact bumps
        v0 = builder.get_key_version()
        f_trait = _make_fact("sel-bump-trait", "species:SEL-1", section="traits", predicate="has_character_state", label="punctate", aspect="sculpture")
        v1 = builder.get_key_version()
        self.assertNotEqual(v1, v0)

        # 2. Deleting a traits fact bumps
        f_trait.delete()
        v2 = builder.get_key_version()
        self.assertNotEqual(v2, v1)

        # 3. Saving a size fact bumps
        _make_fact("sel-bump-size", "species:SEL-1", section="size", predicate="has_measurement", label="2.4 mm", group="", region="", aspect="body length")
        v3 = builder.get_key_version()
        self.assertNotEqual(v3, v2)

        # 4. Adding a published KnowledgeKey bumps
        KnowledgeKey.objects.create(
            subject="species:SEL-1",
            title="Synthetic key to Selectus",
            year=2025,
            url="https://example.org/key-selectus",
            complete=True,
        )
        v4 = builder.get_key_version()
        self.assertNotEqual(v4, v3)

        # 5. Adding or updating a Taxon bumps
        sp3 = make_taxon(
            valid_species_id="SEL-3",
            scientific_name="Selectus tertius",
            genus="Selectus",
            tribe="Selectini",
            subfamily="Selectinae",
        )
        v5 = builder.get_key_version()
        self.assertNotEqual(v5, v4)

        sp3.authority = "Synth, 2025"
        sp3.save()
        v6 = builder.get_key_version()
        self.assertNotEqual(v6, v5)

        # 6. Loading a KnowledgeRelease bumps
        KnowledgeRelease.objects.create(version="v0.1-synth-sel")
        v7 = builder.get_key_version()
        self.assertNotEqual(v7, v6)

        # 7. Adding couplet evidence bumps
        src = _make_source("src:couplet-ev")
        KnowledgeEvidence.objects.create(
            fact=self.trait_fact,
            source=src,
            supports=True,
            where="Couplet 3b",
        )
        v8 = builder.get_key_version()
        self.assertNotEqual(v8, v7)

        # 8. Accepting & undoing a traits KnowledgeEdit via knowledge_edits bumps
        trait_edit = KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.WAITING,
            fact=self.trait_fact,
            subject="species:SEL-1",
            name="Selectus primus",
            predicate="has_character_state",
            before={"label": "concave"},
            after={"label": "impressed"},
            user=self.user,
        )
        self.assertEqual(builder.get_key_version(), v8)
        with override_settings(FACTS_IN_BACKGROUND=False):
            refused_acc = knowledge_edits.accept([trait_edit], self.superuser)
        self.assertEqual(refused_acc, [])
        v9 = builder.get_key_version()
        self.assertNotEqual(v9, v8)

        with override_settings(FACTS_IN_BACKGROUND=False):
            refused_undo = knowledge_edits.undo([trait_edit], self.superuser)
        self.assertEqual(refused_undo, [])
        v10 = builder.get_key_version()
        self.assertNotEqual(v10, v9)


class KeyCachingWarmAndFirstPaintTests(PageBehaviourCase):
    """Verify 0-DB-query cache hits, embedded warm first paint, warm_key_cache, CLI, Celery, and fast splits."""

    def setUp(self):
        super().setUp()
        cache.clear()
        builder.clear_local_cache()
        builder.register_signals()
        KnowledgeRelease.objects.create(version="v0.0-synth-cache")
        self.src = _make_source("src:cache-key", "Synth Monograph (2025).", "https://example.org/monograph")
        self.species = []
        for idx, (sf, tr, gn, ep, cur, size_mm, key_where) in enumerate(
            [
                ("Alphininae", "Alphini", "Alphus", "alpha", "concave", "1.6 mm", "couplet 1a"),
                ("Alphininae", "Alphini", "Alphus", "beta", "convex", "2.9 mm", "couplet 1b"),
                ("Betinae", "Betini", "Betus", "gamma", "concave", "1.9 mm", "couplet 2a"),
                ("Betinae", "Betini", "Betus", "delta", "convex", "3.5 mm", ""),
            ],
            start=1,
        ):
            sp_id = f"CKEY-{idx}"
            t = make_taxon(
                valid_species_id=sp_id,
                scientific_name=f"{gn} {ep}",
                genus=gn,
                tribe=tr,
                subfamily=sf,
            )
            self.species.append(t)
            _make_fact(
                f"ck-f{idx}",
                f"species:{sp_id}",
                label=cur,
                group="frons",
                region="head",
                aspect="curvature",
                source=self.src,
                couplet_where=key_where,
            )
            _make_fact(
                f"ck-s{idx}",
                f"species:{sp_id}",
                section="size",
                predicate="has_measurement",
                label=size_mm,
                group="",
                region="",
                aspect="body length",
                source=self.src,
            )
        KnowledgeKey.objects.create(
            subject="species:CKEY-1",
            title="Synthetic key to Alphus",
            year=2025,
            url="https://example.org/key-alphus",
            complete=True,
        )
        # Clear any entries written during setUp so tests start with a clean cold cache
        cache.clear()
        builder.clear_local_cache()
        self.client.force_login(self.superuser)

    def test_scopes_matrix_init_step_and_tree_take_zero_db_queries_when_warm(self):
        # Populate caches cold
        scopes_cold = builder.available_scopes()
        self.assertEqual(scopes_cold["global_count"], 4)

        matrix_cold = builder.build_scope_matrix(scope="", sex="", source_mode="all")
        self.assertEqual(matrix_cold.n_species, 4)

        step_cold = builder.evaluate_step(scope="", sex="", source_mode="all", include_unrecorded=False)
        self.assertEqual(step_cold["remaining_count"], 4)
        self.assertIsNotNone(step_cold["couplet"])

        tree_cold = builder.build_tree(scope="subfamily:Alphininae")
        self.assertFalse(tree_cold["empty"])
        self.assertEqual(tree_cold["diagnostics"]["couplet_count"], 1)

        # Warm hits from L1 RAM take 0 DB queries
        with CaptureQueriesContext(connection) as q_ram:
            self.assertEqual(builder.available_scopes()["global_count"], 4)
            self.assertEqual(builder.build_scope_matrix().n_species, 4)
            step_ram = builder.evaluate_step()
            self.assertEqual(step_ram["remaining_count"], 4)
            self.assertEqual(builder.build_tree(scope="subfamily:Alphininae")["diagnostics"]["couplet_count"], 1)
        self.assertEqual(len(q_ram), 0)

        # Mutating returned step dict must not corrupt cached payload
        step_ram["remaining_count"] = 999
        self.assertEqual(builder.evaluate_step()["remaining_count"], 4)

        # Drop L1 RAM cache; warm hits from L2 Django cache still take 0 DB queries
        builder.clear_local_cache()
        with CaptureQueriesContext(connection) as q_l2:
            self.assertEqual(builder.available_scopes()["global_count"], 4)
            self.assertEqual(builder.build_scope_matrix().n_species, 4)
            self.assertEqual(builder.evaluate_step()["remaining_count"], 4)
            self.assertIsNotNone(builder.peek_cached_initial_step())
            self.assertEqual(builder.build_tree(scope="subfamily:Alphininae")["diagnostics"]["couplet_count"], 1)
        self.assertEqual(len(q_l2), 0)

        # Distinct max_species cap does not collide with uncapped cached tree
        capped = builder.build_tree(scope="subfamily:Alphininae", max_species=1)
        self.assertTrue(capped["too_large"])

    def test_key_page_renders_in_development_badge_and_embeds_warm_initial_step(self):
        url = reverse("ai_key")

        # Cold GET does NOT block computing the matrix, returns no embedded step, and schedules background warm
        from beetlesgallery.beetles_app import tasks

        with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True):
            cache.delete(builder.WARM_DEBOUNCE_KEY)
            with mock.patch.object(tasks.warm_taxonomy_key_cache_task, "apply_async") as mock_async:
                with self.captureOnCommitCallbacks(execute=True):
                    cold_resp = self.client.get(url)
        self.assertEqual(cold_resp.status_code, 200)
        cold_html = cold_resp.content.decode("utf-8")
        self.assertIn('data-testid="tk-preview-badge">In development</span>', cold_html)
        self.assertNotIn("Superuser preview", cold_html)
        self.assertNotIn('id="tk-initial-step"', cold_html)
        # Cold page starts with #tk-loading visible (no hidden class)
        self.assertIn('<div id="tk-loading" class="tk-status-row" role="status"', cold_html)
        self.assertEqual(mock_async.call_count, 1)
        self.assertEqual(mock_async.call_args.kwargs.get("countdown"), 15)

        # Warm the cache; GET /tools/key/ now embeds #tk-initial-step and hides #tk-loading initially
        builder.warm_key_cache()
        warm_resp = self.client.get(url)
        self.assertEqual(warm_resp.status_code, 200)
        warm_html = warm_resp.content.decode("utf-8")
        self.assertIn('id="tk-initial-step"', warm_html)
        self.assertIn('<div id="tk-loading" class="tk-status-row hidden" hidden role="status"', warm_html)
        extractor = _JsonScriptExtractor("tk-initial-step")
        extractor.feed(warm_html)
        self.assertTrue(extractor.found)
        embedded = json.loads(extractor.text)
        self.assertEqual(embedded["remaining_count"], 4)
        self.assertIsNotNone(embedded["couplet"])

        # Legacy ?view=tree query param is ignored (Full tree UI removed) and still embeds #tk-initial-step
        tree_resp = self.client.get(url, {"view": "tree"})
        tree_html = tree_resp.content.decode("utf-8")
        self.assertIn('id="tk-initial-step"', tree_html)
        self.assertNotIn('id="tk-tree-view"', tree_html)
        self.assertNotIn('id="tk-mode-tree"', tree_html)
        # Candidate-subset handoff does NOT embed #tk-initial-step
        cand_resp = self.client.get(url, {"candidates": "CKEY-1,CKEY-2"})
        self.assertNotIn('id="tk-initial-step"', cand_resp.content.decode("utf-8"))

    def test_warm_key_cache_command_async_flag_and_celery_task(self):
        from beetlesgallery.beetles_app import tasks
        from beetlesgallery.celery import app

        # Celery routing check
        route = app.amqp.router.route({}, tasks.warm_taxonomy_key_cache_task.name)
        self.assertEqual(route["queue"].name, "heavy")

        # --async queues Celery task without synchronous warming
        out_async = StringIO()
        with mock.patch.object(tasks.warm_taxonomy_key_cache_task, "delay") as mock_delay:
            call_command("warm_key_cache", "--async", stdout=out_async)
        mock_delay.assert_called_once_with()
        self.assertIn("Queued warm_taxonomy_key_cache_task", out_async.getvalue())
        self.assertIsNone(builder.peek_cached_initial_step())

        # Default synchronous CLI warms global all + all subfamilies (skipping unused keys_only)
        out_sync = StringIO()
        call_command("warm_key_cache", stdout=out_sync)
        self.assertIn("Warmed identification key cache:", out_sync.getvalue())
        self.assertIn("4 species", out_sync.getvalue())
        self.assertIn("2 subfamilies", out_sync.getvalue())
        self.assertIn("1 global modes", out_sync.getvalue())

        # Verify warmed targets hit cache with 0 DB queries while keys_only stays skipped by default
        builder.clear_local_cache()
        with CaptureQueriesContext(connection) as q_warm:
            self.assertIsNotNone(builder.peek_cached_initial_step(scope="", source_mode="all"))
            self.assertIsNone(builder.peek_cached_initial_step(scope="", source_mode="keys_only"))
            self.assertIsNotNone(builder.peek_cached_initial_step(scope="subfamily:Alphininae", source_mode="all"))
            self.assertIsNotNone(builder.peek_cached_initial_step(scope="subfamily:Betinae", source_mode="all"))
        self.assertEqual(len(q_warm), 0)

        # Optional --include-keys-only warms legacy keys_only mode too; --no-keys-only stays accepted
        out_both = StringIO()
        call_command("warm_key_cache", "--include-keys-only", stdout=out_both)
        self.assertIn("2 global modes", out_both.getvalue())
        self.assertIsNotNone(builder.peek_cached_initial_step(scope="", source_mode="keys_only"))
        self.assertEqual(builder.evaluate_step(scope="", source_mode="keys_only")["remaining_count"], 3)

        out_compat = StringIO()
        call_command("warm_key_cache", "--no-keys-only", stdout=out_compat)
        self.assertIn("1 global modes", out_compat.getvalue())

        # Direct task invocation defaults to 1 global mode (all)
        summary = tasks.warm_taxonomy_key_cache_task()
        self.assertEqual(summary["global_species"], 4)
        self.assertEqual(summary["subfamilies_warmed"], 2)
        self.assertEqual(summary["modes_warmed"], 1)

    def test_debounced_schedule_key_warm_respects_setting_and_debounce(self):
        from beetlesgallery.beetles_app import tasks

        with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False):
            with mock.patch.object(tasks.warm_taxonomy_key_cache_task, "apply_async") as mock_async:
                self.assertFalse(builder.schedule_key_warm())
                mock_async.assert_not_called()

        with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True):
            cache.delete(builder.WARM_DEBOUNCE_KEY)
            with mock.patch.object(tasks.warm_taxonomy_key_cache_task, "apply_async") as mock_async:
                with self.captureOnCommitCallbacks(execute=True):
                    self.assertTrue(builder.schedule_key_warm())
                    self.assertFalse(builder.schedule_key_warm())
                self.assertEqual(mock_async.call_count, 1)

    def test_high_cardinality_categorical_and_branch_bound_pruning_match_expected_split(self):
        # Add 8 more synthetic species with a 10-state high-cardinality character + sparse distractors
        for idx in range(5, 13):
            sp_id = f"CKEY-{idx}"
            make_taxon(
                valid_species_id=sp_id,
                scientific_name=f"Alphus extra{idx}",
                genus="Alphus",
                tribe="Alphini",
                subfamily="Alphininae",
            )
            _make_fact(
                f"ck-hc-{idx}",
                f"species:{sp_id}",
                label=f"state_{idx}",
                group="pronotum",
                region="thorax",
                aspect="pattern",
            )
            # Polymorphic overlap on one species
            if idx == 5:
                _make_fact(
                    "ck-hc-5-ov",
                    "species:CKEY-5",
                    label="state_6",
                    group="pronotum",
                    region="thorax",
                    aspect="pattern",
                )
        # Also give CKEY-1..4 states on pronotum|pattern so it has 10+ states across 12 species
        for idx in range(1, 5):
            _make_fact(
                f"ck-hc-{idx}",
                f"species:CKEY-{idx}",
                label=f"state_{idx}",
                group="pronotum",
                region="thorax",
                aspect="pattern",
            )
        # Add sparse 2-species characters that branch-and-bound should safely skip without changing top split
        for d_idx in range(10):
            _make_fact(f"ck-sp-{d_idx}a", "species:CKEY-1", label="yes", group="tarsus", region="legs", aspect=f"detail_{d_idx}")
            _make_fact(f"ck-sp-{d_idx}b", "species:CKEY-2", label="no", group="tarsus", region="legs", aspect=f"detail_{d_idx}")

        step = builder.evaluate_step()
        self.assertIsNotNone(step["couplet"])
        self.assertEqual(step["couplet"]["char_id"], "state:pronotum|pattern")
        self.assertEqual(step["remaining_count"], 12)
        self.assertGreaterEqual(step["couplet"]["lead_a"]["only_count"], 1)
        self.assertGreaterEqual(step["couplet"]["lead_b"]["only_count"], 1)
