"""
Lightweight thumbnails for "Try an example" buttons on /tools/classify/, full-quality
server-side classification for gallery examples without saving, and classification-certainty
sorting of detected-beetle pills.
"""
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import classify_assist, image_previews
from beetlesgallery.beetles_app.models import Beetles, ImageAsset, ModelPrediction, RoiDifficulty
from beetlesgallery.beetles_app.test_classify_assist import DETECTION, ClassifyCase, fake_response
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image
from beetlesgallery.beetles_app.views import CLASSIFIER_EXAMPLES, CLASSIFIER_GALLERY_EXAMPLES
from beetlesgallery.tools import ibbi_models

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
EXAMPLES_DIR = BASE / "static" / "img" / "classifier_examples"
THUMBS_DIR = EXAMPLES_DIR / "thumbs"
TEMPLATE_PATH = BASE / "templates" / "beetles" / "tool_classify.html"


def _make_jpeg_bytes(width, height, color=(120, 80, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _extract_example_buttons(html):
    block_start = html.index('data-testid="classify-examples"')
    block_end = html.index('id="classifyForm"', block_start)
    block = html[block_start:block_end]
    return re.findall(r'<button\b[^>]*class="example-btn[\s\S]*?</button>', block)


def _extract_img_tag(button_html):
    match = re.search(r"<img\b[^>]*>", button_html)
    assert match is not None, f"No <img> tag found in: {button_html}"
    return match.group(0)


class StaticExampleThumbnailTests(PageBehaviourCase):
    def test_every_static_example_has_lightweight_webp_thumbnail(self):
        self.assertTrue(THUMBS_DIR.is_dir(), "Expected static/img/classifier_examples/thumbs/ directory")
        for ex in CLASSIFIER_EXAMPLES:
            full_path = EXAMPLES_DIR / ex["file"]
            thumb_name = f"{os.path.splitext(ex['file'])[0]}.webp"
            thumb_path = THUMBS_DIR / thumb_name
            with self.subTest(example=ex["file"]):
                self.assertTrue(full_path.exists(), f"Missing full example: {full_path}")
                self.assertTrue(thumb_path.exists(), f"Missing thumbnail: {thumb_path}")
                full_size = full_path.stat().st_size
                thumb_size = thumb_path.stat().st_size
                self.assertLess(thumb_size, 15_000)
                self.assertLess(thumb_size, full_size // 5)
                with Image.open(thumb_path) as im:
                    self.assertEqual(im.format, "WEBP")
                    self.assertLessEqual(max(im.size), 160)
                    self.assertGreaterEqual(max(im.size), 64)

    def test_static_example_buttons_render_thumb_img_and_full_data_src(self):
        self.client.logout()
        page = self.client.get(reverse("tool_classify")).content.decode()
        buttons = _extract_example_buttons(page)
        self.assertEqual(len(buttons), len(CLASSIFIER_EXAMPLES))
        for ex, btn in zip(CLASSIFIER_EXAMPLES, buttons):
            stem = os.path.splitext(ex["file"])[0]
            img = _extract_img_tag(btn)
            with self.subTest(example=ex["file"]):
                self.assertIn(f'data-src="/static/img/classifier_examples/{ex["file"]}"', btn)
                self.assertIn(f'src="/static/img/classifier_examples/thumbs/{stem}.webp"', img)
                self.assertIn('width="64" height="64"', img)
                self.assertNotIn("data-example-asset=", btn)
                self.assertNotIn(f'src="/static/img/classifier_examples/{ex["file"]}"', img)

    def test_collectstatic_includes_example_thumbnails(self):
        from django.core.management import call_command

        with tempfile.TemporaryDirectory() as root, override_settings(STATIC_ROOT=root):
            call_command("collectstatic", interactive=False, verbosity=0)
            collected = {p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file()}
        for ex in CLASSIFIER_EXAMPLES:
            stem = os.path.splitext(ex["file"])[0]
            self.assertIn(f"img/classifier_examples/thumbs/{stem}.webp", collected)


class GalleryExampleThumbnailTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        cache.clear()

    def _write_media(self, rel_path, content):
        full = Path(self.media) / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(content)

    def _make_gallery_example(self, index=0, *, with_thumb=True):
        example_id = uuid.UUID(CLASSIFIER_GALLERY_EXAMPLES[index]["asset"])
        sha = f"{index + 1:x}" * 64
        orig_rel = f"originals/{sha[:2]}/{sha[2:4]}/{sha}.jpg"
        self._write_media(orig_rel, _make_jpeg_bytes(2400, 1600, (90, 70, 50)))
        thumb_rel = ""
        if with_thumb:
            thumb_rel = f"thumbnails/{sha[:2]}/{sha[2:4]}/{sha}_96.webp"
            self._write_media(thumb_rel, _make_jpeg_bytes(96, 64, (90, 70, 50)))
        return make_image(
            id=example_id,
            image_file=orig_rel,
            thumb_small=thumb_rel,
            image_sha256=sha,
            image_width=2400,
            image_height=1600,
            photographer="Gallery Example Photographer",
        )

    def test_gallery_example_uses_thumb_small_for_img_and_gates_originals_for_anonymous(self):
        asset = self._make_gallery_example(0, with_thumb=True)
        self.client.logout()
        page = self.client.get(reverse("tool_classify")).content.decode()
        self.assertNotIn("/media/originals/", page)
        self.assertNotIn("/media/display/", page)

        buttons = _extract_example_buttons(page)
        gallery_btn = buttons[-1]
        img = _extract_img_tag(gallery_btn)
        self.assertIn(f'data-example-asset="{asset.id}"', gallery_btn)
        self.assertIn(f'data-src="{asset.preview_url}"', gallery_btn)
        self.assertIn(f'src="{asset.thumb_small.url}"', img)
        self.assertIn('width="64" height="64"', img)

    def test_gallery_example_uses_thumb_small_even_for_users_with_original_access(self):
        asset = self._make_gallery_example(0, with_thumb=True)
        self.client.force_login(self.user)
        page = self.client.get(reverse("tool_classify")).content.decode()
        gallery_btn = _extract_example_buttons(page)[-1]
        img = _extract_img_tag(gallery_btn)
        self.assertIn(f'data-example-asset="{asset.id}"', gallery_btn)
        self.assertIn(f'data-src="{asset.display_url}"', gallery_btn)
        self.assertIn(f'src="{asset.thumb_small.url}"', img)
        self.assertNotIn(f'src="{asset.display_url}"', img)

    def test_gallery_example_without_thumb_small_falls_back_to_preview_url_not_original(self):
        asset = self._make_gallery_example(1, with_thumb=False)
        for login_user in (None, self.user):
            if login_user is None:
                self.client.logout()
            else:
                self.client.force_login(login_user)
            with self.subTest(authenticated=bool(login_user)):
                page = self.client.get(reverse("tool_classify")).content.decode()
                gallery_btn = _extract_example_buttons(page)[-1]
                img = _extract_img_tag(gallery_btn)
                self.assertIn(f'src="{image_previews.preview_url(asset)}"', img)
                self.assertNotIn(f'src="{asset.display_url}"', img)
                if login_user is None:
                    self.assertNotIn("/media/originals/", page)
                    self.assertNotIn("/media/display/", page)


class GalleryExampleClassifyPostTests(ClassifyCase):
    def setUp(self):
        super().setUp()
        self.example_bytes = _make_jpeg_bytes(1600, 1000, (140, 100, 60))
        self.example_id = uuid.UUID(CLASSIFIER_GALLERY_EXAMPLES[0]["asset"])
        sha = "e" * 64
        rel = f"originals/ee/ee/{sha}.jpg"
        full = Path(settings.MEDIA_ROOT) / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(self.example_bytes)
        self.example_asset = make_image(
            id=self.example_id,
            image_file=rel,
            image_sha256=sha,
            image_width=1600,
            image_height=1000,
        )
        # Give the gallery example a boxed ROI so we verify nothing is attached or saved onto it
        self.example_roi = make_beetle(image=self.example_asset)
        Beetles.objects.filter(pk=self.example_roi.pk).update(
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.2, bbox_height=0.4
        )
        cache.clear()

    def test_allowlisted_example_asset_sends_full_original_and_never_saves(self):
        for actor in (None, self.user):
            if actor is None:
                self.client.logout()
            else:
                self.client.force_login(actor)
            cache.clear()
            decoy_upload = SimpleUploadedFile("preview.jpg", b"low-res-preview", content_type="image/jpeg")
            detection_with_roi = {**DETECTION, "roi_id": str(self.example_roi.id)}
            with mock.patch("requests.post", return_value=fake_response([detection_with_roi])) as post:
                response = self.client.post(
                    reverse("tool_classify"),
                    {"example_asset": str(self.example_id), "image": decoy_upload, "architecture": "ibbi_dinov3"},
                )
            with self.subTest(authenticated=bool(actor)):
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(post.call_args.kwargs["files"]["image"][1], self.example_bytes)
                body = response.json()
                self.assertEqual(body["status"], "success")
                self.assertEqual(body["saved"], classify_assist.OPTED_OUT)
                self.assertEqual((body["image_width"], body["image_height"]), (1600, 1000))
                self.assertNotIn("attached", body)
                for det in body["detections"]:
                    self.assertNotIn("roi_id", det)
                self.assertEqual(ModelPrediction.objects.count(), 0)
                self.assertEqual(RoiDifficulty.objects.count(), 0)
                self.assertEqual(ImageAsset.objects.count(), 2)  # self.asset + self.example_asset only
                self.assertEqual(Beetles.objects.count(), 1)
                self.assertIsNone(cache.get("classifier-saves:127.0.0.1"))
                self.assertIsNone(cache.get(f"classifier-saves:{self.user.pk}"))

    def test_non_allowlisted_or_invalid_example_asset_is_rejected_without_calling_modal(self):
        self.client.logout()
        decoy = SimpleUploadedFile("a.jpg", b"bytes", content_type="image/jpeg")
        for bad_value in (str(self.asset.id), str(uuid.uuid4()), "not-a-uuid"):
            with self.subTest(bad_value=bad_value):
                with mock.patch("requests.post") as post:
                    response = self.client.post(
                        reverse("tool_classify"),
                        {"example_asset": bad_value, "image": decoy},
                    )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["status"], "error")
                post.assert_not_called()

    def test_missing_or_deleted_allowlisted_example_asset_returns_404(self):
        self.client.logout()
        missing_id = CLASSIFIER_GALLERY_EXAMPLES[1]["asset"]
        ImageAsset.objects.filter(pk=self.example_id).update(is_deleted=True)
        for example_id in (missing_id, str(self.example_id)):
            with self.subTest(example_id=example_id):
                with mock.patch("requests.post") as post:
                    response = self.client.post(reverse("tool_classify"), {"example_asset": example_id})
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()["status"], "error")
                post.assert_not_called()


class ClassifyTemplateAndSortingTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = TEMPLATE_PATH.read_text(encoding="utf-8")

    def test_example_click_handler_fetches_data_src_tracks_example_asset_and_clears_on_crop(self):
        self.assertIn("const exampleAsset = btn.dataset.exampleAsset || null;", self.source)
        self.assertIn("fetch(btn.dataset.src)", self.source)
        self.assertNotIn("querySelector('img').src", self.source)
        self.assertNotIn('querySelector("img").src', self.source)
        self.assertIn("state.exampleAssetId = (options && options.exampleAsset) || null;", self.source)
        self.assertIn("state.exampleAssetId = null;   // a manual crop uploads the cropped part", self.source)
        self.assertIn("state.exampleAssetId = state.fullExampleAssetId;", self.source)
        self.assertIn("formData.set('example_asset', state.exampleAssetId);", self.source)
        self.assertIn("scaledDetections.sort(compareDetections);", self.source)
        self.assertNotIn("sort((a, b) => boxScore(b) - boxScore(a))", self.source)

    def test_compare_detections_orders_by_taxonomic_depth_then_confidence_then_box_score(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available in this environment")

        helpers_head = self.source[
            self.source.index("function confidenceOf(det)"):self.source.index("const threshold = () =>")
        ]
        sorting_block = self.source[
            self.source.index("function isUnrecognised(det)"):self.source.index("function hashUnit(str)")
        ]
        probe = (
            helpers_head
            + "\n"
            + sorting_block
            + r"""
        const samples = [
            { id: 'unrec_high_box', label: 'unrecognised', depth: 0, confidence: 0.99, score: 0.99 },
            { id: 'unrec_legacy', label: 'Unknown (not a known bark or ambrosia beetle)', confidence: 0.95, score: 0.98 },
            { id: 'subfamily', label: 'Scolytinae (tribe undetermined)', depth: 1, confidence: 0.90, score: 0.95 },
            { id: 'tribe', label: 'Ipini (genus undetermined)', depth: 2, confidence: 0.85, score: 0.92 },
            { id: 'genus_low', label: 'Ips sp. (species undetermined)', depth: 3, confidence: 0.62, score: 0.96 },
            { id: 'genus_high', label: 'Xyleborus sp. (species undetermined)', depth: 3, confidence: 0.88, score: 0.55 },
            { id: 'species_low_conf_high_box', label: 'Ips typographus', depth: 4, confidence: 0.65, score: 0.99 },
            { id: 'species_high_conf_low_box', label: 'Xyleborus affinis', depth: 4, confidence: 0.94, score: 0.45 },
            { id: 'species_tie_low_box', label: 'Ips sexdentatus', depth: 4, confidence: 0.80, score: 0.50 },
            { id: 'species_tie_high_box', label: 'Ips calligraphus', depth: 4, confidence: 0.80, score: 0.91 },
            { id: 'onestep_missing_depth', label: 'Monarthrum nudum', confidence: 0.97, score: 0.70 },
            { id: 'onestep_null_depth', label: 'Phloeosinus deleoni', depth: null, confidence: 0.92, score: 0.60 },
        ];
        const ordered = samples.slice().sort(compareDetections).map(d => d.id);
        process.stdout.write(JSON.stringify({
            ordered,
            depths: Object.fromEntries(samples.map(d => [d.id, classificationDepth(d)])),
        }));
        """
        )
        res = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
        out = json.loads(res.stdout)

        self.assertEqual(out["depths"]["onestep_missing_depth"], 4)
        self.assertEqual(out["depths"]["onestep_null_depth"], 4)
        self.assertEqual(out["depths"]["unrec_high_box"], 0)
        self.assertEqual(out["depths"]["unrec_legacy"], 0)
        self.assertEqual(
            out["ordered"],
            [
                "onestep_missing_depth",
                "species_high_conf_low_box",
                "onestep_null_depth",
                "species_tie_high_box",
                "species_tie_low_box",
                "species_low_conf_high_box",
                "genus_high",
                "genus_low",
                "tribe",
                "subfamily",
                "unrec_high_box",
                "unrec_legacy",
            ],
        )


class ClassifyBenchmarkLinkAndInfoModalTests(PageBehaviourCase):
    def test_compare_models_points_to_ibbi_benchmark_while_about_keeps_docs_url(self):
        self.client.logout()
        page = self.client.get(reverse("tool_classify")).content.decode()
        self.assertEqual(ibbi_models.IBBI_BENCHMARK_URL, "https://gcmarais.com/IBBI/benchmark/")
        self.assertEqual(ibbi_models.IBBI_DOCS_URL, "https://gcmarais.com/IBBI/")

        marker = page.index('data-testid="ibbi-link"')
        tag_start = page.rfind("<a", 0, marker)
        link = page[tag_start:page.index("</a>", marker) + 4]
        self.assertIn(f'href="{ibbi_models.IBBI_BENCHMARK_URL}"', link)
        self.assertIn("Compare models", link)

        dlg_start = page.index('<dialog id="classify-info-dialog"')
        dlg = page[dlg_start:page.index("</dialog>", dlg_start) + len("</dialog>")]
        about_start = dlg.index('data-testid="ibbi-about"')
        about = dlg[about_start:dlg.index("</div>", about_start)]
        self.assertIn(f'href="{ibbi_models.IBBI_DOCS_URL}"', about)
        self.assertIn("https://joss.theoj.org/papers/10.21105/joss.08796", about)
        self.assertIn("https://github.com/ChristopherMarais/IBBI", about)

    def test_classify_info_dialog_explains_confidence_vs_uncertain_species_without_dashes(self):
        self.client.logout()
        page = self.client.get(reverse("tool_classify")).content.decode()
        dlg_start = page.index('<dialog id="classify-info-dialog"')
        dlg = page[dlg_start:page.index("</dialog>", dlg_start) + len("</dialog>")]

        self.assertIn("Confidence and uncertain species (?)", dlg)
        self.assertIn("deepest taxonomic rank it trusts", dlg)
        self.assertIn("separate familiarity check", dlg)
        self.assertIn(f'href="{ibbi_models.IBBI_BENCHMARK_URL}"', dlg)
        for forbidden in ("\u2014", "\u2013", "&mdash;", "&ndash;", " - "):
            self.assertNotIn(forbidden, dlg)

