"""
Tests for:
  1. Back-button CSS protection across Image Browser and Taxonomy Browser (explicit partial/panel URLs,
     Cache-Control: private, no-store on HTML fragments, Vary: X-Requested-With, clean history URLs,
     desktop & mobile popstate, and bfcache pageshow recovery).
  2. Versioned server-side precomputation and caching for Taxonomy Browser (species images, synonyms,
     user-agnostic species/group panel data, tree/overview process-local + Redis cache, fast search index,
     event-driven invalidation, CSRF & user isolation, management command, and Celery warmer).

Uses small synthetic fixtures only (never real knowledge-graph data).
"""
from io import StringIO
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import (
    access_switches,
    areas,
    knowledge,
    knowledge_edits,
    knowledge_people,
    taxonomy_cache,
)
from beetlesgallery.beetles_app.knowledge_views import get_fact
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeEdit,
    KnowledgeFact,
    KnowledgeVote,
    MorphPartConsensus,
    Synonym,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import clear_taxonomy_browser_cache

User = get_user_model()
_CSRF_META_RE = re.compile(r'<meta\s+name="csrf-token"\s+content="([^"]+)"')


class BackButtonCssProtectionTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.asset = make_image(thumb_small="thumbnails/bb/cc/back1.webp", image_file="originals/bb/cc/back1.jpg")
        self.beetle = make_beetle(image=self.asset, taxon=self.one, bbox="validated", aspect="dorsal")
        self.editor = User.objects.create_user("back_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)

    def test_gallery_partial_and_full_responses_set_safe_cache_and_vary_headers(self):
        self.client.force_login(self.user)
        url = reverse("beetles_image_browser")

        # Full shell response includes style.css and Vary: X-Requested-With
        full_shell = self.client.get(url, {"genus": "Testus"})
        self.assertEqual(full_shell.status_code, 200)
        self.assertIn("style.css", full_shell.content.decode())
        self.assertIn("x-requested-with", full_shell.get("Vary", "").lower())

        # Full SSR response also includes style.css and Vary: X-Requested-With
        full_ssr = self.client.get(url, {"genus": "Testus", "ssr": "1"})
        self.assertEqual(full_ssr.status_code, 200)
        self.assertIn("style.css", full_ssr.content.decode())
        self.assertIn("x-requested-with", full_ssr.get("Vary", "").lower())

        # Partial AJAX response via ?partial=1 + X-Requested-With is bare fragment with private, no-store + Vary
        partial_xhr = self.client.get(
            url,
            {"genus": "Testus", "partial": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(partial_xhr.status_code, 200)
        self.assertEqual(partial_xhr.get("Cache-Control"), "private, no-store")
        self.assertIn("x-requested-with", partial_xhr.get("Vary", "").lower())
        partial_html = partial_xhr.content.decode()
        self.assertIn('id="gallery-results-container"', partial_html)
        self.assertNotIn("<!DOCTYPE html>", partial_html)

        # Explicit ?partial=1 works even without X-Requested-With and keeps private, no-store
        partial_only = self.client.get(url, {"genus": "Testus", "partial": "1"})
        self.assertEqual(partial_only.status_code, 200)
        self.assertEqual(partial_only.get("Cache-Control"), "private, no-store")
        self.assertIn("x-requested-with", partial_only.get("Vary", "").lower())
        self.assertNotIn("<!DOCTYPE html>", partial_only.content.decode())

        # Legacy X-Requested-With without partial=1 still returns fragment with private, no-store + Vary
        xhr_only = self.client.get(url, {"genus": "Testus"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(xhr_only.status_code, 200)
        self.assertEqual(xhr_only.get("Cache-Control"), "private, no-store")
        self.assertIn("x-requested-with", xhr_only.get("Vary", "").lower())

    def test_taxonomy_partial_endpoints_all_return_private_no_store_and_vary(self):
        self.client.force_login(self.editor)
        partial_requests = [
            (reverse("species_page", args=["T-1"]), {"panel": "1"}),
            (reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}),
            (reverse("taxon_find"), {"list": "1", "q": "Testus"}),
            (reverse("fact_card", args=["f1"]), {}),
            (reverse("fact_add"), {"taxon": "species:T-1"}),
        ]
        for url, params in partial_requests:
            with self.subTest(url=url, params=params):
                resp = self.client.get(url, params)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.get("Cache-Control"), "private, no-store")
                self.assertIn("x-requested-with", resp.get("Vary", "").lower())

        # Standalone legacy species URL redirects to Taxonomy Browser; group page keeps style.css and Vary
        self.assertRedirects(
            self.client.get(reverse("species_page", args=["T-1"])),
            f"{reverse('taxonomy_browser')}?species=T-1",
            fetch_redirect_response=False,
        )
        grp_resp = self.client.get(reverse("group_page", args=["genus", "Testus"]))
        self.assertEqual(grp_resp.status_code, 200)
        self.assertIn("style.css", grp_resp.content.decode())
        self.assertIn("x-requested-with", grp_resp.get("Vary", "").lower())

    def test_image_browser_js_uses_partial_param_strips_it_from_history_and_handles_pageshow(self):
        self.client.force_login(self.user)
        html = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertIn("function stripPartialParam(", html)
        self.assertIn("function buildPartialFetchUrl(", html)
        self.assertIn("parsed.searchParams.delete('partial')", html)
        self.assertIn("parsed.searchParams.set('partial', '1')", html)
        self.assertIn("fetch(buildPartialFetchUrl(window.location.href)", html)
        self.assertIn("fetch(buildPartialFetchUrl(targetUrl)", html)
        self.assertIn("window.history.pushState({ url: targetUrl }, '', targetUrl)", html)
        self.assertIn("window.addEventListener('pageshow'", html)

    def test_taxonomy_browser_wires_history_popstate_pageshow_prefetch_and_fetchpriority(self):
        self.client.force_login(self.user)
        html = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertIn("function buildTaxonBrowserUrl(", html)
        self.assertIn('url.searchParams.delete("panel")', html)
        self.assertIn('url.searchParams.delete("partial")', html)
        self.assertIn("history.pushState(navState, \"\", url)", html)
        self.assertIn("history.replaceState(navState, \"\", url)", html)
        self.assertIn('window.addEventListener("popstate"', html)
        self.assertIn('window.addEventListener("pageshow"', html)
        self.assertIn("function showOverview()", html)
        self.assertIn("window.taxonomyClientCache", html)
        self.assertIn("var MAX_CLIENT_CACHE = 80;", html)
        self.assertIn('container.addEventListener("pointerenter", schedulePrefetchFromEvent, true)', html)
        self.assertIn('container.addEventListener("focusin", schedulePrefetchFromEvent)', html)
        self.assertIn('loading="eager" fetchpriority="high"', html)


class TaxonomyCacheHitsAndInvalidationTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.asset = make_image(
            thumb_small="thumbnails/ca/ch/img1.webp",
            image_file="originals/ca/ch/img1.jpg",
            image_sha256="1" * 64,
        )
        self.beetle = make_beetle(image=self.asset, taxon=self.one, bbox="validated", aspect="dorsal")
        self.syn = Synonym.objects.create(
            taxon=self.one,
            name_id="SYN-CACHE-1",
            described_scientific_name="Oldtestus unus",
            authority="Linnaeus",
            year="1758",
        )
        self.editor = User.objects.create_user("cache_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)
        cache.clear()
        taxonomy_cache.clear_local_cache()

    def test_species_images_and_synonyms_cache_hits_and_invalidate_on_changes(self):
        self.client.force_login(self.user)
        # Prime session/areas
        self.client.get(reverse("image_browser"))

        # Species images: first request populates cache, second request hits cache with 0 DB queries
        r1 = self.client.get(reverse("species_images"), {"species_id": "T-1"})
        self.assertEqual(r1.status_code, 200)
        self.assertIn("max-age=120", r1.get("Cache-Control", ""))
        self.assertEqual(len(r1.json()["images"]), 1)

        with CaptureQueriesContext(connection) as warm_img_q:
            r2 = self.client.get(reverse("species_images"), {"species_id": "T-1"})
        self.assertEqual(r2.status_code, 200)
        warm_img_sql = " ".join(q["sql"].lower() for q in warm_img_q)
        for table in ("beetles_app_beetles", "beetles_app_imageasset", "beetles_app_taxon"):
            self.assertNotIn(table, warm_img_sql)
        self.assertEqual(r2.json()["images"], r1.json()["images"])
        with CaptureQueriesContext(connection) as direct_img_q:
            self.assertEqual(taxonomy_cache.get_species_images("T-1"), r1.json()["images"])
        self.assertEqual(len(direct_img_q), 0)

        # Adding a new beetle immediately bumps media_ver so the new image appears right away
        asset2 = make_image(
            thumb_small="thumbnails/ca/ch/img2.webp",
            image_file="originals/ca/ch/img2.jpg",
            image_sha256="2" * 64,
        )
        make_beetle(image=asset2, taxon=self.one, bbox="validated", aspect="lateral")
        r3 = self.client.get(reverse("species_images"), {"species_id": "T-1"})
        self.assertEqual(len(r3.json()["images"]), 2)

        # Described names / synonyms: warm hit does 0 DB queries, new Synonym invalidates immediately
        s1 = self.client.get(reverse("described_names_for_species"), {"species_id": "T-1"})
        self.assertEqual(s1.status_code, 200)
        self.assertIn("max-age=120", s1.get("Cache-Control", ""))
        self.assertEqual(len(s1.json()["names"]), 1)

        with CaptureQueriesContext(connection) as warm_syn_q:
            s2 = self.client.get(reverse("described_names_for_species"), {"species_id": "T-1"})
        warm_syn_sql = " ".join(q["sql"].lower() for q in warm_syn_q)
        for table in ("beetles_app_synonym", "beetles_app_taxon"):
            self.assertNotIn(table, warm_syn_sql)
        self.assertEqual(s2.json()["names"], s1.json()["names"])
        with CaptureQueriesContext(connection) as direct_syn_q:
            self.assertEqual(taxonomy_cache.get_described_names("T-1"), s1.json()["names"])
        self.assertEqual(len(direct_syn_q), 0)

        Synonym.objects.create(
            taxon=self.one,
            name_id="SYN-CACHE-2",
            described_scientific_name="Vetustestus unus",
            authority="Fabricius",
            year="1792",
        )
        s3 = self.client.get(reverse("described_names_for_species"), {"species_id": "T-1"})
        self.assertEqual(len(s3.json()["names"]), 2)

    def test_species_and_group_panels_drop_queries_on_warm_hit_and_invalidate_on_edits(self):
        self.client.force_login(self.user)
        # Prime session/areas
        self.client.get(reverse("image_browser"))

        sp_url = reverse("species_page", args=["T-1"])
        grp_url = reverse("group_page", args=["genus", "Testus"])

        with CaptureQueriesContext(connection) as sp_cold:
            sp_r1 = self.client.get(sp_url, {"panel": "1"})
        self.assertEqual(sp_r1.status_code, 200)

        with CaptureQueriesContext(connection) as sp_warm:
            sp_r2 = self.client.get(sp_url, {"panel": "1"})
        self.assertEqual(sp_r2.status_code, 200)
        self.assertLess(len(sp_warm), len(sp_cold))
        warm_sp_sql = " ".join(q["sql"].lower() for q in sp_warm)
        for table in ("knowledge_fact", "knowledge_evidence", "beetles_app_beetles", "beetles_app_taxon"):
            self.assertNotIn(table, warm_sp_sql)

        with CaptureQueriesContext(connection) as grp_cold:
            grp_r1 = self.client.get(grp_url, {"panel": "1"})
        self.assertEqual(grp_r1.status_code, 200)

        with CaptureQueriesContext(connection) as grp_warm:
            grp_r2 = self.client.get(grp_url, {"panel": "1"})
        self.assertEqual(grp_r2.status_code, 200)
        self.assertLess(len(grp_warm), len(grp_cold))
        warm_grp_sql = " ".join(q["sql"].lower() for q in grp_warm)
        for table in ("knowledge_fact", "knowledge_evidence", "beetles_app_beetles", "beetles_app_taxon"):
            self.assertNotIn(table, warm_grp_sql)

        # Accepting an editor correction immediately invalidates facts_ver so the updated text renders at once
        fact = get_fact("f1")
        edit = knowledge_edits.suggest(
            self.editor,
            KnowledgeEdit.Kind.CORRECT,
            fact=fact,
            typed={"label": "Larix decidua"},
            note="Updated host name",
        )
        self.assertEqual(edit.status, KnowledgeEdit.Status.ACCEPTED)
        sp_r3 = self.client.get(sp_url, {"panel": "1"})
        self.assertIn("Larix decidua", sp_r3.content.decode())

        # Settling a MorphPartConsensus row bumps facts_ver so new anatomy pins appear immediately
        before_ver = taxonomy_cache.get_facts_version()
        MorphPartConsensus.objects.create(
            beetle_id=str(self.beetle.id),
            subject="species:T-1",
            body_part="pronotum",
            body_region="thorax",
            x=0.5,
            y=0.5,
            settled=True,
            not_visible=False,
        )
        after_ver = taxonomy_cache.get_facts_version()
        self.assertNotEqual(before_ver, after_ver)

    def test_tree_overview_and_search_index_hit_cache_and_invalidate_immediately(self):
        self.client.force_login(self.user)
        self.client.get(reverse("image_browser"))

        # Overview + tree warm hits execute zero Taxon/Beetles/ImageAsset queries
        self.assertEqual(self.client.get(reverse("taxonomy_overview")).status_code, 200)
        with CaptureQueriesContext(connection) as ov_warm:
            self.assertEqual(self.client.get(reverse("taxonomy_overview")).status_code, 200)
        ov_sql = " ".join(q["sql"].lower() for q in ov_warm)
        self.assertNotIn("beetles_app_taxon", ov_sql)
        self.assertNotIn("beetles_app_beetles", ov_sql)

        self.assertEqual(self.client.get(reverse("taxonomy_tree_data")).status_code, 200)
        with CaptureQueriesContext(connection) as td_warm:
            self.assertEqual(self.client.get(reverse("taxonomy_tree_data")).status_code, 200)
        td_sql = " ".join(q["sql"].lower() for q in td_warm)
        self.assertNotIn("beetles_app_taxon", td_sql)
        self.assertNotIn("beetles_app_beetles", td_sql)

        # Search index: cold search builds index; warm searches (same & different queries!) do 0 DB queries
        res1 = knowledge.search_all("Oldtestus")
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Synonym" for r in res1))

        with CaptureQueriesContext(connection) as q_same:
            res2 = knowledge.search_all("Oldtestus")
        self.assertEqual(len(q_same), 0)
        self.assertEqual(res2, res1)

        with CaptureQueriesContext(connection) as q_other:
            res3 = knowledge.search_all("Testus")
        self.assertEqual(len(q_other), 0)
        self.assertTrue(any(r["name"] == "Testus" for r in res3))

        # taxonomy_search endpoint also uses the precomputed index with 0 DB queries
        with CaptureQueriesContext(connection) as q_legacy:
            leg_resp = self.client.get(reverse("taxonomy_search"), {"field": "described_name", "query": "Oldtestus"})
        self.assertEqual(leg_resp.status_code, 200)
        self.assertIn("T-1", leg_resp.json()["species_ids"])
        self.assertNotIn("beetles_app_synonym", " ".join(q["sql"].lower() for q in q_legacy))

        # Adding a new Taxon immediately invalidates the search index
        make_taxon(
            "T-FRESH",
            scientific_name="Novus freshus",
            subfamily="Scolytinae",
            tribe="Testini",
            genus="Novus",
            species="freshus",
        )
        res_fresh = knowledge.search_all("Novus freshus")
        self.assertTrue(any(r["species_id"] == "T-FRESH" for r in res_fresh))


class TaxonomyCsrfAndUserIsolationTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.user_a = User.objects.create_user("iso_user_a", password="pw")
        self.user_b = User.objects.create_user("iso_user_b", password="pw")
        self.editor = User.objects.create_user("iso_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)
        cache.clear()
        taxonomy_cache.clear_local_cache()

    def test_distinct_users_never_share_csrf_tokens_edit_controls_or_personal_vote_marks(self):
        # User A flags fact f1
        fact = KnowledgeFact.objects.get(pk="f1")
        knowledge_people.flag_fact(fact, self.user_a, reason=KnowledgeVote.Reason.DOUBTFUL, text="Needs check")

        # Take FACTS_VOTE away from user_b so user_a and user_b have different read-only UI permissions
        access_switches.set_person(
            self.user_b,
            {areas.FACTS_VOTE: access_switches.TAKEN},
            self.superuser,
            access_switches.ACCOUNT,
        )

        # Two separate TestClient instances so each user has a distinct session & CSRF token
        client_a = self.client_class()
        client_b = self.client_class()
        client_ed = self.client_class()
        client_a.force_login(self.user_a)
        client_b.force_login(self.user_b)
        client_ed.force_login(self.editor)

        sp_url = reverse("species_page", args=["T-1"])
        browser_url = f"{reverse('taxonomy_browser')}?species=T-1"

        # Full pages have distinct per-session CSRF tokens
        full_a = client_a.get(browser_url)
        full_b = client_b.get(browser_url)
        self.assertEqual(full_a.status_code, 200)
        self.assertEqual(full_b.status_code, 200)
        tok_a = _CSRF_META_RE.search(full_a.content.decode())
        tok_b = _CSRF_META_RE.search(full_b.content.decode())
        self.assertIsNotNone(tok_a)
        self.assertIsNotNone(tok_b)
        self.assertNotEqual(tok_a.group(1), tok_b.group(1))

        # Panel requests isolate per-user permissions (flag button) and per-user fact.mine without mutating cache
        panel_a = client_a.get(sp_url, {"panel": "1"})
        panel_b = client_b.get(sp_url, {"panel": "1"})
        self.assertEqual(panel_a.status_code, 200)
        self.assertEqual(panel_b.status_code, 200)
        self.assertIn("data-fact-flag=", panel_a.content.decode())
        self.assertNotIn("data-fact-flag=", panel_b.content.decode())

        fact_a = next(f for sec in panel_a.context["lists"] for f in sec["facts"] if f.pk == "f1")
        fact_b = next(f for sec in panel_b.context["lists"] for f in sec["facts"] if f.pk == "f1")
        self.assertIs(fact_a.mine, False)
        self.assertIsNone(fact_b.mine)
        self.assertEqual(fact_a.question, 1)
        self.assertEqual(fact_b.question, 1)

        # Editor viewing ?panel=1&edit=1 sees edit buttons; regular user never receives them
        panel_ed = client_ed.get(sp_url, {"panel": "1", "edit": "1"})
        self.assertIn('data-testid="fact-edit-btn"', panel_ed.content.decode())
        panel_b_again = client_b.get(sp_url, {"panel": "1", "edit": "1"})
        self.assertNotIn('data-testid="fact-edit-btn"', panel_b_again.content.decode())


class TaxonomyCacheWarmerAndCommandTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.sp = make_taxon(
            "WARM-1",
            scientific_name="Warmus testus",
            subfamily="Warminae",
            tribe="Warmini",
            genus="Warmus",
            species="testus",
        )
        self.asset = make_image(
            thumb_small="thumbnails/wa/rm/w1.webp",
            image_file="originals/wa/rm/w1.jpg",
            image_sha256="3" * 64,
        )
        self.beetle = make_beetle(image=self.asset, taxon=self.sp, bbox="validated", aspect="dorsal")
        cache.clear()
        taxonomy_cache.clear_local_cache()

    def test_warm_taxonomy_cache_command_and_celery_task_populate_all_caches(self):
        out = StringIO()
        call_command("warm_taxonomy_cache", stdout=out)
        output = out.getvalue()
        self.assertIn("Warmed taxonomy cache:", output)
        self.assertIn("1 species image lists", output)

        # After warming, species_images, group panels, overview, tree, and search all hit warm caches
        self.client.force_login(self.user)
        self.client.get(reverse("image_browser"))

        with CaptureQueriesContext(connection) as img_q:
            r_img = self.client.get(reverse("species_images"), {"species_id": "WARM-1"})
        self.assertEqual(r_img.status_code, 200)
        self.assertEqual(len(r_img.json()["images"]), 1)
        img_sql = " ".join(q["sql"].lower() for q in img_q)
        for table in ("beetles_app_beetles", "beetles_app_imageasset", "beetles_app_taxon"):
            self.assertNotIn(table, img_sql)
        with CaptureQueriesContext(connection) as direct_warm_img_q:
            self.assertEqual(len(taxonomy_cache.get_species_images("WARM-1")), 1)
        self.assertEqual(len(direct_warm_img_q), 0)

        for rank, name in (("subfamily", "Warminae"), ("tribe", "Warmini"), ("genus", "Warmus")):
            with CaptureQueriesContext(connection) as grp_q:
                r_grp = self.client.get(reverse("group_page", args=[rank, name]), {"panel": "1"})
            self.assertEqual(r_grp.status_code, 200)
            sql = " ".join(q["sql"].lower() for q in grp_q)
            self.assertNotIn("beetles_app_taxon", sql)
            self.assertNotIn("beetles_app_beetles", sql)

        with CaptureQueriesContext(connection) as srch_q:
            hits = knowledge.search_all("Warmus")
        self.assertEqual(len(srch_q), 0)
        self.assertTrue(any(r["name"] == "Warmus" for r in hits))

        # Celery task executes cleanly and is routed to the heavy queue
        from beetlesgallery.beetles_app import tasks
        from beetlesgallery.celery import app

        self.assertEqual(app.amqp.router.route({}, tasks.warm_taxonomy_browser_cache_task.name)["queue"].name, "heavy")
        summary = tasks.warm_taxonomy_browser_cache_task()
        self.assertEqual(summary["species_with_images"], 1)
        self.assertGreaterEqual(summary["groups"], 3)

    def test_debounced_schedule_warm_respects_background_setting_and_debounce_window(self):
        from beetlesgallery.beetles_app import tasks

        with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False):
            with mock.patch.object(tasks.warm_taxonomy_browser_cache_task, "apply_async") as mock_async:
                self.assertFalse(taxonomy_cache.schedule_warm())
                mock_async.assert_not_called()

        with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True):
            cache.delete(taxonomy_cache.WARM_DEBOUNCE_KEY)
            with mock.patch.object(tasks.warm_taxonomy_browser_cache_task, "apply_async") as mock_async:
                with self.captureOnCommitCallbacks(execute=True):
                    self.assertTrue(taxonomy_cache.schedule_warm())
                    # Second call inside the 30s debounce window is skipped
                    self.assertFalse(taxonomy_cache.schedule_warm())
                self.assertEqual(mock_async.call_count, 1)

    def test_bulk_validate_invalidates_taxonomy_cache(self):
        checker = User.objects.create_user("cache_bulk_checker", password="pw")
        AreaGrant.objects.create(user=checker, area=areas.BULK_VALIDATE)
        unval_img = make_image(thumb_small="thumbnails/wa/rm/u1.webp")
        make_beetle(image=unval_img, taxon=self.sp, bbox="unvalidated", aspect="dorsal")
        clear_taxonomy_browser_cache()

        before_ver = taxonomy_cache.get_media_version()
        self.client.force_login(checker)
        resp = self.client.post(reverse("bulk_validate"), {"image": [str(unval_img.pk)]})
        self.assertEqual(resp.status_code, 302)
        after_ver = taxonomy_cache.get_media_version()
        self.assertNotEqual(before_ver, after_ver)
