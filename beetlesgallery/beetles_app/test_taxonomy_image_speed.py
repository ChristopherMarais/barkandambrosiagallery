"""
Tests for Taxonomy Browser speed optimizations:
  1. Lightweight ~320px WebP card preview derivative (reusing existing 720px previews when on disk).
  2. Direct /media/previews/... URL serving when cached on disk (zero DB queries, 1-year immutable cache)
     vs on-demand /images/<uuid>/card/ and /images/<uuid>/preview/ fallback endpoints.
  3. Taxonomy Browser compact cards & species grids using 320px card previews while standalone species
     lead photos and specimen detail views stay on 720px previews.
  4. Cold-miss auto-warming in taxonomy_cache (debounced, respecting background settings).
  5. warm_taxonomy_previews() pre-building missing previews and upgrading cached Redis URLs to direct paths.
  6. warm_taxonomy_cache --async / --previews CLI flags, Celery routing, and deploy script hooks.

Uses tiny synthetic fixtures only (never real knowledge-graph data).
"""
import io
from io import StringIO
from pathlib import Path
from unittest import mock
import uuid

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import image_previews, knowledge, tasks, taxonomy_cache
from beetlesgallery.beetles_app.test_image_previews_and_gating import MediaTempMixin
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.cache_policy import MEDIA_IMAGE_CACHE


class CardPreviewDerivativeAndDirectServingTests(MediaTempMixin, PageBehaviourCase):
    def test_card_preview_generation_and_720px_fast_path_reuse(self):
        asset = self.make_real_asset((2000, 1000))

        # 1. Build 720px preview first
        lead_path, lead_ctype = image_previews.ensure_preview(asset, max_side=image_previews.PREVIEW_MAX_SIDE)
        self.assertIsNotNone(lead_path)
        self.assertTrue(lead_path.name.endswith(f"_720_v{image_previews.VERSION}.{image_previews.file_format()[1]}"))
        with Image.open(lead_path) as im:
            self.assertEqual(im.size, (720, 360))

        # 2. Building 320px card preview reuses the existing 720px file and NEVER reopens the original
        with mock.patch.object(image_previews, "_source", side_effect=AssertionError("should not open original")):
            card_path, card_ctype = image_previews.ensure_preview(asset, max_side=image_previews.CARD_PREVIEW_MAX_SIDE)
        self.assertIsNotNone(card_path)
        self.assertEqual(card_ctype, lead_ctype)
        self.assertTrue(card_path.name.endswith(f"_320_v{image_previews.VERSION}.{image_previews.file_format()[1]}"))
        self.assertNotEqual(card_path, lead_path)
        with Image.open(card_path) as im:
            self.assertEqual(im.size, (320, 160))

        # 3. Direct 320px generation without an existing 720px preview also works and does not upscale small originals
        small = self.make_real_asset((240, 180))
        small_path, _ = image_previews.ensure_preview(small, max_side=image_previews.CARD_PREVIEW_MAX_SIDE)
        self.assertIsNotNone(small_path)
        with Image.open(small_path) as im:
            self.assertEqual(im.size, (240, 180))

        # 4. If a 720px file on disk is unreadable, 320px generation gracefully falls back to the original
        corrupt_lead = self.make_real_asset((1200, 600))
        lead_p = image_previews.preview_path(corrupt_lead, max_side=image_previews.PREVIEW_MAX_SIDE)
        lead_p.parent.mkdir(parents=True, exist_ok=True)
        lead_p.write_bytes(b"corrupt-webp")
        with self.assertLogs("beetlesgallery.beetles_app.image_previews", "WARNING"):
            recovered_card, _ = image_previews.ensure_preview(
                corrupt_lead, max_side=image_previews.CARD_PREVIEW_MAX_SIDE
            )
        self.assertIsNotNone(recovered_card)
        with Image.open(recovered_card) as im:
            self.assertEqual(im.size, (320, 160))

    def test_direct_media_url_when_on_disk_vs_on_demand_fallback_endpoint(self):
        asset = self.make_real_asset((1600, 800))

        # Before preview files exist on disk, URL builders fall back to on-demand endpoints
        self.assertEqual(
            image_previews.direct_preview_url_if_exists(
                asset.id, asset.image_file.name, asset.image_sha256, max_side=image_previews.CARD_PREVIEW_MAX_SIDE
            ),
            "",
        )
        fallback_card = image_previews.card_preview_url(asset)
        fallback_lead = image_previews.preview_url(asset)
        self.assertTrue(fallback_card.startswith(f"/images/{asset.id}/card/?v="))
        self.assertTrue(fallback_lead.startswith(f"/images/{asset.id}/preview/?v="))

        # Build ONLY the 320px card preview: card URL upgrades to /media/previews/..., lead URL stays on-demand
        card_path, _ = image_previews.ensure_preview(asset, max_side=image_previews.CARD_PREVIEW_MAX_SIDE)
        expected_card_rel = image_previews.preview_name(asset, max_side=image_previews.CARD_PREVIEW_MAX_SIDE)
        self.assertEqual(image_previews.card_preview_url(asset), f"/media/{expected_card_rel}")
        self.assertEqual(asset.card_preview_url, f"/media/{expected_card_rel}")
        self.assertEqual(image_previews.card_preview_url(asset, prefer_direct=False), fallback_card)
        self.assertEqual(image_previews.preview_url(asset), fallback_lead)

        # Serving the direct /media/previews/... URL answers 200 with 1-year immutable Cache-Control and 0 DB queries
        self.client.logout()
        with CaptureQueriesContext(connection) as queries:
            direct_res = self.client.get(asset.card_preview_url)
        self.assertEqual(direct_res.status_code, 200)
        self.assertEqual(direct_res["Cache-Control"], MEDIA_IMAGE_CACHE)
        self.assertEqual(len(queries), 0)
        body = b"".join(direct_res.streaming_content)
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.size, (320, 160))
        self.assertTrue(card_path.exists())

        # Build the 720px lead preview: lead URL also upgrades to /media/previews/...
        image_previews.ensure_preview(asset, max_side=image_previews.PREVIEW_MAX_SIDE)
        expected_lead_rel = image_previews.preview_name(asset, max_side=image_previews.PREVIEW_MAX_SIDE)
        self.assertEqual(image_previews.preview_url(asset), f"/media/{expected_lead_rel}")
        self.assertEqual(image_previews.preview_url(asset, prefer_direct=False), fallback_lead)

    def test_image_card_preview_serve_view_headers_methods_and_fallbacks(self):
        asset = self.make_real_asset((2000, 1000), thumb=True)
        self.client.logout()

        # On-demand card endpoint generates & serves 320px WebP with immutable public caching
        url = image_previews.card_preview_url(asset, prefer_direct=False)
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], image_previews.file_format()[2])
        self.assertEqual(res["Cache-Control"], MEDIA_IMAGE_CACHE)
        body = b"".join(res.streaming_content)
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.size, (320, 160))

        # POST rejected; unknown / deleted assets 404
        self.assertEqual(self.client.post(reverse("image_card_preview", args=[asset.id])).status_code, 405)
        self.assertEqual(self.client.get(reverse("image_card_preview", args=[uuid.uuid4()])).status_code, 404)

        # Missing original falls back to thumb_small with short public cache
        missing_src = self.make_real_asset((1200, 600), thumb=True)
        (Path(self.media) / missing_src.image_file.name).unlink()
        with self.assertLogs("beetlesgallery.beetles_app.image_previews", "WARNING"):
            fb_res = self.client.get(reverse("image_card_preview", args=[missing_src.id]))
        self.assertEqual(fb_res.status_code, 200)
        self.assertEqual(fb_res["Cache-Control"], "public, max-age=300")
        b"".join(fb_res.streaming_content)

        # Missing original and no thumb returns 404
        no_thumb = self.make_real_asset((1200, 600), thumb=False)
        (Path(self.media) / no_thumb.image_file.name).unlink()
        with self.assertLogs("beetlesgallery.beetles_app.image_previews", "WARNING"):
            self.assertEqual(self.client.get(reverse("image_card_preview", args=[no_thumb.id])).status_code, 404)

        asset.delete()
        self.assertEqual(self.client.get(reverse("image_card_preview", args=[asset.id])).status_code, 404)


class TaxonomyColdMissWarmAndPreviewWarmerTests(MediaTempMixin, PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.sp1 = make_taxon(
            "SPD-1",
            scientific_name="Speedus primus",
            subfamily="Speedinae",
            tribe="Speedini",
            genus="Speedus",
            species="primus",
        )
        self.sp2 = make_taxon(
            "SPD-2",
            scientific_name="Speedus secundus",
            subfamily="Speedinae",
            tribe="Speedini",
            genus="Speedus",
            species="secundus",
        )
        self.lead_asset = self.make_real_asset((1600, 800), thumb=True)
        self.second_asset = self.make_real_asset((1400, 700), thumb=True)
        self.third_asset = self.make_real_asset((1200, 600), thumb=True)
        self.sp2_asset = self.make_real_asset((1500, 750), thumb=True)

        make_beetle(image=self.lead_asset, taxon=self.sp1, bbox="validated", aspect="dorsal")
        make_beetle(image=self.second_asset, taxon=self.sp1, bbox="validated", aspect="lateral")
        make_beetle(image=self.third_asset, taxon=self.sp1, bbox="unvalidated", aspect="label")
        make_beetle(image=self.sp2_asset, taxon=self.sp2, bbox="validated", aspect="dorsal")

        cache.clear()
        taxonomy_cache.clear_local_cache()

    def test_taxonomy_cards_use_320px_card_urls_while_lead_photo_keeps_720px(self):
        self.client.force_login(self.user)

        overview = self.client.get(reverse("taxonomy_overview")).json()["subfamilies"]
        speedinae = next(sf for sf in overview if sf["name"] == "Speedinae")
        self.assertTrue(speedinae["full"].startswith("/images/") and "/card/" in speedinae["full"])

        panel = self.client.get(reverse("group_page", args=["genus", "Speedus"]), {"panel": "1"}).content.decode()
        self.assertIn(f'data-full-src="{self.lead_asset.card_preview_url}"', panel)
        self.assertIn(f'data-full-src="{self.sp2_asset.card_preview_url}"', panel)

        sp_imgs = self.client.get(reverse("species_images"), {"species_id": "SPD-1"}).json()["images"]
        self.assertEqual(len(sp_imgs), 3)
        for img in sp_imgs:
            self.assertIn("/card/", img["full_url"])

        # Standalone species lead photo remains 720px preview_url
        photos, _ = knowledge.images("SPD-1")
        self.assertEqual(photos[0]["full"], self.lead_asset.preview_url)
        self.assertIn("/preview/", photos[0]["full"])

    def test_cold_cache_miss_triggers_schedule_warm_only_when_background_enabled(self):
        for label, fn in (
            ("overview", taxonomy_cache.get_overview),
            ("tree", taxonomy_cache.get_tree_payload),
            ("search", taxonomy_cache.get_search_index),
        ):
            with self.subTest(loader=label):
                cache.clear()
                taxonomy_cache.clear_local_cache()
                with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=False):
                    with mock.patch.object(tasks.warm_taxonomy_browser_cache_task, "apply_async") as mock_async:
                        with self.captureOnCommitCallbacks(execute=True):
                            fn()
                        mock_async.assert_not_called()

                cache.clear()
                taxonomy_cache.clear_local_cache()
                with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True):
                    with mock.patch.object(tasks.warm_taxonomy_browser_cache_task, "apply_async") as mock_async:
                        with self.captureOnCommitCallbacks(execute=True):
                            fn()
                        self.assertEqual(mock_async.call_count, 1)

                        # Warm hit does NOT re-trigger schedule_warm even if debounce key expires
                        cache.delete(taxonomy_cache.WARM_DEBOUNCE_KEY)
                        with self.captureOnCommitCallbacks(execute=True):
                            fn()
                        self.assertEqual(mock_async.call_count, 1)

        # warm_all() itself does not recursively schedule another warm
        cache.clear()
        taxonomy_cache.clear_local_cache()
        with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True):
            with mock.patch.object(tasks.warm_taxonomy_browser_cache_task, "apply_async") as mock_async:
                with self.captureOnCommitCallbacks(execute=True):
                    taxonomy_cache.warm_all()
                mock_async.assert_not_called()

    def test_warm_taxonomy_previews_builds_files_upgrades_cached_urls_and_is_idempotent(self):
        self.client.force_login(self.user)
        # Prime Redis caches BEFORE previews exist on disk -> cached URLs use /images/<id>/card/
        taxonomy_cache.warm_all()
        before_ov = self.client.get(reverse("taxonomy_overview")).json()["subfamilies"]
        self.assertIn("/images/", before_ov[0]["full"])
        before_imgs = self.client.get(reverse("species_images"), {"species_id": "SPD-1"}).json()["images"]
        self.assertIn("/images/", before_imgs[0]["full_url"])

        # Add one asset with a missing original file to verify graceful warning + continuation
        broken_asset = make_image(
            thumb_small="",
            image_file="originals/de/ad/missing.jpg",
            image_sha256="f" * 64,
        )
        make_beetle(image=broken_asset, taxon=self.sp2, bbox="unvalidated", aspect="label")

        # Run warmer with max_species_thumbs=2 (covers sp1 lead + 2nd, sp2 lead + broken; skips sp1 3rd)
        before_media_ver = taxonomy_cache.get_media_version()
        with self.assertLogs("beetlesgallery.beetles_app.image_previews", "WARNING"):
            summary = taxonomy_cache.warm_taxonomy_previews(max_species_thumbs=2)

        # Built 320px card previews for lead_asset, second_asset, sp2_asset (3) + 720px lead for lead_asset & sp2_asset (2)
        self.assertEqual(summary["built_card"], 3)
        self.assertEqual(summary["built_lead"], 2)
        self.assertEqual(summary["built"], 5)
        self.assertEqual(summary["failed"], 1)

        # Verify expected files on disk (and third_asset excluded by max_species_thumbs=2)
        self.assertTrue(image_previews.preview_path(self.lead_asset, image_previews.CARD_PREVIEW_MAX_SIDE).is_file())
        self.assertTrue(image_previews.preview_path(self.lead_asset, image_previews.PREVIEW_MAX_SIDE).is_file())
        self.assertTrue(image_previews.preview_path(self.second_asset, image_previews.CARD_PREVIEW_MAX_SIDE).is_file())
        self.assertFalse(image_previews.preview_path(self.second_asset, image_previews.PREVIEW_MAX_SIDE).is_file())
        self.assertFalse(image_previews.preview_path(self.third_asset, image_previews.CARD_PREVIEW_MAX_SIDE).is_file())
        self.assertTrue(image_previews.preview_path(self.sp2_asset, image_previews.CARD_PREVIEW_MAX_SIDE).is_file())
        self.assertTrue(image_previews.preview_path(self.sp2_asset, image_previews.PREVIEW_MAX_SIDE).is_file())

        # media_ver bumped and cached overview, group panels, and species images now serve direct /media/previews/...!
        after_media_ver = taxonomy_cache.get_media_version()
        self.assertNotEqual(before_media_ver, after_media_ver)

        after_ov = self.client.get(reverse("taxonomy_overview")).json()["subfamilies"]
        speedinae = next(sf for sf in after_ov if sf["name"] == "Speedinae")
        self.assertTrue(speedinae["full"].startswith("/media/previews/"))
        self.assertIn("_320_v", speedinae["full"])

        after_panel = self.client.get(reverse("group_page", args=["genus", "Speedus"]), {"panel": "1"}).content.decode()
        self.assertIn(f'data-full-src="{self.lead_asset.card_preview_url}"', after_panel)
        self.assertIn("/media/previews/", after_panel)

        after_imgs = self.client.get(reverse("species_images"), {"species_id": "SPD-1"}).json()["images"]
        self.assertTrue(after_imgs[0]["full_url"].startswith("/media/previews/"))
        self.assertTrue(after_imgs[1]["full_url"].startswith("/media/previews/"))
        self.assertIn("/images/", after_imgs[2]["full_url"])

        # Remove broken asset and run warmer again -> 100% cache hit on disk, 0 built, media_ver unchanged
        broken_asset.delete()
        ver_before_second_run = taxonomy_cache.get_media_version()
        with mock.patch.object(image_previews, "ensure_preview", side_effect=AssertionError("should skip")):
            second_run = taxonomy_cache.warm_taxonomy_previews(max_species_thumbs=2)
        self.assertEqual(second_run["built"], 0)
        self.assertEqual(second_run["skipped"], 3)
        self.assertEqual(taxonomy_cache.get_media_version(), ver_before_second_run)

    def test_warm_taxonomy_previews_respects_limit_parameter(self):
        summary = taxonomy_cache.warm_taxonomy_previews(max_species_thumbs=12, limit=1)
        # Only 1 missing asset processed (builds both 720px lead and 320px card for that top asset)
        self.assertEqual(summary["built_card"], 1)
        self.assertEqual(summary["built_lead"], 1)

    def test_celery_tasks_routing_debounce_and_cli_flags(self):
        from beetlesgallery.celery import app

        self.assertEqual(
            app.amqp.router.route({}, tasks.warm_taxonomy_previews_task.name)["queue"].name,
            "heavy",
        )

        # warm_taxonomy_browser_cache_task queues warm_taxonomy_previews_task (debounced) when enabled
        with override_settings(GAME_RECOMPUTE_IN_BACKGROUND=True):
            cache.delete(taxonomy_cache.WARM_PREVIEWS_DEBOUNCE_KEY)
            with mock.patch.object(tasks.warm_taxonomy_previews_task, "apply_async") as mock_prev:
                with self.captureOnCommitCallbacks(execute=True):
                    tasks.warm_taxonomy_browser_cache_task()
                    # Second call inside debounce window does not double-queue
                    tasks.warm_taxonomy_browser_cache_task()
                self.assertEqual(mock_prev.call_count, 1)

            # include_previews=False skips queueing preview task
            cache.delete(taxonomy_cache.WARM_PREVIEWS_DEBOUNCE_KEY)
            with mock.patch.object(tasks.warm_taxonomy_previews_task, "apply_async") as mock_prev:
                with self.captureOnCommitCallbacks(execute=True):
                    tasks.warm_taxonomy_browser_cache_task(include_previews=False)
                mock_prev.assert_not_called()

        # Management command --async queues warm_taxonomy_browser_cache_task.delay() and returns immediately
        out_async = StringIO()
        with mock.patch.object(tasks.warm_taxonomy_browser_cache_task, "delay") as mock_delay, mock.patch.object(
            taxonomy_cache, "warm_all", side_effect=AssertionError("should not run synchronously")
        ):
            call_command("warm_taxonomy_cache", "--async", stdout=out_async)
        mock_delay.assert_called_once_with()
        self.assertIn("Queued Taxonomy Browser cache warm task.", out_async.getvalue())

        # Management command --previews runs warm_all and warm_taxonomy_previews synchronously
        out_prev = StringIO()
        call_command("warm_taxonomy_cache", "--previews", stdout=out_prev)
        output = out_prev.getvalue()
        self.assertIn("Warmed taxonomy cache:", output)
        self.assertIn("Warmed taxonomy previews:", output)
        self.assertTrue(image_previews.preview_path(self.lead_asset, image_previews.CARD_PREVIEW_MAX_SIDE).is_file())


class DeployTaxonomyWarmHookTests(SimpleTestCase):
    def test_staging_and_production_deploy_scripts_trigger_non_blocking_async_warm(self):
        base = settings.BASE_DIR
        cmd = "pixi run python manage.py warm_taxonomy_cache --async || true"

        for rel in ("scripts/staging_deploy.sh", "scripts/staging_refresh.sh"):
            text = (base / rel).read_text(encoding="utf-8")
            self.assertIn(f"$STAGING exec -T web {cmd}", text, rel)
            self.assertLess(text.index("$STAGING up -d --no-deps web worker"), text.index(cmd), rel)

        deploy = (base / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn(f"docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T web {cmd}", deploy)
        self.assertLess(
            deploy.index('echo "Deployed $RELEASE_TAG: the site answers 200"'),
            deploy.index(cmd),
        )
