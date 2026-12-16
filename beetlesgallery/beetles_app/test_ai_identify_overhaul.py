"""
PR-AI-1: AI Identification section audit overhaul.

Covers:
1. "Model options" disclosure label and terms wording on the IBBI-AI page.
2. Removal of redundant "About <species>" link while preserving ranksPanel taxon links (including one-step detectors).
3. Short lowercase "unrecognised" label across ibbi_models, taxon_links, and tool_classify.html.
4. Taxonomic-distance + confidence-vibrancy bounding box coloring, taxon_links taxonomy payload, and B&W unrecognised boxes.
5. Automatic EXIF metadata extraction (without GPS), multiple-individual detection, verbatim higher-rank labels, and RoiDifficulty upserts on AI uploads.
6. Redesign of /tools/predictions/ matching Images -> Data (action menu + upload & columns modals + AJAX polling).
"""
import datetime
import io
import json
import shutil
import subprocess
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import classify_assist, taxon_links
from beetlesgallery.beetles_app.models import Beetles, ImageAsset, ModelPrediction, RoiDifficulty
from beetlesgallery.beetles_app.test_classify_taxon_links import (
    IPS,
    LinkCase,
    detector_answer,
    pipeline_answer,
    record,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.tools import ibbi_models

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
CLASSIFY_TEMPLATE = (TEMPLATES / "tool_classify.html").read_text(encoding="utf-8")
PREDICTIONS_TEMPLATE = (TEMPLATES / "upload_predictions.html").read_text(encoding="utf-8")


def jpeg_with_exif(size=(600, 400), exif_tags=None, sub_ifd=None):
    image = Image.new("RGB", size, (180, 160, 140))
    exif = Image.Exif()
    for tag, value in (exif_tags or {}).items():
        exif[tag] = value
    if sub_ifd:
        exif[0x8769] = sub_ifd
    buf = io.BytesIO()
    image.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


class ModelOptionsAndLinksTemplateTests(SimpleTestCase):
    def test_options_renamed_to_model_options_and_terms_updated(self):
        self.assertIn("Model options", CLASSIFY_TEMPLATE)
        self.assertIn("under Model options", CLASSIFY_TEMPLATE)
        self.assertNotIn("under Options", CLASSIFY_TEMPLATE)

    def test_redundant_about_taxon_removed_and_one_step_ranks_row_present(self):
        self.assertNotIn("aboutTaxon", CLASSIFY_TEMPLATE)
        self.assertNotIn("renderAbout", CLASSIFY_TEMPLATE)
        self.assertNotIn("about-taxon", CLASSIFY_TEMPLATE)
        self.assertIn("const best = det.best_taxon;", CLASSIFY_TEMPLATE)
        self.assertIn("taxonLink(best.link, 'underline hover:text-black', best.name)", CLASSIFY_TEMPLATE)

    def test_unrecognised_helpers_and_taxonomic_coloring_present(self):
        self.assertIn("function isUnrecognised(det)", CLASSIFY_TEMPLATE)
        self.assertIn("function displayLabel(det)", CLASSIFY_TEMPLATE)
        self.assertIn("function buildTaxonHueTree()", CLASSIFY_TEMPLATE)
        self.assertIn("function getDetectionColor(det", CLASSIFY_TEMPLATE)
        self.assertNotIn("137.508", CLASSIFY_TEMPLATE)
        self.assertIn("rgba(255, 255, 255, 0.9)", CLASSIFY_TEMPLATE)
        self.assertIn("rgba(17, 24, 39, 0.9)", CLASSIFY_TEMPLATE)
        self.assertIn("rgba(0, 0, 0, 0.4)", CLASSIFY_TEMPLATE)
        self.assertIn("function formatPct(p)", CLASSIFY_TEMPLATE)
        self.assertIn("val >= 0.995 && val < 0.9999", CLASSIFY_TEMPLATE)
        self.assertIn("${displayLabel(det)} (${formatPct(confidenceOf(det))})", CLASSIFY_TEMPLATE)
        self.assertIn("${displayLabel(det)} ${formatPct(confidenceOf(det))}", CLASSIFY_TEMPLATE)
        self.assertIn("labelSpan.textContent = displayLabel(det);", CLASSIFY_TEMPLATE)

    def test_exaggerated_vibrancy_tiers_and_smooth_progress_present(self):
        # Exaggerated saturation drop across species -> genus -> tribe -> subfamily
        for snippet in (
            "sat = 72 + conf * 23;",
            "sat = 24 + conf * 14;",
            "sat = 12 + conf * 8;",
            "sat = 6 + conf * 6;",
            "function progressForElapsed(elapsedSeconds)",
            "Math.min(98, 98 * (1 - Math.exp(-t / 18)))",
            "function progressStageForElapsed(elapsedSeconds)",
            "Uploading image...",
            "Detecting beetles...",
            "Classifying species...",
            "Still working — analyzing detections...",
            "@keyframes cls-bar-shimmer",
            "#progressBar.cls-bar-active",
            "prefers-reduced-motion: reduce",
            "progress.setOverride('IBBI-AI is waking up...')",
        ):
            self.assertIn(snippet, CLASSIFY_TEMPLATE, snippet)
        self.assertNotIn("if (w < 90)", CLASSIFY_TEMPLATE)

    def test_js_vibrancy_tiers_format_pct_and_progress_curve_in_node(self):
        node = shutil.which("node")
        if not node:
            return
        # Extract pure helper blocks so they execute cleanly in Node without a browser DOM
        helpers_head = CLASSIFY_TEMPLATE[
            CLASSIFY_TEMPLATE.index("function confidenceOf(det)"):CLASSIFY_TEMPLATE.index("// --- The confidence slider:")
        ]
        color_body = CLASSIFY_TEMPLATE[
            CLASSIFY_TEMPLATE.index("function normTaxon(name)"):CLASSIFY_TEMPLATE.index("function getNaturalCoords(")
        ]
        progress_body = CLASSIFY_TEMPLATE[
            CLASSIFY_TEMPLATE.index("const PROGRESS_STAGES = ["):CLASSIFY_TEMPLATE.index("function animateProgress()")
        ]
        probe = r"""
        const document = { getElementById: () => ({ textContent: JSON.stringify({
            lists: {
                demo: {
                    tree: [{
                        name: 'Scolytinae',
                        children: [{
                            name: 'Ipini',
                            children: [{ name: 'Ips', children: [{ name: 'Ips typographus' }, { name: 'Ips sexdentatus' }] }]
                        }]
                    }]
                }
            }
        }) }) };
        const state = { detections: [] };
        """ + helpers_head + "\n" + color_body + "\n" + progress_body + r"""
        function parseHsl(str) {
            const m = /^hsla\(([0-9.]+), ([0-9.]+)%, ([0-9.]+)%, ([0-9.]+)\)$/.exec(str);
            if (!m) throw new Error('Expected hsla, got: ' + str);
            return { h: +m[1], s: +m[2], l: +m[3], a: +m[4] };
        }
        const mk = (depth, conf) => ({
            depth, confidence: conf, score: 0.9, label: depth === 0 ? 'unrecognised' : 'Ips typographus',
            species: 'Ips typographus',
            levels: {
                subfamily: { taxon: 'Scolytinae', prob: conf, known: depth >= 1 },
                tribe: { taxon: 'Ipini', prob: conf, known: depth >= 2 },
                genus: { taxon: 'Ips', prob: conf, known: depth >= 3 },
                species: { taxon: 'Ips typographus', prob: conf, known: depth >= 4 },
            }
        });
        const out = {
            d4_low: parseHsl(getDetectionColor(mk(4, 0.0))),
            d4_high: parseHsl(getDetectionColor(mk(4, 1.0))),
            d3_low: parseHsl(getDetectionColor(mk(3, 0.0))),
            d3_high: parseHsl(getDetectionColor(mk(3, 1.0))),
            d2_low: parseHsl(getDetectionColor(mk(2, 0.0))),
            d2_high: parseHsl(getDetectionColor(mk(2, 1.0))),
            d1_low: parseHsl(getDetectionColor(mk(1, 0.0))),
            d1_high: parseHsl(getDetectionColor(mk(1, 1.0))),
            d0: getDetectionColor(mk(0, 0.5)),
            pct: {
                p994: formatPct(0.994),
                p995: formatPct(0.995),
                p996: formatPct(0.996),
                p9998: formatPct(0.9998),
                p9999: formatPct(0.9999),
                p100: formatPct(1.0),
            },
            prog: [0, 3, 10, 20, 30, 45, 60, 80, 150].map(t => ({
                t, pct: progressForElapsed(t), stage: progressStageForElapsed(t)
            })),
        };
        process.stdout.write(JSON.stringify(out));
        """
        res = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
        data = json.loads(res.stdout)
        # Depth 4 (Species): S in 72..95, L in 40..46
        self.assertGreaterEqual(data["d4_low"]["s"], 72.0)
        self.assertLessEqual(data["d4_high"]["s"], 95.0)
        self.assertGreaterEqual(data["d4_high"]["l"], 40.0)
        self.assertLessEqual(data["d4_low"]["l"], 46.0)
        # Depth 3 (Genus): S in 24..38, L in 48..53
        self.assertAlmostEqual(data["d3_low"]["s"], 24.0)
        self.assertAlmostEqual(data["d3_high"]["s"], 38.0)
        self.assertAlmostEqual(data["d3_high"]["l"], 48.0)
        self.assertAlmostEqual(data["d3_low"]["l"], 53.0)
        # Depth 2 (Tribe): S in 12..20, L in 50..55
        self.assertAlmostEqual(data["d2_low"]["s"], 12.0)
        self.assertAlmostEqual(data["d2_high"]["s"], 20.0)
        self.assertAlmostEqual(data["d2_high"]["l"], 50.0)
        self.assertAlmostEqual(data["d2_low"]["l"], 55.0)
        # Depth 1 (Subfamily): S in 6..12, L in 52..56 (never 0% neutral grey)
        self.assertAlmostEqual(data["d1_low"]["s"], 6.0)
        self.assertAlmostEqual(data["d1_high"]["s"], 12.0)
        self.assertAlmostEqual(data["d1_high"]["l"], 52.0)
        self.assertAlmostEqual(data["d1_low"]["l"], 56.0)
        # Dramatic non-overlapping drop between species and genus
        self.assertGreater(data["d4_low"]["s"] - data["d3_high"]["s"], 30.0)
        # Unrecognised stays crisp dark neutral
        self.assertEqual(data["d0"], "rgba(17, 24, 39, 1)")
        # formatPct never prints misleading 100% for 0.995..0.9998
        self.assertEqual(data["pct"], {
            "p994": "99%", "p995": ">99%", "p996": ">99%", "p9998": ">99%", "p9999": "100%", "p100": "100%"
        })
        # Smooth monotonic progress curve that moves past 90% and caps at 98%
        pcts = [row["pct"] for row in data["prog"]]
        self.assertEqual(pcts, sorted(pcts))
        self.assertTrue(all(b > a for a, b in zip(pcts, pcts[1:])))
        by_t = {row["t"]: row for row in data["prog"]}
        self.assertAlmostEqual(by_t[10]["pct"], 41.8, delta=0.5)
        self.assertAlmostEqual(by_t[45]["pct"], 90.0, delta=0.5)
        self.assertGreater(by_t[60]["pct"], 93.0)
        self.assertLessEqual(by_t[150]["pct"], 98.0)
        self.assertEqual(by_t[0]["stage"], "Uploading image...")
        self.assertEqual(by_t[3]["stage"], "Detecting beetles...")
        self.assertEqual(by_t[10]["stage"], "Classifying species...")
        self.assertEqual(by_t[30]["stage"], "Still working — analyzing detections...")


class UnrecognisedAndTaxonomyBackendTests(LinkCase):
    def test_from_pipeline_normalises_depth_zero_to_lowercase_unrecognised(self):
        raw = {
            "boxes": [[10, 10, 100, 100]],
            "det_scores": [0.85],
            "classifications": [{
                **record("Scolytinae", "Ipini", "Ips", "Ips_typographus", depth=0),
                "reported": "(not a known bark or ambrosia beetle)",
            }],
        }
        [det] = ibbi_models.from_pipeline(raw)
        self.assertEqual(det["label"], "unrecognised")
        self.assertEqual(det["depth"], 0)

    def test_add_links_normalises_unrecognised_labels_and_keeps_one_query(self):
        unrec_levels = record("Scolytinae", "Ipini", "Ips", "Ips_typographus", depth=0)
        cases = [
            {"box": [1, 2, 3, 4], "score": 0.8, "label": "Unknown (not a known bark or ambrosia beetle)", "depth": 0, "levels": unrec_levels},
            {"box": [1, 2, 3, 4], "score": 0.8, "label": "Unrecognised", "levels": None},
            {"box": [1, 2, 3, 4], "score": 0.8, "label": "UNRECOGNIZED", "levels": None},
            {"box": [1, 2, 3, 4], "score": 0.8, "label": "Not a known beetle", "levels": None},
        ]
        answer = {"status": "success", "detections": cases}
        with self.assertNumQueries(1):
            taxon_links.add_links(answer)
        for det in answer["detections"]:
            self.assertEqual(det["label"], "unrecognised")

    def test_add_links_attaches_taxonomy_for_matched_species_and_strips_untrusted(self):
        answer = detector_answer("Ips_typographus", "Madeupus inventus")
        answer["detections"][0]["taxonomy"] = {"subfamily": "Evil"}
        answer["detections"][1]["taxonomy"] = {"subfamily": "Evil"}
        with self.assertNumQueries(1):
            taxon_links.add_links(answer)
        ours, unknown = answer["detections"]
        self.assertEqual(
            ours["taxonomy"],
            {"subfamily": "Scolytinae", "tribe": "Ipini", "genus": "Ips", "species": "Ips typographus"},
        )
        self.assertNotIn("taxonomy", unknown)

    def test_pipeline_detection_also_receives_verified_taxonomy_in_one_query(self):
        answer = pipeline_answer(IPS)
        with self.assertNumQueries(1):
            taxon_links.add_links(answer)
        self.assertEqual(
            answer["detections"][0]["taxonomy"],
            {"subfamily": "Scolytinae", "tribe": "Ipini", "genus": "Ips", "species": "Ips typographus"},
        )


class AiUploadMetadataTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.affinis = make_taxon(
            valid_species_id="2210",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            scientific_name="Xyleborus affinis",
        )
        self.typo = make_taxon(
            valid_species_id="1733",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
            scientific_name="Ips typographus",
        )

    def test_prepare_submission_extracts_safe_exif_and_never_keeps_gps(self):
        data = jpeg_with_exif(
            exif_tags={
                0x010F: "Canon",
                0x0110: "Canon EOS R5",
                0x013B: "  Jane Entomologist \x00 ",
                0x8298: "CC BY 4.0 Jane Entomologist",
                0x0132: "2023:01:02 09:00:00",
                0x8825: {1: "N", 2: (29.0, 39.0, 7.0)},
            },
            sub_ifd={0x9003: "2024:06:15 14:30:00"},
        )
        prepared = classify_assist.prepare_submission(data)
        self.assertEqual(prepared["exif"]["image_date_taken"], datetime.date(2024, 6, 15))
        self.assertEqual(prepared["exif"]["photographer"], "Jane Entomologist")
        self.assertEqual(prepared["exif"]["photo_usage_statement"], "CC BY 4.0 Jane Entomologist")
        self.assertEqual(prepared["exif"]["camera"], "Canon EOS R5")  # Make not duplicated
        self.assertNotIn("gps", prepared["exif"])
        stored_exif = Image.open(io.BytesIO(prepared["photo"]["files"][prepared["photo"]["original_path"]])).getexif()
        self.assertNotIn(0x8825, stored_exif)

    def test_exif_camera_combines_distinct_make_and_model_and_rejects_bad_dates(self):
        data = jpeg_with_exif(
            exif_tags={0x010F: "Apple", 0x0110: "iPhone 15 Pro", 0x0132: "2099:01:01 00:00:00"},
            sub_ifd={0x9003: "0000:00:00 00:00:00", 0x9004: "1965:03:04 00:00:00"},
        )
        prepared = classify_assist.prepare_submission(data)
        self.assertEqual(prepared["exif"]["camera"], "Apple iPhone 15 Pro")
        self.assertNotIn("image_date_taken", prepared["exif"])

    def test_save_classifier_submission_populates_exif_multiple_flag_notes_and_difficulty(self):
        data = jpeg_with_exif(
            exif_tags={0x010F: "Nikon", 0x0110: "D850", 0x013B: "Dr. Beetle", 0x8298: "CC BY 4.0"},
            sub_ifd={0x9003: "2025:04:20 11:15:00"},
        )
        det1 = {"box": [10, 10, 200, 200], "score": 0.92, "confidence": 0.85, "depth": 4,
                "label": "Xyleborus affinis", "species": "Xyleborus affinis",
                "candidates": [{"name": "Xyleborus affinis", "prob": 0.85}, {"name": "Ips typographus", "prob": 0.1}]}
        det2 = {"box": [300, 100, 500, 350], "score": 0.78, "confidence": 0.72, "depth": 4,
                "label": "Ips typographus", "species": "Ips typographus",
                "candidates": [{"name": "Ips typographus", "prob": 0.72}]}
        weak = {"box": [510, 10, 580, 90], "score": 0.10, "confidence": 0.10, "depth": 4,
                "label": "Ips typographus", "species": "Ips typographus", "candidates": []}
        result = {"status": "success", "model_used": "ibbi_dinov3_400", "detections": [det1, det2, weak], "class_names": []}

        outcome = classify_assist.save_classifier_submission(data, "sample.jpg", result, user=self.user)
        self.assertEqual(outcome, classify_assist.SAVED)
        asset = ImageAsset.objects.get()
        self.assertFalse(asset.is_validated)
        self.assertEqual(asset.image_institution, classify_assist.AI_PAGE_INSTITUTION)
        self.assertEqual(asset.added_by, self.user)
        self.assertTrue(asset.image_has_multiple_individuals)
        self.assertEqual(asset.image_date_taken, datetime.date(2025, 4, 20))
        self.assertEqual(asset.photographer, "Dr. Beetle")
        self.assertEqual(asset.photo_usage_statement, "CC BY 4.0")
        self.assertIn("IBBI-AI · DINOv3 · 400 species", asset.image_notes)
        self.assertIn("Camera: Nikon D850.", asset.image_notes)

        rois = list(Beetles.objects.filter(image_asset=asset).order_by("bbox_x"))
        self.assertEqual(len(rois), 2)
        diff1 = RoiDifficulty.objects.get(roi=rois[0])
        self.assertEqual(diff1.model_difficulty, round(1 - 0.85, 4))
        self.assertEqual(diff1.model_name, "annotator:ibbi_dinov3_400")
        self.assertIsNotNone(diff1.model_updated_at)

    def test_single_beetle_sets_multiple_individuals_false(self):
        data = jpeg_with_exif()
        det = {"box": [10, 10, 200, 200], "score": 0.9, "confidence": 0.9, "depth": 4,
               "label": "Xyleborus affinis", "species": "Xyleborus affinis", "candidates": []}
        weak = {"box": [300, 10, 450, 200], "score": 0.08, "confidence": 0.08, "depth": 4,
                "label": "Ips typographus", "species": "Ips typographus", "candidates": []}
        result = {"status": "success", "model_used": "rtdetrx", "detections": [det, weak], "class_names": []}
        self.assertEqual(classify_assist.save_classifier_submission(data, "one.jpg", result), classify_assist.SAVED)
        self.assertFalse(ImageAsset.objects.get().image_has_multiple_individuals)

    def test_partial_depth_populates_verbatim_while_depth_zero_does_not(self):
        asset = make_image(image_width=600, image_height=400)
        genus_det = {
            "box": [10, 10, 180, 180], "score": 0.9, "confidence": 0.93, "depth": 3,
            "label": "Xyleborus sp. (species undetermined)", "species": "Xyleborus affinis",
            "levels": record("Scolytinae", "Xyleborini", "Xyleborus", "Xyleborus_affinis", depth=3),
            "candidates": [{"name": "Xyleborus affinis", "prob": 0.45}],
        }
        unrec_det = {
            "box": [300, 10, 500, 200], "score": 0.8, "confidence": 0.2, "depth": 0,
            "label": "unrecognised", "species": "Xyleborus affinis",
            "levels": record("Scolytinae", "Xyleborini", "Xyleborus", "Xyleborus_affinis", depth=0),
            "candidates": [{"name": "Xyleborus affinis", "prob": 0.2}],
        }
        classify_assist.add_rois(asset, {"model_used": "ibbi_dinov3_400", "detections": [genus_det, unrec_det]}, self.staff)
        rois = list(Beetles.objects.filter(image_asset=asset).order_by("bbox_x"))
        self.assertEqual(len(rois), 2)
        self.assertIsNone(rois[0].depicts_valid_name_id)
        self.assertEqual(rois[0].depicts_name_verbatim, "Xyleborus sp. (species undetermined)")
        self.assertIsNone(rois[1].depicts_valid_name_id)
        self.assertIsNone(rois[1].depicts_name_verbatim)

    def test_template_roi_keeps_existing_verbatim_and_fills_blank_verbatim(self):
        asset1 = make_image(image_width=600, image_height=400)
        keep_template = make_beetle(image=asset1, depicts_name_verbatim="Existing note")
        asset2 = make_image(image_width=600, image_height=400)
        blank_template = make_beetle(image=asset2)
        partial = {
            "box": [10, 10, 180, 180], "score": 0.9, "confidence": 0.91, "depth": 2,
            "label": "Ipini", "species": "Ips typographus",
            "levels": record("Scolytinae", "Ipini", "Ips", "Ips_typographus", depth=2),
            "candidates": [{"name": "Ips typographus", "prob": 0.5}],
        }
        classify_assist.add_rois(asset1, {"model_used": "ibbi_dinov3_400", "detections": [partial]}, self.staff)
        classify_assist.add_rois(asset2, {"model_used": "ibbi_dinov3_400", "detections": [partial]}, self.staff)
        keep_template.refresh_from_db()
        blank_template.refresh_from_db()
        self.assertEqual(keep_template.depicts_name_verbatim, "Existing note")
        self.assertEqual(blank_template.depicts_name_verbatim, "Ipini")

    def test_roi_difficulty_upsert_preserves_game_difficulty(self):
        asset = make_image(image_width=600, image_height=400)
        roi = make_beetle(image=asset, bbox_x=0.1, bbox_y=0.1, bbox_width=0.3, bbox_height=0.3)
        RoiDifficulty.objects.create(roi=roi, game_difficulty=0.65, game_answers=7)
        det = {"box": [60, 40, 240, 160], "score": 0.9, "confidence": 0.8, "depth": 4,
               "label": "Xyleborus affinis", "species": "Xyleborus affinis",
               "candidates": [{"name": "Xyleborus affinis", "prob": 0.8}]}
        classify_assist.attach_suggestions(asset, {"model_used": "ibbi_dinov3_400", "detections": [det]}, self.staff)
        diff = RoiDifficulty.objects.get(roi=roi)
        self.assertEqual(diff.model_difficulty, 0.2)
        self.assertEqual(diff.model_name, "annotator:ibbi_dinov3_400")
        self.assertEqual((diff.game_difficulty, diff.game_answers), (0.65, 7))


class UploadPredictionsRedesignTests(PageBehaviourCase):
    def test_predictions_page_uses_menu_and_modals_matching_images_data(self):
        self.client.force_login(self.superuser)
        page = self.client.get(reverse("upload_predictions")).content.decode()
        self.assertIn("<title>Model predictions | Bark &amp; Ambrosia Beetle Gallery</title>", page)
        self.assertIn('<h1 class="page-title">Upload predictions</h1>', page)
        for marker in (
            'data-testid="open-upload-predictions"',
            'data-testid="open-prediction-columns"',
            'data-testid="predictions-ajax-result"',
            'id="modal-upload-predictions"',
            'id="modal-prediction-columns"',
            'id="form-upload-predictions"',
            'id="progress-container-predictions"',
            'class="progress-bar',
            'progress-bar-fill',
            "openModal('modal-upload-predictions')",
            "openModal('modal-prediction-columns')",
            "predictions_upload_template.csv",
            "XMLHttpRequest",
            "status_url",
        ):
            self.assertIn(marker, page, marker)

    def test_non_js_post_still_renders_result_and_error_banners(self):
        self.client.force_login(self.superuser)
        taxon = make_taxon(valid_species_id="1733", scientific_name="Ips typographus")
        roi = make_beetle()
        csv_body = f"record_id,valid_species_id,confidence,model_name\n{roi.id},{taxon.valid_species_id},0.9,ibbi\n"
        ok_resp = self.client.post(
            reverse("upload_predictions"),
            {"csv_file": SimpleUploadedFile("preds.csv", csv_body.encode(), content_type="text/csv")},
        )
        self.assertContains(ok_resp, "Saved preds.csv")
        self.assertContains(ok_resp, "1 new")
        self.assertEqual(ModelPrediction.objects.count(), 1)
