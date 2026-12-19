"""
Regression tests for EXIF orientation normalization and bounding-box alignment across:
  * classify_assist (normalize_exif_orientation, upright_image_size, call_classifier, add_rois, attach_suggestions)
  * /tools/classify/ (gallery examples, gallery photos, direct uploads)
  * /api/v1/image-assets/<id>/classify/ (Annotate AI recommendations)
  * modal_ibbi_api.py & ibbi_models.py
  * image_pipeline.ensure_thumbnail()
  * frontend box overlay alignment contracts (tool_classify, detail, bulk_validate, tool_annotate)
"""
import io
import shutil
import tempfile
import uuid
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from PIL import Image, ImageDraw

from beetlesgallery.beetles_app import classify_assist, image_pipeline
from beetlesgallery.beetles_app.models import Beetles, ImageAsset, ModelPrediction
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import CLASSIFIER_GALLERY_EXAMPLES
from beetlesgallery.tools import ibbi_models

ROOT = Path(settings.BASE_DIR) / "beetlesgallery"

# Inverse of PIL's ImageOps.exif_transpose for each EXIF orientation tag (2..8), so saving a
# transposed reference image with exif[0x0112] = tag produces a real camera-rotated JPEG whose
# visual upright appearance matches the reference image.
_INVERSE_EXIF_TRANSPOSE = {
    1: None,
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_90,    # exif_transpose rotates 270° CCW (90° CW)
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_270,   # exif_transpose rotates 90° CCW (270° CW)
}


def make_marker_jpeg(upright_size=(400, 800), orientation=1, marker_box=(40, 40, 120, 120)):
    """
    Create a real JPEG whose *visual upright* appearance has size ``upright_size`` and a bright
    red marker square at ``marker_box`` on a light blue background, physically encoded with EXIF
    ``orientation`` (1..8).
    """
    ref = Image.new("RGB", upright_size, (40, 90, 210))
    draw = ImageDraw.Draw(ref)
    draw.rectangle(marker_box, fill=(235, 30, 30))

    op = _INVERSE_EXIF_TRANSPOSE[orientation]
    stored = ref.transpose(op) if op is not None else ref

    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    buf = io.BytesIO()
    stored.save(buf, format="JPEG", quality=98, exif=exif)
    return buf.getvalue()


def _is_red(rgb):
    r, g, b = rgb[:3]
    return r > 180 and g < 90 and b < 90


def _fake_modal_detecting_red_box(expected_label="Xyleborus_affinis"):
    """
    Simulate an un-transposed Modal service (reads raw PIL pixels WITHOUT exif_transpose)
    and returns the bounding box of the red marker as pixel coordinates in the image it received.
    """
    def _post(url, data=None, files=None, timeout=None):
        _, payload, _ = files["image"]
        with Image.open(io.BytesIO(payload)) as im:
            im = im.convert("RGB")
            w, h = im.size
            px = im.load()
            xs, ys = [], []
            for y in range(0, h, 4):
                for x in range(0, w, 4):
                    if _is_red(px[x, y]):
                        xs.append(x)
                        ys.append(y)
            box = [min(xs), min(ys), max(xs) + 4, max(ys) + 4] if xs else [0, 0, 10, 10]
        resp = mock.Mock(status_code=200)
        resp.json.return_value = {
            "status": "success",
            "model_used": "ibbi_dinov3_400",
            "class_names": ["Xyleborus affinis"],
            "detections": [
                {
                    "box": box,
                    "score": 0.94,
                    "confidence": 0.92,
                    "depth": 4,
                    "label": expected_label,
                    "species": "Xyleborus affinis",
                    "candidates": [{"name": "Xyleborus affinis", "prob": 0.92}],
                    "probs": [0.92],
                }
            ],
        }
        return resp

    return _post


class ExifOrientationHelperTests(SimpleTestCase):
    def test_upright_image_size_accounts_for_all_exif_orientations(self):
        for orientation in range(1, 9):
            raw = make_marker_jpeg(upright_size=(400, 800), orientation=orientation)
            with self.subTest(orientation=orientation):
                self.assertEqual(classify_assist.upright_image_size(raw), (400, 800))

    def test_normalize_exif_orientation_preserves_upright_bytes_verbatim(self):
        raw = make_marker_jpeg(upright_size=(400, 800), orientation=1)
        out_bytes, out_name, out_type, w, h = classify_assist.normalize_exif_orientation(
            raw, "beetle.jpg", "image/jpeg"
        )
        self.assertIs(out_bytes, raw)
        self.assertEqual((out_name, out_type, w, h), ("beetle.jpg", "image/jpeg", 400, 800))

    def test_normalize_exif_orientation_transposes_every_rotated_orientation_to_upright(self):
        for orientation in range(2, 9):
            raw = make_marker_jpeg(upright_size=(400, 800), orientation=orientation, marker_box=(40, 40, 120, 120))
            with self.subTest(orientation=orientation):
                out_bytes, out_name, out_type, w, h = classify_assist.normalize_exif_orientation(
                    raw, "rotated.png", "image/png"
                )
                self.assertEqual((w, h), (400, 800))
                self.assertEqual(out_name, "rotated.jpg")
                self.assertEqual(out_type, "image/jpeg")
                with Image.open(io.BytesIO(out_bytes)) as normalized:
                    self.assertEqual(normalized.size, (400, 800))
                    self.assertNotIn(0x0112, normalized.getexif())
                    # Red marker must now sit physically in the top-left (80, 80), NOT bottom-right/sideways
                    self.assertTrue(_is_red(normalized.getpixel((80, 80))))
                    self.assertFalse(_is_red(normalized.getpixel((320, 720))))


class ClassifierExifNormalizationTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        cache.clear()
        self.affinis = make_taxon(
            valid_species_id="2210", genus="Xyleborus", species="affinis", scientific_name="Xyleborus affinis"
        )
        # Visual upright: 400x800 portrait, red marker at [40, 40, 120, 120] -> fractions (0.1, 0.05, 0.2, 0.1)
        # Physically stored as 800x400 landscape with EXIF Orientation=6 (90° CW).
        self.rotated_jpeg = make_marker_jpeg(upright_size=(400, 800), orientation=6, marker_box=(40, 40, 120, 120))

    def _save_rotated_asset(self, *, asset_id=None, stale_swapped_db_dims=True):
        sha = uuid.uuid4().hex * 2
        rel = f"originals/{sha[:2]}/{sha[2:4]}/{sha}.jpg"
        full = Path(self.media) / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(self.rotated_jpeg)
        kwargs = dict(
            image_file=rel,
            image_sha256=sha,
            image_width=800 if stale_swapped_db_dims else 400,
            image_height=400 if stale_swapped_db_dims else 800,
        )
        if asset_id is not None:
            kwargs["id"] = asset_id
        return make_image(**kwargs)

    def test_gallery_example_with_exif_rotation_and_stale_db_dims_aligns_boxes_upright(self):
        example_id = uuid.UUID(CLASSIFIER_GALLERY_EXAMPLES[0]["asset"])
        self._save_rotated_asset(asset_id=example_id, stale_swapped_db_dims=True)
        self.client.logout()

        with mock.patch("requests.post", side_effect=_fake_modal_detecting_red_box()) as post:
            res = self.client.post(
                reverse("tool_classify"),
                {"example_asset": str(example_id), "architecture": "ibbi_dinov3_400"},
            )

        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual((body["image_width"], body["image_height"]), (400, 800))
        x1, y1, x2, y2 = body["detections"][0]["box"]
        self.assertLess(abs(x1 - 40), 12)
        self.assertLess(abs(y1 - 40), 12)
        self.assertLess(abs(x2 - 120), 12)
        self.assertLess(abs(y2 - 120), 12)
        sent_bytes = post.call_args.kwargs["files"]["image"][1]
        with Image.open(io.BytesIO(sent_bytes)) as sent_im:
            self.assertEqual(sent_im.size, (400, 800))
            self.assertNotIn(0x0112, sent_im.getexif())

    def test_gallery_photo_with_exif_rotation_matches_existing_upright_roi(self):
        asset = self._save_rotated_asset(stale_swapped_db_dims=True)
        roi = make_beetle(image=asset, bbox_x=0.1, bbox_y=0.05, bbox_width=0.2, bbox_height=0.1)
        self.client.force_login(self.staff)

        with mock.patch("requests.post", side_effect=_fake_modal_detecting_red_box()):
            res = self.client.post(
                reverse("tool_classify"),
                {"asset": str(asset.id), "architecture": "ibbi_dinov3_400"},
            )

        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual((body["image_width"], body["image_height"]), (400, 800))
        self.assertEqual(body["saved"], classify_assist.ATTACHED)
        self.assertEqual(body["attached"], 1)
        self.assertTrue(ModelPrediction.objects.filter(roi=roi, valid_species_id="2210").exists())

    def test_direct_rotated_upload_returns_upright_size_and_saves_upright_bbox(self):
        self.client.logout()
        upload = SimpleUploadedFile("phone.jpg", self.rotated_jpeg, content_type="image/jpeg")

        with mock.patch("requests.post", side_effect=_fake_modal_detecting_red_box()):
            res = self.client.post(
                reverse("tool_classify"),
                {"image": upload, "architecture": "ibbi_dinov3_400"},
            )

        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual((body["image_width"], body["image_height"]), (400, 800))
        self.assertEqual(body["saved"], classify_assist.SAVED)

        saved_asset = ImageAsset.objects.get(full_path_at_import__startswith="classifier/")
        self.assertEqual((saved_asset.image_width, saved_asset.image_height), (400, 800))
        roi = Beetles.objects.get(image_asset=saved_asset, bbox_x__isnull=False)
        self.assertAlmostEqual(roi.bbox_x, 0.1, delta=0.03)
        self.assertAlmostEqual(roi.bbox_y, 0.05, delta=0.02)
        self.assertAlmostEqual(roi.bbox_width, 0.2, delta=0.03)
        self.assertAlmostEqual(roi.bbox_height, 0.1, delta=0.02)

    def test_annotate_ai_recommend_on_rotated_asset_saves_upright_roi(self):
        asset = self._save_rotated_asset(stale_swapped_db_dims=True)
        self.client.force_login(self.staff)

        with mock.patch("requests.post", side_effect=_fake_modal_detecting_red_box()):
            res = self.client.post(
                f"/api/v1/image-assets/{asset.id}/classify/",
                {"architecture": "ibbi_dinov3_400"},
                content_type="application/json",
            )

        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["added"], 1)
        roi = Beetles.objects.get(image_asset=asset, bbox_x__isnull=False)
        self.assertAlmostEqual(roi.bbox_x, 0.1, delta=0.03)
        self.assertAlmostEqual(roi.bbox_y, 0.05, delta=0.02)
        self.assertAlmostEqual(roi.bbox_width, 0.2, delta=0.03)
        self.assertAlmostEqual(roi.bbox_height, 0.1, delta=0.02)


class ModalAndImagePipelineExifTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.enterContext(override_settings(MEDIA_ROOT=self.media))

    def test_ibbi_models_response_supports_optional_image_size(self):
        det = ibbi_models.from_detector({"boxes": [[10, 20, 50, 80]], "scores": [0.9], "labels": ["Ips_typographus"]})
        plain = ibbi_models.response("rtdetrx", det)
        self.assertNotIn("image_width", plain)
        sized = ibbi_models.response("rtdetrx", det, image_size=(400, 800))
        self.assertEqual((sized["image_width"], sized["image_height"]), (400, 800))

    def test_modal_service_source_transposes_exif_and_reports_image_size(self):
        source = (ROOT / "tools" / "modal_ibbi_api.py").read_text(encoding="utf-8")
        self.assertIn("from PIL import Image, ImageOps", source)
        self.assertIn("ImageOps.exif_transpose(", source)
        self.assertIn("image_size=img.size", source)

    def test_ensure_thumbnail_transposes_exif_rotated_originals(self):
        rotated = make_marker_jpeg(upright_size=(400, 800), orientation=6, marker_box=(0, 0, 160, 160))
        sha = "a" * 64
        asset = make_image(image_sha256=sha)
        asset.image_file.save(f"originals/aa/aa/{sha}.jpg", ContentFile(rotated), save=True)

        thumb_rel = image_pipeline.ensure_thumbnail(asset, size=96)
        self.assertTrue(thumb_rel)
        with default_storage.open(thumb_rel, "rb") as fh, Image.open(fh) as thumb:
            self.assertEqual(thumb.size, (48, 96))
            self.assertTrue(_is_red(thumb.convert("RGB").getpixel((8, 8))))
            self.assertFalse(_is_red(thumb.convert("RGB").getpixel((40, 88))))


class FrontendBoxAlignmentContractTests(SimpleTestCase):
    def test_tool_classify_guards_canvas_overlay_decode_and_race_conditions(self):
        src = (ROOT / "templates" / "beetles" / "tool_classify.html").read_text(encoding="utf-8")
        for marker in (
            "function getPaintedImageRect()",
            "function syncCanvasOverlay()",
            "await ui.previewImage.decode()",
            "let fileLoadSeq = 0;",
            "const pickSeq = ++fileLoadSeq;",
            "window.addEventListener('resize'",
        ):
            self.assertIn(marker, src, marker)

    def test_detail_and_bulk_validate_and_annotate_sync_decoded_aspect_ratios(self):
        detail = (ROOT / "templates" / "beetles" / "detail.html").read_text(encoding="utf-8")
        self.assertIn("const syncPhotoAspect =", detail)
        self.assertIn("#pv-img { display: block; width: auto; height: auto;", detail)

        bulk = (ROOT / "templates" / "beetles" / "bulk_validate.html").read_text(encoding="utf-8")
        self.assertIn(".bv-img-frame .bv-img", bulk)
        self.assertIn("img.dataset.bvAspectBound", bulk)

        annotate = (ROOT / "templates" / "beetles" / "tool_annotate.html").read_text(encoding="utf-8")
        self.assertIn("imageObj.naturalWidth || imageObj.width", annotate)
        self.assertIn("(w > h) !== (source.naturalWidth > source.naturalHeight)", annotate)

