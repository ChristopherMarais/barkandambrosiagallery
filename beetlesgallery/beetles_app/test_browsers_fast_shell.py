"""Tests for fast-shell progressive loading on the Image Browser (/beetles/) and Taxonomy Browser (/taxonomy/)."""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.models import (
    AccessDefault,
    AreaGrant,
    KnowledgeFact,
    KnowledgeRelease,
    KnowledgeVote,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import (
    TAXONOMY_BROWSER_CACHE_KEY,
    TAXONOMY_OVERVIEW_CACHE_KEY,
    clear_taxonomy_browser_cache,
)

User = get_user_model()


class ImageBrowserFastShellTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.taxon = make_taxon(
            "SHELL-1",
            scientific_name="Ips typographus",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
        )
        cls.beetles = [
            make_beetle(
                image=make_image(
                    image_institution=f"INST-{i}",
                    thumb_small=f"thumbnails/sh/el/t{i}.webp",
                ),
                taxon=cls.taxon,
                bbox="validated",
                collection_country="USA" if i % 2 == 0 else "Germany",
            )
            for i in range(6)
        ]

    def setUp(self):
        super().setUp()
        cache.clear()

    def test_initial_shell_renders_layout_without_querying_beetles_or_filters(self):
        self.client.force_login(self.user)
        # Prime session/areas defaults first so only the page's own queries are inspected
        self.client.get(reverse("image_browser"))

        with CaptureQueriesContext(connection) as queries:
            res = self.client.get(reverse("beetles_image_browser"), {"country": "USA", "q": "Ips"})

        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.context["shell_mode"])
        self.assertIsNone(res.context["total_matches"])

        sqls = [q["sql"].lower() for q in queries]
        for heavy_table in ("beetles_app_beetles", "beetles_app_imageasset", "beetles_app_taxon"):
            self.assertFalse(
                any(heavy_table in s for s in sqls),
                f"Initial Image Browser shell unexpectedly queried {heavy_table}: {sqls}",
            )

        html = res.content.decode()
        self.assertIn('data-shell-pending="1"', html)
        self.assertIn('data-testid="gallery-skeleton"', html)
        self.assertIn('id="card-view"', html)
        self.assertIn('id="gallery-view"', html)
        self.assertIn("beetles_view_mode", html)
        self.assertIn(reverse("gallery_filters"), html)
        self.assertIn("Country: USA", html)
        self.assertIn('value="USA" selected', html)
        self.assertIn("ssr=1", html)

    def test_filters_endpoint_caches_options_respects_query_and_access(self):
        self.client.logout()
        res = self.client.get(reverse("gallery_filters"))
        self.assertEqual(res.status_code, 200)
        self.assertIn("max-age=60", res.get("Cache-Control", ""))
        self.assertEqual(self.client.post(reverse("gallery_filters")).status_code, 405)

        groups = {g["category"]: g["filters"] for g in res.json()["filter_groups"]}
        self.assertIn("Taxonomy", groups)
        self.assertIn("Specimen Details", groups)
        country_cfg = next(f for f in groups["Specimen Details"] if f["param"] == "country")
        self.assertIn("USA", country_cfg["options"])
        self.assertIn("Germany", country_cfg["options"])

        # Gated when BROWSE_IMAGES is restricted to ticked accounts
        AccessDefault.objects.update_or_create(key=areas.BROWSE_IMAGES, defaults={"level": areas.TICKED})
        areas.clear_defaults_cache()
        self.assertEqual(self.client.get(reverse("gallery_filters")).status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("gallery_filters")).status_code, 403)

    def test_ajax_results_eager_load_first_four_images_and_lazy_load_the_rest(self):
        self.client.force_login(self.user)
        res = self.client.get(
            reverse("beetles_image_browser"),
            {"per_page": "6"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn('data-total-matches="6"', html)
        # 4 eager + 2 lazy in Card View, and 4 eager + 2 lazy in Gallery View
        self.assertEqual(html.count('loading="eager" fetchpriority="high"'), 8)
        self.assertEqual(html.count('loading="lazy"'), 4)

    def test_ssr_fallback_renders_full_page_for_noscript_clients(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse("beetles_image_browser"), {"ssr": "1"})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.context["shell_mode"])
        self.assertEqual(res.context["total_matches"], 6)
        self.assertNotIn('data-shell-pending="1"', res.content.decode())


class TaxonomyBrowserFastShellTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.taxon = make_taxon(
            "TAX-1",
            scientific_name="Xyleborus affinis",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )
        cls.asset = make_image(thumb_small="thumbnails/ta/x1/t.webp")
        cls.beetle = make_beetle(image=cls.asset, taxon=cls.taxon, bbox="validated", aspect="dorsal")
        cls.editor = User.objects.create_user("fast_shell_editor", password="pw")
        AreaGrant.objects.create(user=cls.editor, area=areas.FACTS)

    def setUp(self):
        super().setUp()
        clear_taxonomy_browser_cache()

    def test_taxonomy_shell_omits_inline_tree_and_skips_heavy_queries(self):
        self.client.force_login(self.user)
        self.client.get(reverse("image_browser"))

        with CaptureQueriesContext(connection) as queries:
            res = self.client.get(reverse("taxonomy_browser"))

        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.context["has_taxa"])
        self.assertNotIn("taxonomy_tree_json", res.context)
        self.assertNotIn("species_map_json", res.context)

        sqls = [q["sql"].lower() for q in queries]
        for heavy_table in ("beetles_app_beetles", "beetles_app_imageasset", "beetles_app_knowledgevote"):
            self.assertFalse(
                any(heavy_table in s for s in sqls),
                f"Initial Taxonomy shell unexpectedly queried {heavy_table}: {sqls}",
            )

        html = res.content.decode()
        self.assertIn('data-testid="taxonomy-tree-skeleton"', html)
        self.assertIn('data-testid="subfamilies-skeleton"', html)
        self.assertIn(reverse("taxonomy_tree_data"), html)
        self.assertIn(reverse("taxonomy_overview"), html)
        self.assertNotIn("Xyleborus affinis", html)

    def test_overview_and_tree_data_endpoints_cache_gate_and_expose_edit_flags_only_to_editors(self):
        KnowledgeRelease.objects.create(version="v-test", fact_count=1, source_count=1)
        KnowledgeFact.objects.create(
            fact_id="f-shell-1",
            subject="species:TAX-1",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            label="Pinus",
            statement="Host: Pinus",
        )
        KnowledgeVote.objects.create(fact_id="f-shell-1", user=self.user, agrees=False, reason="doubtful")

        # Anonymous redirected
        self.client.logout()
        self.assertEqual(self.client.get(reverse("taxonomy_overview")).status_code, 302)
        self.assertEqual(self.client.get(reverse("taxonomy_tree_data")).status_code, 302)

        # Basic user gets cached data, cannot use POST, and does not receive edit-only flagged lists
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse("taxonomy_overview")).status_code, 405)
        self.assertEqual(self.client.post(reverse("taxonomy_tree_data")).status_code, 405)

        ov = self.client.get(reverse("taxonomy_overview"), {"edit": "1"})
        self.assertEqual(ov.status_code, 200)
        self.assertIn("max-age=30", ov.get("Cache-Control", ""))
        ov_data = ov.json()
        self.assertTrue(ov_data["facts_loaded"])
        self.assertEqual(ov_data["flagged_count"], 0)
        self.assertEqual(ov_data["subfamilies"][0]["name"], "Scolytinae")
        self.assertIsNotNone(cache.get(TAXONOMY_OVERVIEW_CACHE_KEY))

        td = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"})
        self.assertEqual(td.status_code, 200)
        self.assertIn("max-age=60", td.get("Cache-Control", ""))
        td_data = td.json()
        self.assertEqual(td_data["flagged_subjects"], [])
        self.assertEqual(td_data["species_map"]["TAX-1"]["scientificName"], "Xyleborus affinis")
        self.assertIsNotNone(cache.get(TAXONOMY_BROWSER_CACHE_KEY))

        # Editor receives live flagged_count & flagged_subjects with no-cache headers
        self.client.force_login(self.editor)
        ov_edit = self.client.get(reverse("taxonomy_overview"), {"edit": "1"})
        self.assertEqual(ov_edit.status_code, 200)
        self.assertIn("no-cache", ov_edit.get("Cache-Control", ""))
        self.assertEqual(ov_edit.json()["flagged_count"], 1)

        td_edit = self.client.get(reverse("taxonomy_tree_data"), {"edit": "1"})
        self.assertEqual(td_edit.status_code, 200)
        self.assertIn("no-cache", td_edit.get("Cache-Control", ""))
        self.assertEqual(td_edit.json()["flagged_subjects"], ["species:TAX-1"])

        # Clearing cache drops both keys
        clear_taxonomy_browser_cache()
        self.assertIsNone(cache.get(TAXONOMY_BROWSER_CACHE_KEY))
        self.assertIsNone(cache.get(TAXONOMY_OVERVIEW_CACHE_KEY))
