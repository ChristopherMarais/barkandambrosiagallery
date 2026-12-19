"""
Web-sized image previews (~720px WebP), quality tiers across browsers/Multi-validate,
and anti-scraping access gating on /media/originals/ and /media/display/.
"""
import io
import json
import shutil
import tempfile
import uuid
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import (
    access_switches,
    areas,
    game_answer_review,
    game_checked,
    game_feedback,
    game_views,
    image_previews,
    knowledge,
    storage_cleanup,
)
from beetlesgallery.beetles_app.models import (
    AccessDefault,
    AreaGrant,
    GameAnswer,
    GameRound,
    RetroCredit,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import CLASSIFIER_GALLERY_EXAMPLES
from beetlesgallery.cache_policy import MEDIA_IMAGE_CACHE, MEDIA_PRIVATE_IMAGE_CACHE

User = get_user_model()


def _make_image_bytes(width, height, *, mode="RGB", color=(120, 80, 40), fmt="JPEG", exif_orientation=None):
    buf = io.BytesIO()
    if mode == "I;16":
        im = Image.new("I;16", (width, height), 32000)
        im.save(buf, format="PNG")
    elif mode == "RGBA":
        im = Image.new("RGBA", (width, height), (120, 80, 40, 128))
        im.save(buf, format="PNG")
    elif mode == "P":
        im = Image.new("P", (width, height), 1)
        im.save(buf, format="PNG", transparency=0)
    else:
        im = Image.new(mode, (width, height), color)
        if exif_orientation:
            exif = im.getexif()
            exif[0x0112] = exif_orientation
            im.save(buf, format=fmt, exif=exif.tobytes())
        else:
            im.save(buf, format=fmt)
    return buf.getvalue()


class MediaTempMixin:
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        cache.clear()

    def write_media(self, rel_path, content):
        full = Path(self.media) / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(content)
        return full

    def make_real_asset(self, size=(2000, 1000), *, sha=None, thumb=True, mode="RGB", fmt="JPEG", exif=None):
        sha = sha if sha is not None else (uuid.uuid4().hex * 2)
        ext = "png" if (fmt == "PNG" or mode in ("RGBA", "P", "I;16")) else "jpg"
        shard = f"{sha[:2]}/{sha[2:4]}" if len(sha) >= 4 else "aa/bb"
        orig_rel = f"originals/{shard}/{sha or uuid.uuid4().hex}.{ext}"
        self.write_media(orig_rel, _make_image_bytes(*size, mode=mode, fmt=fmt, exif_orientation=exif))
        thumb_rel = ""
        if thumb:
            thumb_rel = f"thumbnails/{shard}/{sha or uuid.uuid4().hex}_96.webp"
            self.write_media(thumb_rel, _make_image_bytes(96, 48, fmt="JPEG"))
        return make_image(
            image_file=orig_rel,
            thumb_small=thumb_rel,
            image_sha256=sha or None,
            image_width=size[0],
            image_height=size[1],
        )


class ImagePreviewGenerationTests(MediaTempMixin, PageBehaviourCase):
    def test_ensure_preview_downscales_preserves_aspect_caches_and_leaves_no_temp_files(self):
        asset = self.make_real_asset((2000, 1000))
        path, content_type = image_previews.ensure_preview(asset)
        self.assertIsNotNone(path)
        self.assertTrue(path.exists())
        self.assertEqual(content_type, image_previews.file_format()[2])
        self.assertTrue(str(path).startswith(str(Path(self.media) / "previews")))

        with Image.open(path) as im:
            self.assertEqual(im.size, (720, 360))
            self.assertEqual(im.format, image_previews.file_format()[0])

        # Second call returns cached file immediately without re-rendering
        with mock.patch.object(image_previews, "render_preview") as render:
            cached_path, cached_type = image_previews.ensure_preview(asset)
        render.assert_not_called()
        self.assertEqual((cached_path, cached_type), (path, content_type))
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_does_not_upscale_small_images_and_applies_exif_orientation(self):
        small = self.make_real_asset((400, 300))
        path, _ = image_previews.ensure_preview(small)
        with Image.open(path) as im:
            self.assertEqual(im.size, (400, 300))

        turned = self.make_real_asset((2000, 1000), exif=6)
        turned_path, _ = image_previews.ensure_preview(turned)
        with Image.open(turned_path) as im:
            self.assertEqual(im.size, (360, 720))

    def test_handles_rgba_palette_16bit_and_jpeg_fallback(self):
        for mode in ("RGBA", "P", "I;16"):
            with self.subTest(mode=mode):
                asset = self.make_real_asset((1200, 900), mode=mode, fmt="PNG")
                path, _ = image_previews.ensure_preview(asset)
                self.assertIsNotNone(path)
                with Image.open(path) as im:
                    self.assertEqual(im.size, (720, 540))

        jpeg_asset = self.make_real_asset((1440, 720))
        with mock.patch.object(image_previews, "_webp", return_value=False):
            path, ctype = image_previews.ensure_preview(jpeg_asset)
            self.assertEqual(ctype, "image/jpeg")
            self.assertTrue(path.name.endswith(".jpg"))
            with Image.open(path) as im:
                self.assertEqual(im.format, "JPEG")
                self.assertEqual(im.size, (720, 360))

    def test_empty_or_non_hex_sha_falls_back_cleanly_and_traversal_is_rejected(self):
        asset = self.make_real_asset((1000, 500), sha="")
        path, _ = image_previews.ensure_preview(asset)
        self.assertIsNotNone(path)
        self.assertTrue(str(path).startswith(str(Path(self.media) / "previews")))

        # Traversal in preview_name is strictly rejected
        with mock.patch.object(image_previews, "preview_name", return_value="previews/../originals/secret.webp"):
            self.assertIsNone(image_previews.preview_path(asset))
            self.assertEqual(image_previews.ensure_preview(asset), (None, None))

        # previews/ is never deletable by nightly storage cleanup
        with self.assertRaises(ValueError):
            storage_cleanup.delete_path("previews/ab/cd/x_720_v1.webp", storage_cleanup.Freed(), dry_run=True)

    def test_corrupt_or_missing_source_logs_warning_and_returns_none(self):
        asset = self.make_real_asset((800, 600))
        (Path(self.media) / asset.image_file.name).write_bytes(b"not-an-image")
        with self.assertLogs("beetlesgallery.beetles_app.image_previews", "WARNING"):
            self.assertEqual(image_previews.ensure_preview(asset), (None, None))


class PreviewEndpointAndMediaGatingTests(MediaTempMixin, PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.asset = self.make_real_asset((2000, 1000))
        self.display_rel = self.asset.path_for_display(self.asset.image_sha256)
        self.write_media(self.display_rel, _make_image_bytes(1800, 900))

    def test_preview_endpoint_serves_anonymously_with_public_year_cache(self):
        self.client.logout()
        res = self.client.get(self.asset.preview_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], image_previews.file_format()[2])
        self.assertEqual(res["Cache-Control"], MEDIA_IMAGE_CACHE)
        body = b"".join(res.streaming_content)
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.size, (720, 360))

        # POST is not allowed; deleted/missing assets return 404
        self.assertEqual(self.client.post(reverse("image_preview", args=[self.asset.id])).status_code, 405)
        self.assertEqual(self.client.get(reverse("image_preview", args=[uuid.uuid4()])).status_code, 404)

        self.asset.delete()
        self.assertEqual(self.client.get(reverse("image_preview", args=[self.asset.id])).status_code, 404)

    def test_preview_endpoint_falls_back_to_thumbnail_when_source_file_missing(self):
        asset = self.make_real_asset((1200, 600), thumb=True)
        (Path(self.media) / asset.image_file.name).unlink()
        with self.assertLogs("beetlesgallery.beetles_app.image_previews", "WARNING"):
            res = self.client.get(asset.preview_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Cache-Control"], "public, max-age=300")
        b"".join(res.streaming_content)

    def test_direct_originals_and_display_gating_for_visitors_accounts_and_curators(self):
        orig_url = f"/media/{self.asset.image_file.name}"
        disp_url = f"/media/{self.display_rel}"
        thumb_url = f"/media/{self.asset.thumb_small.name}"

        # 1. Anonymous visitor: 403 + no-store on originals/display, 404 on traversal, 200 + public on thumbnails
        self.client.logout()
        for url in (orig_url, disp_url, f"/media//{self.asset.image_file.name}"):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 403, url)
            self.assertEqual(res["Cache-Control"], "no-store", url)
            self.assertIn("Cookie", res.get("Vary", ""), url)
        traversal_res = self.client.get(f"/media/thumbnails/../{self.asset.image_file.name}")
        self.assertEqual(traversal_res.status_code, 404)

        thumb_res = self.client.get(thumb_url)
        self.assertEqual(thumb_res.status_code, 200)
        self.assertEqual(thumb_res["Cache-Control"], MEDIA_IMAGE_CACHE)
        b"".join(thumb_res.streaming_content)

        # 2. Basic signed-in account (DOWNLOAD default = ACCOUNTS): 200 + private + Vary: Cookie
        self.client.force_login(self.user)
        for url in (orig_url, disp_url):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, url)
            self.assertEqual(res["Cache-Control"], MEDIA_PRIVATE_IMAGE_CACHE, url)
            self.assertIn("Cookie", res.get("Vary", ""), url)
            b"".join(res.streaming_content)

        # 3. Signed-in account with DOWNLOAD revoked -> 403 + no-store
        access_switches.set_person(self.user, {areas.DOWNLOAD: access_switches.TAKEN}, self.superuser, access_switches.ACCOUNT)
        for url in (orig_url, disp_url):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 403, url)
            self.assertEqual(res["Cache-Control"], "no-store", url)

        # 4. DOWNLOAD default set to TICKED -> plain signed-in account gets 403, curator switches keep 200
        AccessDefault.objects.update_or_create(key=areas.DOWNLOAD, defaults={"level": areas.TICKED})
        areas.clear_defaults_cache()
        plain = User.objects.create_user("plain-ticked", password="pw")
        self.client.force_login(plain)
        self.assertEqual(self.client.get(orig_url).status_code, 403)
        self.assertEqual(self.client.get(disp_url).status_code, 403)

        for switch_key in (areas.DOWNLOAD, areas.ANNOTATE, areas.BOXES, areas.BULK_VALIDATE, areas.VALIDATE):
            with self.subTest(switch=switch_key):
                curator = User.objects.create_user(f"cur-{switch_key}", password="pw")
                AreaGrant.objects.create(user=curator, area=switch_key)
                self.client.force_login(curator)
                res = self.client.get(orig_url)
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res["Cache-Control"], MEDIA_PRIVATE_IMAGE_CACHE)
                self.assertIn("Cookie", res.get("Vary", ""))
                b"".join(res.streaming_content)


class QualityTiersAcrossViewsTests(MediaTempMixin, PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(
            valid_species_id="TIER-1",
            scientific_name="Tierus clarus",
            subfamily="Tierinae",
            tribe="Tierini",
            genus="Tierus",
            species="clarus",
        )
        self.asset = self.make_real_asset((1600, 1200), thumb=True)
        self.beetle = make_beetle(image=self.asset, taxon=self.taxon, bbox="unvalidated", aspect="dorsal")

    def test_image_browser_cards_and_gallery_use_progressive_web_previews_never_originals(self):
        self.client.logout()
        shell = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertNotIn("/media/originals/", shell)
        self.assertIn("window.progressiveImages", shell)

        # AJAX results fragment emits progressive preview URLs for both Card View and Gallery View
        ajax = self.client.get(reverse("beetles_image_browser"), HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode()
        self.assertIn(f'src="{self.asset.thumb_small.url}"', ajax)
        self.assertIn(f'data-full-src="{self.asset.preview_url}" data-thumb', ajax)
        self.assertEqual(ajax.count(f'data-full-src="{self.asset.preview_url}" data-thumb'), 2)
        self.assertNotIn("/media/originals/", ajax)

        # Asset without thumb_small falls back directly to preview_url
        no_thumb = self.make_real_asset((1200, 800), thumb=False)
        make_beetle(image=no_thumb, taxon=self.taxon, bbox="validated")
        cache.clear()
        ajax2 = self.client.get(reverse("beetles_image_browser"), HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode()
        self.assertIn(f'src="{no_thumb.preview_url}"', ajax2)
        self.assertNotIn("/media/originals/", ajax2)

    def test_taxonomy_browser_cards_and_species_gallery_use_web_previews_never_originals(self):
        self.client.force_login(self.user)
        browser = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertNotIn("/media/originals/", browser)
        self.assertIn('setAttribute("data-full-src"', browser)

        overview = self.client.get(reverse("taxonomy_overview")).json()["subfamilies"]
        tierinae = next(sf for sf in overview if sf["name"] == "Tierinae")
        self.assertEqual(tierinae["full"], self.asset.card_preview_url)
        self.assertNotIn("/media/originals/", tierinae["full"])

        for rank, name in (("subfamily", "Tierinae"), ("tribe", "Tierini"), ("genus", "Tierus")):
            panel = self.client.get(reverse("group_page", args=[rank, name]), {"panel": "1"}).content.decode()
            self.assertIn(f'data-full-src="{self.asset.card_preview_url}"', panel)
            self.assertNotIn("/media/originals/", panel)

        sp_redirect = self.client.get(reverse("species_page", args=["TIER-1"]))
        self.assertRedirects(
            sp_redirect,
            f"{reverse('taxonomy_browser')}?species=TIER-1",
            fetch_redirect_response=False,
        )

        sp_imgs = self.client.get(reverse("species_images"), {"species_id": "TIER-1"}).json()["images"]
        self.assertEqual(sp_imgs[0]["full_url"], self.asset.card_preview_url)
        self.assertNotIn("originals/", sp_imgs[0]["full_url"])

        photos, _ = knowledge.images("TIER-1")
        self.assertEqual(photos[0]["full"], self.asset.preview_url)

    def test_multi_validate_cards_progressively_upgrade_to_full_display_url(self):
        AccessDefault.objects.update_or_create(key=areas.DOWNLOAD, defaults={"level": areas.TICKED})
        areas.clear_defaults_cache()
        validator = User.objects.create_user("bulk-val-curator", password="pw")
        AreaGrant.objects.create(user=validator, area=areas.BULK_VALIDATE)
        self.client.force_login(validator)

        shell_html = self.client.get(reverse("bulk_validate")).content.decode()
        self.assertIn("js/progressive_image.js", shell_html)
        self.assertIn("window.progressiveImages", shell_html)

        html = self.client.get(reverse("bulk_validate"), {"partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode()
        self.assertIn(f'src="{self.asset.thumb_small.url}"', html)
        self.assertIn(f'data-full-src="{self.asset.display_url}" data-thumb', html)

        # And the BULK_VALIDATE curator can actually load the high-res display_url (200 OK, private)
        res = self.client.get(self.asset.display_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Cache-Control"], MEDIA_PRIVATE_IMAGE_CACHE)
        b"".join(res.streaming_content)

    def test_detail_page_gates_original_photo_and_download_button(self):
        # 1. Signed-in user with DOWNLOAD gets display_url and Download button
        self.client.force_login(self.user)
        with_dl = self.client.get(reverse("beetle_detail", args=[self.beetle.id]))
        self.assertEqual(with_dl.status_code, 200)
        self.assertEqual(with_dl.context["photo_url"], self.asset.display_url)
        self.assertTrue(with_dl.context["can_download_original"])
        body_dl = with_dl.content.decode()
        self.assertIn(f'data-full-src="{self.asset.display_url}"', body_dl)
        self.assertIn(f'href="{self.asset.image_file.url}" download', body_dl)

        # 2. Signed-in user WITHOUT DOWNLOAD gets preview_url only and NO Download button / NO originals/ URL
        access_switches.set_person(self.user, {areas.DOWNLOAD: access_switches.TAKEN}, self.superuser, access_switches.ACCOUNT)
        no_dl = self.client.get(reverse("beetle_detail", args=[self.beetle.id]))
        self.assertEqual(no_dl.status_code, 200)
        self.assertEqual(no_dl.context["photo_url"], self.asset.preview_url)
        self.assertFalse(no_dl.context["can_download_original"])
        body_no_dl = no_dl.content.decode()
        self.assertIn(f'data-full-src="{self.asset.preview_url}"', body_no_dl)
        self.assertIn(f'data-src="{self.asset.preview_url}"', body_no_dl)
        self.assertIn(f'href="{self.asset.preview_url}" id="roi-fullsize"', body_no_dl)
        self.assertNotIn("/media/originals/", body_no_dl)
        self.assertNotIn('data-testid="detail-actions"', body_no_dl)

        # 3. When DOWNLOAD default is TICKED, a plain signed-in user gets preview_url only (and AnonymousUser too)
        AccessDefault.objects.update_or_create(key=areas.DOWNLOAD, defaults={"level": areas.TICKED})
        areas.clear_defaults_cache()
        plain = User.objects.create_user("detail-plain", password="pw")
        self.client.force_login(plain)
        res_plain = self.client.get(reverse("beetle_detail", args=[self.beetle.id]))
        self.assertEqual(res_plain.status_code, 200)
        self.assertEqual(res_plain.context["photo_url"], self.asset.preview_url)
        self.assertFalse(res_plain.context["can_download_original"])
        self.assertNotIn("/media/originals/", res_plain.content.decode())
        self.assertEqual(image_previews.best_url_for(self.beetle, AnonymousUser()), self.asset.preview_url)

    def test_ai_identify_gallery_example_and_preloaded_photo_use_preview_for_visitors(self):
        example_id = uuid.UUID(CLASSIFIER_GALLERY_EXAMPLES[0]["asset"])
        ex_asset = self.make_real_asset((1200, 800))
        ex_asset_id = ex_asset.id
        # Create an asset with the gallery-example UUID
        ex_asset.delete()
        ex_photo = make_image(
            id=example_id,
            image_file=self.asset.image_file.name,
            thumb_small=self.asset.thumb_small.name,
            image_sha256="c" * 64,
            photographer="Test Photog",
        )
        self.client.logout()
        page = self.client.get(reverse("tool_classify"), {"asset": str(self.asset.id)}).content.decode()
        self.assertIn(f'data-src="{ex_photo.preview_url}"', page)
        self.assertNotIn("/media/originals/", page)
        start = page.index('<script id="gallery-photo" type="application/json">') + len('<script id="gallery-photo" type="application/json">')
        payload = json.loads(page[start:page.index("</script>", start)])
        self.assertEqual(payload["url"], self.asset.preview_url)
        self.assertNotEqual(ex_asset_id, example_id)

    def test_game_whole_photo_views_fall_back_to_preview_when_player_lacks_download(self):
        # Revoke DOWNLOAD for player so they would get 403 on originals/
        access_switches.set_person(self.user, {areas.DOWNLOAD: access_switches.TAKEN}, self.superuser, access_switches.ACCOUNT)
        player = User.objects.get(pk=self.user.pk)
        rnd = GameRound.objects.create(
            player=player,
            mode="classify",
            items=[{"a": str(self.beetle.id), "b": None, "check": False, "flip": False}],
        )
        ans = GameAnswer.objects.create(
            round=rnd, player=player, index=0, mode="classify", roi=self.beetle, is_check=False
        )
        RetroCredit.objects.create(
            player=player, answer=ans, validated_name="Tierus clarus", points_before=0.0, points_after=1.0
        )

        imgs = game_views._item_images(rnd, 0)
        self.assertEqual(imgs[0]["url"], self.asset.preview_url)
        self.assertEqual(game_answer_review.photo(self.beetle, user=player)["url"], self.asset.preview_url)
        self.assertEqual(game_checked.items(player)[0]["images"][0]["url"], self.asset.preview_url)
        self.assertEqual(game_feedback.round_feedback(rnd)["items"][0]["sides"][0]["url"], self.asset.preview_url)

        # Meanwhile a permitted user still gets display_url
        self.assertEqual(game_answer_review.photo(self.beetle, user=self.superuser)["url"], self.asset.display_url)
        self.assertEqual(
            game_feedback.round_feedback(rnd, viewer=self.superuser)["items"][0]["sides"][0]["url"],
            self.asset.display_url,
        )
