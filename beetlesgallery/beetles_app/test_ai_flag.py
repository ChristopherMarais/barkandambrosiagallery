"""
AI page (A3): signed-in users whose photo was kept can flag a wrong box or name into GameReport,
example photos sit outside Options, and detection labels are written as text instead of HTML.
"""
import io
import json
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import classify_assist
from beetlesgallery.beetles_app.models import Beetles, GameReport
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

TEMPLATE = Path(settings.BASE_DIR, "beetlesgallery", "templates", "beetles", "tool_classify.html").read_text(encoding="utf-8")


def jpeg_bytes(color=(120, 90, 60)):
    buf = io.BytesIO()
    Image.new("RGB", (200, 200), color).save(buf, format="JPEG")
    return buf.getvalue()


def fake_answer(species_name="Ips typographus", score=0.9, weak_score=0.1):
    return {
        "status": "success",
        "model_used": "dinov3",
        "class_names": [species_name],
        "detections": [
            {"box": [20, 20, 120, 120], "score": score, "confidence": 0.88,
             "label": species_name, "species": species_name, "depth": 4,
             "candidates": [{"name": species_name, "prob": 0.88}]},
            {"box": [130, 130, 190, 190], "score": weak_score, "confidence": 0.12,
             "label": species_name, "species": species_name, "depth": 4,
             "candidates": [{"name": species_name, "prob": 0.12}]},
        ],
    }


class AiPageFlagBackendTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(valid_species_id="1733", scientific_name="Ips typographus",
                                subfamily="Scolytinae", tribe="Ipini", genus="Ips", species="typographus")

    def post_upload(self, keep_image=None, color=(120, 90, 60)):
        data = {"architecture": "dinov3", "image": SimpleUploadedFile("beetle.jpg", jpeg_bytes(color), content_type="image/jpeg")}
        if keep_image is not None:
            data["keep_image"] = keep_image
        with mock.patch.object(classify_assist, "call_classifier", return_value=fake_answer()):
            return self.client.post(reverse("tool_classify"), data, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def test_signed_in_kept_photo_returns_roi_id_for_kept_boxes_and_flags_to_game_report(self):
        self.client.force_login(self.user)
        res = self.post_upload()
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["saved"], classify_assist.SAVED)
        kept_det, weak_det = body["detections"]
        self.assertIn("roi_id", kept_det)
        self.assertNotIn("roi_id", weak_det)
        roi = Beetles.objects.get(pk=kept_det["roi_id"])

        flag = self.client.post(
            reverse("report_roi", args=[roi.id]),
            json.dumps({"reason": "wrong_label", "note": "Actually Ips sexdentatus"}),
            content_type="application/json",
        )
        self.assertEqual(flag.status_code, 200)
        self.assertFalse(flag.json()["already"])
        report = GameReport.objects.get(roi=roi)
        self.assertEqual((report.reporter, report.reason, report.note),
                         (self.user, "wrong_label", "Actually Ips sexdentatus"))

        again = self.client.post(
            reverse("report_roi", args=[roi.id]),
            json.dumps({"reason": "bad_box", "note": ""}),
            content_type="application/json",
        )
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.json()["already"])

    def test_opted_out_photo_gets_no_roi_id(self):
        self.client.force_login(self.user)
        res = self.post_upload(keep_image="0")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["saved"], classify_assist.OPTED_OUT)
        for det in body["detections"]:
            self.assertNotIn("roi_id", det)

    def test_signed_out_visitor_never_gets_roi_id_or_flag_ui(self):
        page = self.client.get(reverse("tool_classify")).content.decode()
        self.assertNotIn('data-testid="ai-flag"', page)
        res = self.post_upload(color=(40, 80, 120))
        self.assertEqual(res.status_code, 200)
        for det in res.json()["detections"]:
            self.assertNotIn("roi_id", det)

    def test_signed_in_gallery_photo_gets_roi_id_for_matched_box(self):
        image = make_image(image_width=200, image_height=200)
        image.image_file.save("gallery.jpg", ContentFile(jpeg_bytes((10, 20, 30))), save=True)
        roi = make_beetle(image=image, bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5)
        self.client.force_login(self.user)
        with mock.patch.object(classify_assist, "call_classifier", return_value=fake_answer()):
            res = self.client.post(
                reverse("tool_classify"),
                {"architecture": "dinov3", "asset": str(image.id)},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(res.status_code, 200)
        dets = res.json()["detections"]
        self.assertEqual(dets[0].get("roi_id"), str(roi.id))
        self.assertNotIn("roi_id", dets[1])  # non-overlapping corner box does not falsely point to roi

    def test_gallery_photo_links_all_matching_rois_including_partial_iou_and_low_score(self):
        image = make_image(image_width=200, image_height=200)
        image.image_file.save("multi.jpg", ContentFile(jpeg_bytes((15, 25, 35))), save=True)
        roi_exact = make_beetle(image=image, bbox_x=0.05, bbox_y=0.05, bbox_width=0.3, bbox_height=0.3)
        roi_partial = make_beetle(image=image, bbox_x=0.50, bbox_y=0.05, bbox_width=0.35, bbox_height=0.35)
        roi_low = make_beetle(image=image, bbox_x=0.05, bbox_y=0.55, bbox_width=0.35, bbox_height=0.35)
        answer = {
            "status": "success",
            "model_used": "dinov3",
            "class_names": ["Ips typographus"],
            "detections": [
                # Exact match >= KEEP_THRESHOLD
                {"box": [10, 10, 70, 70], "score": 0.92, "confidence": 0.9, "label": "Ips typographus", "depth": 4, "candidates": []},
                # Partial overlap (~0.35 IoU, below SAME_BOX_IOU=0.5 but >= FLAG_MATCH_IOU=0.2)
                {"box": [110, 10, 195, 105], "score": 0.85, "confidence": 0.8, "label": "Ips typographus", "depth": 4, "candidates": []},
                # Low-score detection (< KEEP_THRESHOLD=0.25) overlapping existing ROI
                {"box": [10, 110, 80, 180], "score": 0.12, "confidence": 0.5, "label": "Ips typographus", "depth": 4, "candidates": []},
            ],
        }
        self.client.force_login(self.user)
        with mock.patch.object(classify_assist, "call_classifier", return_value=answer):
            res = self.client.post(
                reverse("tool_classify"),
                {"architecture": "dinov3", "asset": str(image.id)},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(res.status_code, 200)
        dets = res.json()["detections"]
        self.assertEqual(dets[0].get("roi_id"), str(roi_exact.id))
        self.assertEqual(dets[1].get("roi_id"), str(roi_partial.id))
        self.assertEqual(dets[2].get("roi_id"), str(roi_low.id))

    def test_reuploading_existing_gallery_photo_links_existing_rois_for_flagging(self):
        self.client.force_login(self.user)
        raw = jpeg_bytes((77, 88, 99))
        # First upload saves the photo and creates the ROI
        with mock.patch.object(classify_assist, "call_classifier", return_value=fake_answer()):
            first = self.client.post(
                reverse("tool_classify"),
                {"architecture": "dinov3", "image": SimpleUploadedFile("dup.jpg", raw, content_type="image/jpeg")},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(first.status_code, 200)
        saved_roi_id = first.json()["detections"][0]["roi_id"]

        # Second upload is DUPLICATE (already_on_platform) and must still link the existing ROI for flagging
        with mock.patch.object(classify_assist, "call_classifier", return_value=fake_answer()):
            second = self.client.post(
                reverse("tool_classify"),
                {"architecture": "dinov3", "image": SimpleUploadedFile("dup.jpg", raw, content_type="image/jpeg")},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["saved"], classify_assist.DUPLICATE)
        self.assertEqual(second.json()["detections"][0].get("roi_id"), saved_roi_id)


class AiPageTemplateA3Tests(SimpleTestCase):
    def test_detection_tag_writes_label_as_text_not_inner_html(self):
        self.assertNotIn("<span>${det.label}</span>", TEMPLATE)
        self.assertIn("labelSpan.textContent = displayLabel(det);", TEMPLATE)

    def test_flag_controls_are_guarded_by_authentication_and_use_canonical_modal(self):
        self.assertIn('data-testid="ai-flag"', TEMPLATE)
        self.assertIn('data-testid="ai-flag-btn"', TEMPLATE)
        self.assertIn('<span>Flag region of interest (ROI)</span>', TEMPLATE)
        self.assertNotIn('<span>Flag wrong box or name</span>', TEMPLATE)
        self.assertIn('aria-controls="flag-roi-dialog"', TEMPLATE)
        self.assertIn('beetles/includes/flag_roi_modal.html', TEMPLATE)
        self.assertIn('window.FlagRoiModal.open', TEMPLATE)
        self.assertIn('includeWrongName: true', TEMPLATE)

    def test_examples_block_sits_outside_options_disclosure(self):
        self.assertLess(TEMPLATE.index("</details>"), TEMPLATE.index('data-testid="classify-examples"'))
        self.assertLess(TEMPLATE.index('data-testid="classify-examples"'), TEMPLATE.index('id="classifyForm"'))

