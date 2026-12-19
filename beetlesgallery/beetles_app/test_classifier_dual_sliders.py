"""
Adaptive Detection & Classification confidence sliders on the IBBI-AI classifier page (/tools/classify/):
- Two-stage pipeline models (DINOv3 400/65, BioCLIP 2) show separate Detection and Classification sliders.
- One-stage detector models (RT-DETR, YOLO12..YOLOv8) collapse to a single Confidence slider and reset Classification to 0.
- The backend attaches model_kind directly in tool_classify so no Modal redeploy is required.
"""
import io
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import classify_assist
from beetlesgallery.beetles_app.test_classify_assist import DETECTION, ClassifyCase
from beetlesgallery.beetles_app.testing import PageBehaviourCase
from beetlesgallery.tools import ibbi_models

TEMPLATE_PATH = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles" / "tool_classify.html"


def _upload():
    buf = io.BytesIO()
    Image.new("RGB", (800, 500), (190, 170, 150)).save(buf, "JPEG")
    return SimpleUploadedFile("beetle.jpg", buf.getvalue(), content_type="image/jpeg")


def _modal_response(detections, *, model_used=None, include_model_used=True):
    payload = {
        "status": "success",
        "detections": detections,
        "class_names": ["Xyleborus affinis", "Ips typographus"],
    }
    if include_model_used:
        payload["model_used"] = model_used
    resp = mock.Mock(status_code=200)
    resp.json.return_value = payload
    return resp


def _pipeline_levels():
    return {
        "subfamily": {"taxon": "Scolytinae", "prob": 0.99, "known": True, "top3": []},
        "tribe": {"taxon": "Xyleborini", "prob": 0.98, "known": True, "top3": []},
        "genus": {"taxon": "Xyleborus", "prob": 0.96, "known": True, "top3": []},
        "species": {"taxon": "Xyleborus affinis", "prob": 0.91, "known": True, "top3": []},
    }


class DualSliderMarkupTests(PageBehaviourCase):
    def page(self):
        self.client.logout()
        return self.client.get(reverse("tool_classify")).content.decode("utf-8")

    def test_get_renders_both_slider_rows_with_classification_initially_hidden(self):
        page = self.page()
        bar_start = page.index('data-testid="confidence-bar"')
        bar_html = page[bar_start:page.index('id="analysisDetails"', bar_start)]

        # Detection / Confidence primary slider row preserves existing IDs and testids
        self.assertIn('<label for="confRange" id="confLabel"', bar_html)
        self.assertIn(">Confidence</label>", bar_html)
        self.assertIn('id="confRange"', bar_html)
        self.assertIn('data-testid="confidence-slider"', bar_html)
        self.assertIn('id="confValue"', bar_html)
        self.assertIn('id="confCount"', bar_html)
        self.assertIn('data-testid="confidence-count"', bar_html)
        self.assertIn('id="keepHint"', bar_html)
        self.assertIn('data-testid="keep-hint"', bar_html)

        # Classification slider row is present, initially hidden, and defaults to 0%
        cls_row_start = bar_html.index('id="clsConfRow"')
        cls_row_tag = bar_html[bar_html.rfind("<", 0, cls_row_start):bar_html.index(">", cls_row_start) + 1]
        self.assertIn("hidden", cls_row_tag)
        self.assertIn('data-testid="classification-confidence-row"', cls_row_tag)
        self.assertIn('<label for="clsConfRange"', bar_html)
        self.assertIn(">Classification confidence</label>", bar_html)
        self.assertIn('id="clsConfRange" min="0" max="0.99" step="0.01" value="0"', bar_html)
        self.assertIn('data-testid="classification-slider"', bar_html)
        self.assertIn('aria-describedby="confCount"', bar_html)
        self.assertIn('id="clsConfValue"', bar_html)
        self.assertIn(">0%</span>", bar_html)

    def test_info_dialog_documents_adaptive_sliders_without_prose_dashes(self):
        page = self.page()
        dlg_start = page.index('<dialog id="classify-info-dialog"')
        dlg = page[dlg_start:page.index("</dialog>", dlg_start) + len("</dialog>")]
        self.assertIn("separate Detection confidence and Classification confidence sliders", dlg)
        self.assertIn("single Confidence slider", dlg)
        for forbidden in ("\u2014", "\u2013", "&mdash;", "&ndash;", " - "):
            self.assertNotIn(forbidden, dlg)


class ModelKindBackendTests(ClassifyCase):
    def setUp(self):
        super().setUp()
        self.client.logout()

    def test_every_registered_model_returns_its_declared_kind(self):
        for key, spec in ibbi_models.MODELS.items():
            levels = _pipeline_levels() if spec["kind"] == "pipeline" else None
            with self.subTest(architecture=key, expected_kind=spec["kind"]):
                resp_obj = _modal_response([{**DETECTION, "levels": levels}], model_used=key)
                with mock.patch("requests.post", return_value=resp_obj):
                    response = self.client.post(
                        reverse("tool_classify"),
                        {"image": _upload(), "architecture": key, "keep_image": "0"},
                    )
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertEqual(body["model_kind"], spec["kind"])
                self.assertEqual(body["keep_threshold"], classify_assist.KEEP_THRESHOLD)

    def test_legacy_detector_aliases_return_model_kind_detector(self):
        for legacy_key in ("rtdetr", "yolov8"):
            with self.subTest(architecture=legacy_key):
                resp_obj = _modal_response([{**DETECTION, "levels": None}], model_used=legacy_key)
                with mock.patch("requests.post", return_value=resp_obj):
                    response = self.client.post(
                        reverse("tool_classify"),
                        {"image": _upload(), "architecture": legacy_key, "keep_image": "0"},
                    )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["model_kind"], "detector")

    def test_missing_model_used_resolves_from_requested_architecture_even_with_zero_detections(self):
        for arch, expected in (("ibbi_dinov3_400", "pipeline"), ("rtdetrx", "detector")):
            with self.subTest(architecture=arch):
                resp_obj = _modal_response([], include_model_used=False)
                with mock.patch("requests.post", return_value=resp_obj):
                    response = self.client.post(
                        reverse("tool_classify"),
                        {"image": _upload(), "architecture": arch, "keep_image": "0"},
                    )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["model_kind"], expected)

    def test_unknown_model_used_falls_back_to_inspecting_detection_levels(self):
        with mock.patch(
            "requests.post",
            return_value=_modal_response([{**DETECTION, "levels": _pipeline_levels()}], model_used="custom-future-v1"),
        ):
            pipe_resp = self.client.post(
                reverse("tool_classify"),
                {"image": _upload(), "architecture": "rtdetrx", "keep_image": "0"},
            )
        self.assertEqual(pipe_resp.json()["model_kind"], "pipeline")

        with mock.patch(
            "requests.post",
            return_value=_modal_response([{**DETECTION, "levels": None}], model_used="custom-future-v1"),
        ):
            det_resp = self.client.post(
                reverse("tool_classify"),
                {"image": _upload(), "architecture": "ibbi_dinov3_400", "keep_image": "0"},
            )
        self.assertEqual(det_resp.json()["model_kind"], "detector")

    def test_gallery_asset_post_also_attaches_model_kind(self):
        for arch, expected in (("ibbi_bioclip2", "pipeline"), ("yolo11x", "detector")):
            with self.subTest(architecture=arch):
                resp_obj = _modal_response([], model_used=arch)
                with mock.patch("requests.post", return_value=resp_obj):
                    response = self.client.post(
                        reverse("tool_classify"),
                        {"asset": str(self.asset.id), "architecture": arch},
                    )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["model_kind"], expected)


class _InlineScriptExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self._in_script = False
        self._buf = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self._in_script = True
            self._buf = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_script:
            self._in_script = False
            self.blocks.append("".join(self._buf))
            self._buf = []

    def handle_data(self, data):
        if self._in_script:
            self._buf.append(data)


class DualSliderJavaScriptTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = TEMPLATE_PATH.read_text(encoding="utf-8")

    def test_extracted_script_blocks_pass_node_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available in this environment")

        parser = _InlineScriptExtractor()
        parser.feed(self.source)
        inline_blocks = [b for b in parser.blocks if b.strip()]
        self.assertGreaterEqual(len(inline_blocks), 1)

        for idx, raw_js in enumerate(inline_blocks):
            sanitized = re.sub(r"\{\{[^}]+\}\}", "0.25", raw_js)
            sanitized = re.sub(r"\{%[^%]+%\}", "/placeholder/", sanitized)
            res = subprocess.run([node, "--check", "-"], input=sanitized, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Script block #{idx} syntax error:\n{res.stderr}")

    def test_pipeline_and_detector_slider_filtering_behaviour_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available in this environment")

        helpers_head = self.source[
            self.source.index("function confidenceOf(det)"):self.source.index("// --- The confidence slider:")
        ]
        slider_block = self.source[
            self.source.index("// --- The confidence slider:"):self.source.index("// A name that is in our species list")
        ]
        unrec_block = self.source[
            self.source.index("function isUnrecognised(det)"):self.source.index("function displayLabel(det)")
        ]

        probe = (
            r"""
        function makeClassList(initial = []) {
            const set = new Set(initial);
            return {
                add: (...cls) => cls.forEach(c => set.add(c)),
                remove: (...cls) => cls.forEach(c => set.delete(c)),
                toggle: (c, force) => {
                    const shouldAdd = force === undefined ? !set.has(c) : Boolean(force);
                    if (shouldAdd) set.add(c); else set.delete(c);
                    return shouldAdd;
                },
                contains: (c) => set.has(c),
                values: () => [...set].sort(),
            };
        }
        function makeEl(initialClasses = [], initialValue = '') {
            const attrs = {};
            const listeners = {};
            return {
                value: String(initialValue),
                textContent: '',
                className: '',
                style: {},
                dataset: {},
                classList: makeClassList(initialClasses),
                setAttribute: (k, v) => { attrs[k] = String(v); },
                getAttribute: (k) => attrs[k],
                addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
                dispatch: (ev) => { (listeners[ev] || []).forEach(fn => fn()); },
                _children: [],
                querySelectorAll: function() { return this._children; },
            };
        }
        const ui = {
            confLabel: makeEl(['shrink-0']),
            confRange: makeEl([], '0.25'),
            confValue: makeEl(),
            clsConfRow: makeEl(['hidden', 'mt-2', 'flex']),
            clsConfRange: makeEl([], '0'),
            clsConfValue: makeEl(),
            confCount: makeEl(),
            keepHint: makeEl(['hidden']),
            tagsContainer: makeEl(),
            chartWrapper: makeEl(),
            ranksPanel: makeEl(),
            chartLabel: makeEl(),
        };
        const state = {
            detections: [],
            hasSeparateClassification: false,
            kept: true,
            keepThreshold: 0.25,
            hoveredIndex: -1,
            selectedIndex: -1,
        };
        let drawCalls = 0;
        let lastChartIndex = null;
        function requestAnimationFrame(fn) { fn(); }
        function draw() { drawCalls += 1; }
        function updateChartData(index) { lastChartIndex = index; }
        function renderFlag() {}
        """
            + helpers_head
            + "\n"
            + unrec_block
            + "\n"
            + slider_block
            + r"""
        function loadResult(data) {
            state.detections = data.detections;
            state.selectedIndex = -1;
            state.hoveredIndex = -1;
            ui.tagsContainer._children = state.detections.map((_, idx) => {
                const tag = makeEl();
                tag.dataset.index = String(idx);
                return tag;
            });
            const isPipeline = data.model_kind === 'pipeline'
                || state.detections.some(d => d && d.levels && typeof d.levels === 'object');
            syncConfidenceSliders(isPipeline);
            applyThreshold();
        }
        function snapshot() {
            return {
                hasSeparate: state.hasSeparateClassification,
                confLabel: ui.confLabel.textContent,
                confLabelAligned: ui.confLabel.classList.contains('cls-slider-label'),
                clsHidden: ui.clsConfRow.classList.contains('hidden'),
                detVal: ui.confValue.textContent,
                clsVal: ui.clsConfValue.textContent,
                clsRangeVal: ui.clsConfRange.value,
                detAria: ui.confRange.getAttribute('aria-valuetext'),
                clsAria: ui.clsConfRange.getAttribute('aria-valuetext'),
                count: ui.confCount.textContent,
                keepHintHidden: ui.keepHint.classList.contains('hidden'),
                shownIds: state.detections.filter((_, i) => isShown(i)).map(d => d.id),
                visibleTagIndices: ui.tagsContainer._children
                    .filter(t => !t.classList.contains('hidden'))
                    .map(t => Number(t.dataset.index)),
                selectedIndex: state.selectedIndex,
                chartLabel: ui.chartLabel.textContent,
                chartHidden: ui.chartWrapper.classList.contains('hidden'),
            };
        }

        const levels = { subfamily: { taxon: 'Scolytinae', prob: 0.99, known: true } };
        const pipelineDets = [
            { id: 'high_both', score: 0.95, confidence: 0.92, depth: 4, label: 'Ips typographus', levels },
            { id: 'high_det_low_cls', score: 0.90, confidence: 0.40, depth: 4, label: 'Ips sexdentatus', levels },
            { id: 'unrec', score: 0.88, confidence: 0.99, depth: 0, label: 'unrecognised', levels },
            { id: 'low_det_high_cls', score: 0.15, confidence: 0.96, depth: 4, label: 'Xyleborus affinis', levels },
            { id: 'genus_mid', score: 0.60, confidence: 0.75, depth: 3, label: 'Xyleborus sp. (species undetermined)', levels },
        ];

        // 1. Pipeline at default Detection=25%, Classification=0%
        loadResult({ model_kind: 'pipeline', detections: pipelineDets });
        const step1_pipeline_default = snapshot();

        // 2. Raise Classification to 1%: unrecognised disappears even with raw confidence 0.99
        ui.clsConfRange.value = '0.01';
        ui.clsConfRange.dispatch('input');
        const step2_cls_1pct = snapshot();

        // 3. Raise Classification to 60%: high_det_low_cls (score 0.90, conf 0.40) disappears
        ui.clsConfRange.value = '0.60';
        ui.clsConfRange.dispatch('input');
        const step3_cls_60pct = snapshot();

        // 4. Lower Detection to 10% while Classification stays 60%: low_det_high_cls appears & triggers keepHint
        ui.confRange.value = '0.10';
        ui.confRange.dispatch('input');
        const step4_det_10pct_cls_60pct = snapshot();

        // 5. Raise Classification to 99%: all hidden -> plural empty hint
        ui.clsConfRange.value = '0.99';
        ui.clsConfRange.dispatch('input');
        const step5_all_hidden = snapshot();

        // 6. Switch to one-stage detector: collapses to single Confidence slider, resets Classification to 0
        ui.confRange.value = '0.25';
        loadResult({
            model_kind: 'detector',
            detections: [
                { id: 'det_high', score: 0.85, confidence: 0.85, depth: 4, label: 'Ips typographus', levels: null },
                { id: 'det_low', score: 0.20, confidence: 0.20, depth: 4, label: 'Xyleborus affinis', levels: null },
            ],
        });
        const step6_detector = snapshot();

        // 7. Detector all hidden -> singular empty hint
        ui.confRange.value = '0.95';
        ui.confRange.dispatch('input');
        const step7_detector_hidden = snapshot();

        // 8. Missing model_kind with levels dict still enables dual sliders
        ui.confRange.value = '0.25';
        loadResult({
            detections: [{ id: 'fallback_pipe', score: 0.80, confidence: 0.70, depth: 4, label: 'Ips typographus', levels }],
        });
        const step8_levels_fallback = snapshot();

        process.stdout.write(JSON.stringify({
            step1_pipeline_default,
            step2_cls_1pct,
            step3_cls_60pct,
            step4_det_10pct_cls_60pct,
            step5_all_hidden,
            step6_detector,
            step7_detector_hidden,
            step8_levels_fallback,
            drawCalls,
            lastChartIndex,
        }));
        """
        )

        res = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
        out = json.loads(res.stdout)

        s1 = out["step1_pipeline_default"]
        self.assertTrue(s1["hasSeparate"])
        self.assertEqual(s1["confLabel"], "Detection confidence")
        self.assertTrue(s1["confLabelAligned"])
        self.assertFalse(s1["clsHidden"])
        self.assertEqual((s1["detVal"], s1["clsVal"], s1["clsRangeVal"]), ("25%", "0%", "0"))
        self.assertEqual(s1["count"], "4 of 5 beetles above 25% detection confidence")
        self.assertEqual(s1["shownIds"], ["high_both", "high_det_low_cls", "unrec", "genus_mid"])
        self.assertEqual(s1["visibleTagIndices"], [0, 1, 2, 4])
        self.assertTrue(s1["keepHintHidden"])

        s2 = out["step2_cls_1pct"]
        self.assertEqual(s2["clsVal"], "1%")
        self.assertEqual(s2["clsAria"], "1%")
        self.assertEqual(s2["count"], "3 of 5 beetles above 25% detection confidence, 1% classification confidence")
        self.assertEqual(s2["shownIds"], ["high_both", "high_det_low_cls", "genus_mid"])
        self.assertEqual(s2["visibleTagIndices"], [0, 1, 4])

        s3 = out["step3_cls_60pct"]
        self.assertEqual(s3["count"], "2 of 5 beetles above 25% detection confidence, 60% classification confidence")
        self.assertEqual(s3["shownIds"], ["high_both", "genus_mid"])
        self.assertEqual(s3["visibleTagIndices"], [0, 4])

        s4 = out["step4_det_10pct_cls_60pct"]
        self.assertEqual(s4["detVal"], "10%")
        self.assertEqual(s4["count"], "3 of 5 beetles above 10% detection confidence, 60% classification confidence")
        self.assertEqual(s4["shownIds"], ["high_both", "low_det_high_cls", "genus_mid"])
        self.assertFalse(s4["keepHintHidden"])  # low_det_high_cls has boxScore 0.15 < 0.25

        s5 = out["step5_all_hidden"]
        self.assertEqual(s5["shownIds"], [])
        self.assertEqual(s5["count"], "0 of 5 beetles above 10% detection confidence, 99% classification confidence")
        self.assertTrue(s5["keepHintHidden"])
        self.assertTrue(s5["chartHidden"])
        self.assertEqual(s5["chartLabel"], "Move the sliders left to see boxes")

        s6 = out["step6_detector"]
        self.assertFalse(s6["hasSeparate"])
        self.assertEqual(s6["confLabel"], "Confidence")
        self.assertFalse(s6["confLabelAligned"])
        self.assertTrue(s6["clsHidden"])
        self.assertEqual((s6["clsVal"], s6["clsRangeVal"]), ("0%", "0"))
        self.assertEqual(s6["count"], "1 of 2 beetles above 25% confidence")
        self.assertEqual(s6["shownIds"], ["det_high"])
        self.assertEqual(s6["visibleTagIndices"], [0])

        s7 = out["step7_detector_hidden"]
        self.assertEqual(s7["shownIds"], [])
        self.assertEqual(s7["count"], "0 of 2 beetles above 95% confidence")
        self.assertEqual(s7["chartLabel"], "Move the slider left to see boxes")

        s8 = out["step8_levels_fallback"]
        self.assertTrue(s8["hasSeparate"])
        self.assertFalse(s8["clsHidden"])
        self.assertEqual(s8["confLabel"], "Detection confidence")
        self.assertEqual(s8["count"], "1 of 1 beetle above 25% detection confidence")
        self.assertGreater(out["drawCalls"], 0)
