"""Tests for Multi-validate (/tools/bulk-validate/) fast-shell, lazy filters, cached counts, and Back-button CSS safety."""
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import areas, bulk_validate
from beetlesgallery.beetles_app.models import AreaGrant, ImageAsset, ImageLock
from beetlesgallery.beetles_app.test_auth_and_theme_rules import _find_prose_dash_lines
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import clear_taxonomy_browser_cache

User = get_user_model()
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


class BulkValidateFastShellTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.checker = User.objects.create_user("bv_fast_checker", password="pw")
        AreaGrant.objects.create(user=cls.checker, area=areas.BULK_VALIDATE)
        cls.other_curator = User.objects.create_user("bv_fast_other", password="pw")

        cls.taxon_a = make_taxon(
            "BVF-1",
            scientific_name="Ips typographus",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
        )
        cls.taxon_b = make_taxon(
            "BVF-2",
            scientific_name="Xyleborus affinis",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )

        cls.images = []
        for idx in range(10):
            img = make_image(
                image_institution="UF" if idx % 2 == 0 else "BYU",
                photographer="Dr. Alpha" if idx == 0 else "Dr. Beta",
                thumb_small=f"thumbnails/bv/fs/t{idx}.webp",
                image_file=f"originals/bv/fs/o{idx}.jpg",
            )
            make_beetle(
                image=img,
                taxon=cls.taxon_a if idx < 5 else cls.taxon_b,
                bbox="unvalidated",
                collection_country="USA" if idx == 0 else "Germany",
                aspect="dorsal",
            )
            cls.images.append(img)

    def setUp(self):
        super().setUp()
        cache.clear()
        self.client.force_login(self.checker)

    def test_initial_shell_skips_heavy_queries_and_paints_layout_skeleton(self):
        # Prime session and area defaults first so only the page's own queries are counted
        self.client.get(reverse("image_browser"))

        with CaptureQueriesContext(connection) as queries:
            res = self.client.get(reverse("bulk_validate"), {"genus": "Ips", "q": "typographus"})

        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.context["shell_mode"])
        self.assertIsNone(res.context["page"])
        self.assertIsNone(res.context["total"])
        self.assertIn("X-Requested-With", res.get("Vary", ""))

        sqls = [q["sql"].lower() for q in queries]
        for heavy_table in (
            "beetles_app_beetles",
            "beetles_app_imageasset",
            "beetles_app_taxon",
            "beetles_app_imagelock",
            "beetles_app_modelprediction",
        ):
            self.assertFalse(
                any(heavy_table in s for s in sqls),
                f"Initial Multi-validate shell unexpectedly queried {heavy_table}: {sqls}",
            )

        html = res.content.decode("utf-8")
        self.assertIn('data-shell-pending="1"', html)
        self.assertIn('data-testid="bulk-skeleton"', html)
        self.assertIn('data-testid="bulk-sticky-bar"', html)
        self.assertIn('data-testid="validate-selected"', html)
        self.assertIn('data-testid="bulk-info-btn"', html)
        self.assertIn(reverse("bulk_validate_filters"), html)
        self.assertIn('data-dynamic="1"', html)
        self.assertIn("Genus: Ips", html)
        self.assertIn('value="Ips" selected', html)
        self.assertIn("ssr=1", html)
        self.assertNotIn('data-testid="bulk-image"', html)

    def test_ssr_fallback_renders_full_page_with_cards_and_filters(self):
        res = self.client.get(reverse("bulk_validate"), {"ssr": "1"})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.context["shell_mode"])
        self.assertEqual(res.context["total"], 10)
        self.assertIn("X-Requested-With", res.get("Vary", ""))
        self.assertTemplateUsed(res, "beetles/bulk_validate.html")
        self.assertTemplateUsed(res, "beetles/includes/bulk_validate_results.html")

        html = res.content.decode("utf-8")
        self.assertNotIn('data-shell-pending="1"', html)
        self.assertEqual(html.count('data-testid="bulk-image"'), 10)
        self.assertIn("Dr. Alpha", html)
        self.assertIn('data-dynamic="0"', html)

    def test_partial_response_headers_template_image_priority_and_quality(self):
        for query, headers in (
            ({"partial": "1"}, {}),
            ({}, {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}),
            ({"partial": "1"}, {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}),
        ):
            with self.subTest(query=query, headers=headers):
                res = self.client.get(reverse("bulk_validate"), query, **headers)
                self.assertEqual(res.status_code, 200)
                self.assertTemplateUsed(res, "beetles/includes/bulk_validate_results.html")
                self.assertTemplateNotUsed(res, "beetles/bulk_validate.html")
                self.assertIsNone(res.context["filter_groups"])
                self.assertEqual(res.get("Cache-Control"), "private, no-store")
                self.assertIn("X-Requested-With", res.get("Vary", ""))

        html = self.client.get(
            reverse("bulk_validate"),
            {"partial": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).content.decode("utf-8")
        # First 8 cards are eager + fetchpriority=high; remaining 2 are lazy
        self.assertEqual(html.count('loading="eager" fetchpriority="high"'), 8)
        self.assertEqual(html.count('loading="lazy"'), 2)
        # Image quality is never downgraded: keeps thumb_small + full display_url
        first_img = self.images[0]
        self.assertIn(f'src="{first_img.thumb_small.url}"', html)
        self.assertIn(f'data-full-src="{first_img.display_url}" data-thumb', html)

    def test_back_button_css_safety_strips_partial_from_links_next_and_redirect(self):
        with mock.patch.object(bulk_validate, "PER_PAGE", 4):
            res = self.client.get(
                reverse("bulk_validate"),
                {"q": "Ips", "partial": "1", "page": "1"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get("Cache-Control"), "private, no-store")
            self.assertIn("X-Requested-With", res.get("Vary", ""))
            html = res.content.decode("utf-8")
            self.assertIn("page=2", html)
            self.assertNotIn("partial=1", html)
            self.assertEqual(res.context["clean_full_path"], f"{reverse('bulk_validate')}?q=Ips&page=1")
            self.assertEqual(res.context["next_page_url"], f"{reverse('bulk_validate')}?q=Ips&page=2")

        # Defensive server-side strip of partial=1 from POST next redirect
        dirty_next = f"{reverse('bulk_validate')}?q=Ips&partial=1&page=2"
        post_res = self.client.post(
            reverse("bulk_validate"),
            {"image": [str(self.images[0].pk)], "next": dirty_next},
        )
        self.assertRedirects(
            post_res,
            f"{reverse('bulk_validate')}?q=Ips&page=2",
            fetch_redirect_response=False,
        )

    def test_filters_endpoint_access_caching_and_invalidation_on_post(self):
        filters_url = reverse("bulk_validate_filters")

        # Anonymous -> login redirect
        self.client.logout()
        self.assertEqual(self.client.get(filters_url).status_code, 302)

        # Basic / staff without BULK_VALIDATE -> 403
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(filters_url).status_code, 403)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(filters_url).status_code, 403)

        # Authorized BULK_VALIDATE user -> 200 JSON, POST -> 405
        self.client.force_login(self.checker)
        self.assertEqual(self.client.post(filters_url).status_code, 405)

        res1 = self.client.get(filters_url)
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.get("Cache-Control"), "private, max-age=30")
        data1 = res1.json()
        groups1 = {g["category"]: g["filters"] for g in data1["filter_groups"]}
        self.assertIn("Taxonomy", groups1)
        self.assertIn("Collection", groups1)
        self.assertIn("Image & ROI Details", groups1)
        country_opts = next(f["options"] for f in groups1["Collection"] if f["param"] == "country")
        self.assertIn("USA", country_opts)
        self.assertIn("Germany", country_opts)
        self.assertIn("Dr. Alpha", data1["photographer_options"])
        self.assertIn("Dr. Beta", data1["photographer_options"])

        # Second call (even with active facet selected) hits cache with 0 DB queries on specimen tables
        with CaptureQueriesContext(connection) as cached_queries:
            res2 = self.client.get(filters_url, {"country": "USA"})
        self.assertEqual(res2.status_code, 200)
        sqls = [q["sql"].lower() for q in cached_queries]
        self.assertFalse(any("beetles_app_beetles" in s or "beetles_app_imageasset" in s for s in sqls), sqls)
        groups2 = {g["category"]: g["filters"] for g in res2.json()["filter_groups"]}
        country_cfg = next(f for f in groups2["Collection"] if f["param"] == "country")
        self.assertEqual(country_cfg["selected"], ["USA"])

        # Validating images[0] (the only USA / Dr. Alpha image) bumps bulk_validate:ver and refreshes options
        ver_before = cache.get(bulk_validate.BULK_VALIDATE_VERSION_KEY)
        post_res = self.client.post(reverse("bulk_validate"), {"image": [str(self.images[0].pk)]})
        self.assertEqual(post_res.status_code, 302)
        ver_after = cache.get(bulk_validate.BULK_VALIDATE_VERSION_KEY)
        self.assertGreater(ver_after, ver_before)

        res3 = self.client.get(filters_url)
        data3 = res3.json()
        groups3 = {g["category"]: g["filters"] for g in data3["filter_groups"]}
        country_opts_after = next(f["options"] for f in groups3["Collection"] if f["param"] == "country")
        self.assertNotIn("USA", country_opts_after)
        self.assertIn("Germany", country_opts_after)
        self.assertNotIn("Dr. Alpha", data3["photographer_options"])

        # clear_taxonomy_browser_cache() also bumps bulk_validate:ver
        clear_taxonomy_browser_cache()
        self.assertGreater(cache.get(bulk_validate.BULK_VALIDATE_VERSION_KEY), ver_after)

        # Superuser also has access
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(filters_url).status_code, 200)

    def test_pagination_count_is_cached_across_page_flips_and_invalidated_on_post(self):
        with mock.patch.object(bulk_validate, "PER_PAGE", 4):
            # Cold page 1 populates cached COUNT(*)
            with CaptureQueriesContext(connection) as q_page1:
                res1 = self.client.get(
                    reverse("bulk_validate"),
                    {"partial": "1", "page": "1"},
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                )
            self.assertEqual(res1.status_code, 200)
            self.assertEqual(res1.context["total"], 10)
            self.assertTrue(any("count(" in q["sql"].lower() for q in q_page1))

            # Page 2 reuses cached COUNT(*) without running SELECT COUNT(*)
            with CaptureQueriesContext(connection) as q_page2:
                res2 = self.client.get(
                    reverse("bulk_validate"),
                    {"partial": "1", "page": "2"},
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                )
            self.assertEqual(res2.status_code, 200)
            self.assertEqual(res2.context["total"], 10)
            self.assertEqual(len(res2.context["page"].object_list), 4)
            self.assertFalse(
                any("select count(" in q["sql"].lower() for q in q_page2),
                [q["sql"] for q in q_page2],
            )

            # POST validation bumps version so cached count immediately updates to 8
            self.client.post(
                reverse("bulk_validate"),
                {"image": [str(self.images[0].pk), str(self.images[1].pk)]},
            )
            res3 = self.client.get(
                reverse("bulk_validate"),
                {"partial": "1", "page": "1"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(res3.context["total"], 8)

    def test_preserved_top_right_ticks_lock_guard_client_hooks_and_zero_em_dashes(self):
        ImageLock.objects.create(image_asset=self.images[0], locked_by=self.other_curator)
        partial_html = self.client.get(
            reverse("bulk_validate"),
            {"partial": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).content.decode("utf-8")
        self.assertIn('class="bv-pick-badge"', partial_html)
        self.assertIn('data-testid="bulk-lock-badge"', partial_html)
        self.assertIn("Open in Annotate (bv_fast_other)", partial_html)

        # Locked image still cannot be bulk-validated via POST
        self.client.post(reverse("bulk_validate"), {"image": [str(self.images[0].pk)]})
        self.assertFalse(ImageAsset.objects.get(pk=self.images[0].pk).is_validated)

        shell_src = (TEMPLATES / "bulk_validate.html").read_text(encoding="utf-8")
        results_src = (TEMPLATES / "includes" / "bulk_validate_results.html").read_text(encoding="utf-8")
        pills_src = (TEMPLATES / "includes" / "_bulk_validate_active_pills.html").read_text(encoding="utf-8")

        # Top-right tick positioning preserved
        pick_css = shell_src[shell_src.index(".bv-pick-badge {"):]
        pick_css = pick_css[:pick_css.index("}")]
        self.assertIn("top: 0.5rem;", pick_css)
        self.assertIn("right: 0.5rem;", pick_css)

        # Required client-side architecture hooks & zero innerHTML / modal leftovers
        for token in (
            "AbortController",
            "popstate",
            "pageshow",
            "e.persisted",
            "loading-spinner-sm",
            "pageCache",
            "prefetchPage",
            "toPartialFetchUrl",
            "toCleanSameOriginUrl",
            "X-Requested-With",
        ):
            self.assertIn(token, shell_src, token)
        self.assertNotIn("bulk-roi-detail-modal", shell_src)
        self.assertNotIn("openDetailModal", shell_src)
        self.assertNotIn("innerHTML", shell_src)
        self.assertNotIn("innerHTML", results_src)

        # Zero prose em-dashes or spaced en-dashes across all touched templates
        for name, text in (
            ("bulk_validate.html", shell_src),
            ("bulk_validate_results.html", results_src),
            ("_bulk_validate_active_pills.html", pills_src),
        ):
            self.assertEqual(_find_prose_dash_lines(text), [], f"Prose dashes found in {name}")
