"""
PR-C1: Site-wide consistency audit — AI suggestions everywhere, ROI boxes, and modal/detail consistency.

Covers:
1. Canonical AI suggestion card parity across Annotate, Specimen Detail (ai_suggestion.html),
   Multi-validate (#bulk-roi-detail-modal + bulk_validate_image_detail JSON), and IBBI-AI (#ranksPanel).
2. Unified ROI bounding boxes (roi_box_css.html) on Multi-validate thumbnails and detail modal.
3. Multi-validate detail modal parity: italic title, Taxonomy Browser links, .copy-id buttons,
   status dots, standardized modal chrome/close icon, empty_state.html, digitGroupsText, .select-chevron.
4. Gallery results & Specimen detail consistency: Sex casing preserved, italic identified scientific names
   (with Unidentified non-italic), accent-gray-600, and IBBI-AI modal button/close standardization.
"""
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import areas, taxon_links
from beetlesgallery.beetles_app.models import AreaGrant, ModelPrediction
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


class BulkValidateAiSuggestionsAndModalTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.checker = get_user_model().objects.create_user("c1_checker", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        self.client.force_login(self.checker)

        self.affinis = make_taxon(
            valid_species_id="101",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            subspecies="affinis",
            scientific_name="Xyleborus affinis",
        )
        self.ferr = make_taxon(
            valid_species_id="102",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="ferrugineus",
            scientific_name="Xyleborus ferrugineus",
        )
        self.image = make_image(
            image_width=2400,
            image_height=1800,
            thumb_small="thumbnails/aa/bb/test_96.webp",
        )
        self.roi = make_beetle(
            image=self.image,
            taxon=self.ferr,
            bbox="unvalidated",
            specimen_sex="Female",
        )
        self.unnamed_roi = make_beetle(image=self.image, taxon=None, bbox="unvalidated")

        # Better model (DINOv3) and worse model (RT-DETR): ai_suggestions picks only the best model.
        self.best_pred = ModelPrediction.objects.create(
            roi=self.roi,
            valid_species_id="101",
            taxon=self.affinis,
            confidence=0.62,
            top_k=[{"valid_species_id": "102", "confidence": 0.24}],
            rank_confidence={
                "subfamily": {"value": "Scolytinae", "confidence": 0.99},
                "tribe": {"value": "Xyleborini", "confidence": 0.96},
                "genus": {"value": "Xyleborus", "confidence": 0.91},
            },
            model_name="annotator:ibbi_dinov3_400",
            model_version="v0.4.0",
        )
        ModelPrediction.objects.create(
            roi=self.roi,
            valid_species_id="102",
            taxon=self.ferr,
            confidence=0.88,
            model_name="annotator:rtdetrx",
            model_version="v0.3.0",
        )

    def test_detail_json_includes_serialized_ai_suggestions_taxonomy_urls_and_keeps_ai_predictions(self):
        res = self.client.get(reverse("bulk_validate_image_detail", args=[self.image.pk]))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        by_id = {r["id"]: r for r in data["rois"]}

        r1 = by_id[str(self.roi.pk)]
        # Existing ai_predictions contract preserved
        self.assertEqual(len(r1["ai_predictions"]), 2)

        # Canonical ai_suggestions from predictions.suggestions_for (best model only)
        self.assertEqual(len(r1["ai_suggestions"]), 1)
        s = r1["ai_suggestions"][0]
        self.assertEqual(s["model_name"], "IBBI-AI · DINOv3 · 400 species")
        self.assertEqual(s["model_key"], "annotator:ibbi_dinov3_400")
        self.assertEqual(s["model_version"], "v0.4.0")
        self.assertRegex(s["created_at"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(
            [(lvl["rank"], lvl["value"], lvl["agrees"]) for lvl in s["levels"]],
            [
                ("subfamily", "Scolytinae", True),
                ("tribe", "Xyleborini", True),
                ("genus", "Xyleborus", True),
                ("species", "Xyleborus affinis", False),
            ],
        )
        self.assertEqual(s["runners_up"], [{"value": "Xyleborus ferrugineus", "confidence": 0.24}])
        self.assertEqual(
            s["top_species"],
            {"valid_species_id": "101", "name": "Xyleborus affinis", "confidence": 0.62},
        )

        # Taxonomy Browser URLs match taxon_links.taxon_url
        urls = r1["taxonomy_urls"]
        self.assertEqual(urls["scientific_name"], taxon_links.taxon_url("species", species_id="102"))
        self.assertEqual(urls["subfamily"], taxon_links.taxon_url("subfamily", subfamily="Scolytinae"))
        self.assertEqual(urls["tribe"], taxon_links.taxon_url("tribe", subfamily="Scolytinae", tribe="Xyleborini"))
        self.assertEqual(
            urls["genus"],
            taxon_links.taxon_url("genus", subfamily="Scolytinae", tribe="Xyleborini", genus="Xyleborus"),
        )
        self.assertEqual(urls["species"], taxon_links.taxon_url("species", species_id="102"))
        self.assertEqual(urls["subspecies"], "")

        r2 = by_id[str(self.unnamed_roi.pk)]
        self.assertEqual(r2["ai_suggestions"], [])
        self.assertEqual(all(v == "" for v in r2["taxonomy_urls"].values()), True)

    def test_bulk_validate_template_uses_shared_roi_boxes_empty_state_modal_chrome_and_select_chevrons(self):
        ready_image = make_image(
            image_width=2400,
            image_height=1800,
            thumb_small="thumbnails/aa/bb/test_ready_96.webp",
        )
        make_beetle(
            image=ready_image,
            taxon=self.ferr,
            bbox="unvalidated",
            aspect="dorsal",
            specimen_sex="Female",
        )
        html = self.client.get(reverse("bulk_validate"), {"ssr": "1"}).content.decode()

        # Shared ROI box CSS on cards and modal, with sharp square corners (only detail page uses rounded corners)
        self.assertIn(".roi-box {", html)
        self.assertIn(".roi-box-current {", html)
        self.assertIn(".bv-img-frame .roi-box,\n  .bv-modal-roi-box {\n    border-radius: 0;", html)
        self.assertIn('<span class="roi-box"', html)
        self.assertNotIn("outline-solid outline-1 outline-gray-900", html)
        self.assertIn("'roi-box bv-modal-roi-box'", html)
        self.assertIn("b.node.classList.toggle('roi-box-current', active)", html)

        # Standardized modal chrome & icon close button
        self.assertIn("background: rgba(17, 24, 39, 0.5);", html)
        self.assertIn("backdrop-filter: blur(4px);", html)
        self.assertIn("border-radius: 0.75rem;", html)
        close_start = html.index('id="bv-modal-close"')
        close_tag = html[html.rfind("<button", 0, close_start):html.index("</button>", close_start) + 9]
        self.assertIn('aria-label="Close"', close_tag)
        self.assertIn("hit-area", close_tag)
        self.assertIn("fi-rr-cross", close_tag)

        # Canonical AI suggestion card (no legacy .bv-pred-row / amber row) and safe DOM construction
        self.assertNotIn("bv-pred-row", html)
        self.assertNotIn("bv-pred-list", html)
        self.assertIn("function buildAiSuggestionCard(", html)
        self.assertIn("'data-testid': 'ai-suggestion'", html)
        self.assertIn("fi fi-rr-microchip-ai", html)
        self.assertNotIn("innerHTML", html)

        # Copy ID buttons, status dots, digitGroupsText, select-chevron
        self.assertIn("data-copy-id", html)
        self.assertIn("data-copy-id-icon", html)
        self.assertIn("bg-green-500", html)
        self.assertIn("bg-amber-500", html)
        self.assertIn("bg-gray-300", html)
        self.assertIn("window.digitGroupsText", html)
        for sel_id in ("bv-sort", "bv-ai-max-conf", "bv-lock-status", "bv-source"):
            pos = html.index(f'id="{sel_id}"')
            tag = html[html.rfind("<select", 0, pos):html.index(">", pos) + 1]
            self.assertIn("select-chevron", tag, sel_id)

        # Empty state uses shared empty_state.html wrapped with data-testid="bulk-empty"
        empty_html = self.client.get(
            reverse("bulk_validate"),
            {"q": "no_such_species_xyz", "partial": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).content.decode()
        empty_start = empty_html.index('data-testid="bulk-empty"')
        empty_block = empty_html[empty_start:empty_start + 500]
        self.assertIn("data-empty-state", empty_block)
        self.assertIn("fi-rr-inbox", empty_block)
        self.assertIn("Nothing to validate here.", empty_block)

    def test_bulk_validate_ai_suggestion_card_dom_in_node(self):
        node = shutil.which("node")
        if not node:
            return
        src = (TEMPLATES / "bulk_validate.html").read_text(encoding="utf-8")
        el_fn = src[src.index("function el("):src.index("function isSafeSiteUrl(")]
        card_fn = src[src.index("function buildAiSuggestionCard("):src.index("function makeSection(")]
        probe = r"""
        function makeNode(tag) {
            return {
                tagName: tag.toUpperCase(),
                attrs: {},
                children: [],
                style: {},
                className: '',
                textContent: '',
                setAttribute(k, v) { this.attrs[k] = String(v); },
                appendChild(c) { this.children.push(c); return c; },
            };
        }
        const document = {
            createElement: (tag) => makeNode(tag),
            createTextNode: (t) => ({ nodeType: 3, textContent: String(t) }),
        };
        """ + el_fn + "\n" + card_fn + r"""
        const card = buildAiSuggestionCard([{
            model_name: 'IBBI-AI · DINOv3 · 400 species',
            model_version: 'v0.4.0',
            levels: [
                { rank: 'subfamily', value: 'Scolytinae', confidence: 0.99, source: 'model', agrees: true },
                { rank: 'tribe', value: 'Xyleborini', confidence: 0.96, source: 'model', agrees: true },
                { rank: 'genus', value: 'Xyleborus', confidence: 0.91, source: 'model', agrees: true },
                { rank: 'species', value: 'Xyleborus affinis', confidence: 0.62, source: 'model', agrees: false },
            ],
            runners_up: [{ value: 'Xyleborus ferrugineus', confidence: 0.24 }],
        }]);
        const table = card.children[1];
        const rows = table.children[0].children;
        process.stdout.write(JSON.stringify({
            testid: card.attrs['data-testid'],
            cardClass: card.className,
            headerIcon: card.children[0].children[0].className,
            headerText: card.children[0].children[1].textContent,
            ranks: rows.map(r => ({
                rank: r.attrs['data-rank'],
                val: r.children[1].textContent,
                valClass: r.children[1].className,
                pct: r.children[2].children[0].children[1].textContent,
                agree: r.children[3].children[0] ? r.children[3].children[0].textContent : '',
                agreeColor: r.children[3].children[0] ? r.children[3].children[0].style.color : '',
            })),
            runnersText: card.children[2].children.map(c => c.textContent).join(''),
            footer: card.children[3].textContent,
        }));
        """
        res = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
        out = json.loads(res.stdout)
        self.assertEqual(out["testid"], "ai-suggestion")
        self.assertEqual(out["cardClass"], "rounded-lg border border-gray-200 bg-white p-3")
        self.assertIn("fi-rr-microchip-ai", out["headerIcon"])
        self.assertIn("AI suggestion", out["headerText"])
        self.assertEqual([r["rank"] for r in out["ranks"]], ["subfamily", "tribe", "genus", "species"])
        self.assertIn("italic", out["ranks"][2]["valClass"])
        self.assertIn("italic", out["ranks"][3]["valClass"])
        self.assertEqual(out["ranks"][0]["agree"], "\u2713")
        self.assertEqual(out["ranks"][0]["agreeColor"], "#16a34a")
        self.assertEqual(out["ranks"][3]["agree"], "\u2260")
        self.assertEqual(out["ranks"][3]["agreeColor"], "#b45309")
        self.assertEqual(out["ranks"][3]["pct"], "62%")
        self.assertEqual(out["runnersText"], "Also possible: Xyleborus ferrugineus 24%")
        self.assertEqual(out["footer"], "IBBI-AI · DINOv3 · 400 species · v0.4.0")


class AiSuggestionDetailConsistencyTests(PageBehaviourCase):
    def test_ai_suggestion_partial_matches_canonical_annotate_card(self):
        taxon = make_taxon(
            valid_species_id="201",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
            scientific_name="Ips typographus",
        )
        roi = make_beetle(taxon=taxon, bbox="unvalidated")
        ModelPrediction.objects.create(
            roi=roi,
            valid_species_id="201",
            taxon=taxon,
            confidence=0.84,
            top_k=[{"valid_species_id": "201", "confidence": 0.12}],
            rank_confidence={
                "subfamily": {"value": "Scolytinae", "confidence": 0.99},
                "tribe": {"value": "Ipini", "confidence": 0.98},
                "genus": {"value": "Ips", "confidence": 0.95},
            },
            model_name="annotator:ibbi_dinov3_400",
            model_version="v0.4.0",
        )

        self.client.force_login(self.user)
        html = self.client.get(reverse("beetle_detail", args=[roi.id])).content.decode()
        start = html.index('data-testid="ai-suggestion"')
        block = html[html.rfind("<div", 0, start):html.index("Specimen and collection", start)]
        self.assertIn("rounded-lg border border-gray-200 bg-white p-3", block)
        self.assertIn("fi fi-rr-microchip-ai", block)
        self.assertIn("AI suggestion", block)
        self.assertIn("From an AI model, not checked by a person. The percentages are the model's confidence.", block)
        self.assertIn('class="w-full text-xs"', block)
        self.assertIn("height:5px;border-radius:9999px;background:#4b5563", block)
        self.assertIn("text-[10px] tabular-nums text-gray-600", block)
        self.assertIn("IBBI-AI · DINOv3 · 400 species · v0.4.0", block)

        tpl = (TEMPLATES / "includes" / "ai_suggestion.html").read_text(encoding="utf-8")
        self.assertNotIn("text-text/", tpl)


class DetailAndGalleryItalicAndSexTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(
            valid_species_id="301",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
            scientific_name="Ips typographus",
        )
        self.named = make_beetle(
            image=make_image(image_file="tests/named.jpg"),
            taxon=self.taxon,
            bbox="validated",
            specimen_sex="Female",
        )
        self.unnamed = make_beetle(
            image=make_image(image_file="tests/unnamed.jpg"),
            taxon=None,
            bbox="validated",
        )

    def test_detail_italicizes_identified_scientific_name_and_leaves_unidentified_plain(self):
        self.client.force_login(self.user)
        named_html = self.client.get(reverse("beetle_detail", args=[self.named.id])).content.decode()
        self.assertIn("data-sci-title", named_html)
        self.assertIn("[data-sci-title] .page-title { font-style: italic; }", named_html)
        self.assertIn('<h1 class="page-title">Ips typographus</h1>', named_html)
        self.assertIn("><i>Ips typographus</i></a>", named_html)

        unnamed_html = self.client.get(reverse("beetle_detail", args=[self.unnamed.id])).content.decode()
        self.assertNotIn('<div data-sci-title>', unnamed_html)
        self.assertIn('<h1 class="page-title">Unidentified</h1>', unnamed_html)
        self.assertNotIn("<i>Unidentified</i>", unnamed_html)

    def test_gallery_results_preserves_sex_casing_italicizes_named_species_and_uses_accent_gray_600(self):
        html = self.client.get("/beetles/", HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode()
        self.assertIn("<i>Ips typographus</i>", html)
        self.assertNotIn("<i>Unidentified</i>", html)
        self.assertIn(">Female</dd>", html)
        self.assertNotIn(">female</dd>", html)

        tpl = (TEMPLATES / "includes" / "gallery_results.html").read_text(encoding="utf-8")
        self.assertNotIn("specimen_sex|lower", tpl)
        self.assertNotIn("accent-gray-500", tpl)
        self.assertIn("accent-gray-600", tpl)


class ClassifyRanksAndModalsTests(SimpleTestCase):
    def setUp(self):
        self.source = (TEMPLATES / "tool_classify.html").read_text(encoding="utf-8")

    def test_terms_and_taxa_modals_use_standard_button_and_close_icon(self):
        terms_start = self.source.index('id="termsModal"')
        terms = self.source[terms_start:self.source.index('id="taxaModal"')]
        self.assertIn('class="btn-secondary">No thanks</a>', terms)

        taxa_start = self.source.index('id="taxaModal"')
        taxa = self.source[taxa_start:self.source.index("</style>", taxa_start)]
        close_pos = taxa.index('id="taxaClose"')
        close_btn = taxa[taxa.rfind("<button", 0, close_pos):taxa.index("</button>", close_pos) + 9]
        self.assertIn("fi-rr-cross", close_btn)
        self.assertNotIn("fi-rr-cross-small", close_btn)
        self.assertIn("hit-area", close_btn)
        self.assertIn('aria-label="Close"', close_btn)

    def test_ranks_panel_renders_aligned_table_with_bars_in_node(self):
        node = shutil.which("node")
        if not node:
            return
        # Extract pure JS helpers + renderRanks and run against a lightweight mock DOM in Node
        helpers = self.source[
            self.source.index("function confidenceOf(det)"):self.source.index("// --- The confidence slider:")
        ]
        taxon_fn = self.source[
            self.source.index("function taxonLink("):self.source.index("// Flag a kept box")
        ]
        ranks_fn = self.source[
            self.source.index("function renderRanks("):self.source.index("// --- Canvas & Interaction Logic ---")
        ]
        probe = r"""
        function makeNode(tag) {
            const cls = new Set();
            return {
                tagName: tag.toUpperCase(),
                children: [],
                dataset: {},
                style: {},
                textContent: '',
                className: '',
                classList: {
                    add: (...xs) => xs.forEach(x => cls.add(x)),
                    remove: (...xs) => xs.forEach(x => cls.delete(x)),
                    toggle: (x, f) => (f === undefined ? (cls.has(x) ? cls.delete(x) : cls.add(x)) : (f ? cls.add(x) : cls.delete(x))),
                    contains: (x) => cls.has(x),
                },
                replaceChildren(...kids) { this.children = [...kids]; },
                append(...kids) { this.children.push(...kids); },
                get childElementCount() { return this.children.filter(c => typeof c === 'object' && c).length; },
            };
        }
        const document = { createElement: (tag) => makeNode(tag) };
        const panel = makeNode('div');
        const ui = { ranksPanel: panel };
        """ + helpers + "\n" + taxon_fn + "\n" + ranks_fn + r"""
        renderRanks({
            confidence: 0.996,
            levels: {
                subfamily: { taxon: 'Scolytinae', prob: 0.996, known: true, link: '/taxonomy/?subfamily=Scolytinae' },
                tribe: { taxon: 'Ipini', prob: 0.92, known: true, link: '/taxonomy/?subfamily=Scolytinae&tribe=Ipini' },
                genus: { taxon: 'Ips', prob: 0.85, known: true, link: '/taxonomy/?subfamily=Scolytinae&tribe=Ipini&genus=Ips' },
                species: { taxon: 'Ips typographus', prob: 0.42, known: false, link: '/taxonomy/?species=1733' },
            },
        });
        const table = panel.children[0];
        const rows = table.children[0].children;
        const summary = rows.map(r => ({
            rank: r.dataset.rank,
            valClass: r.children[1].className,
            taxonClass: r.children[1].children[0].className,
            barWidth: r.children[2].children[0].children[0].children[0].style.width,
            barBg: r.children[2].children[0].children[0].children[0].style.background,
            pct: r.children[2].children[0].children[1].textContent,
            uncertainSuffix: r.children[1].children[0].children[1],
            href: r.children[1].children[0].children[0].href,
        }));
        renderRanks({
            confidence: 0.77,
            levels: null,
            best_taxon: { rank: 'species', name: 'Ips typographus', link: '/taxonomy/?species=1733' },
        });
        const singleRow = panel.children[0].children[0].children[0];
        process.stdout.write(JSON.stringify({
            tableTag: table.tagName,
            tableClass: table.className,
            summary,
            singlePct: singleRow.children[2].children[0].children[1].textContent,
            singleHref: singleRow.children[1].children[0].children[0].href,
        }));
        """
        res = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
        out = json.loads(res.stdout)
        self.assertEqual(out["tableTag"], "TABLE")
        self.assertEqual(out["tableClass"], "w-full text-xs")
        self.assertEqual([r["rank"] for r in out["summary"]], ["subfamily", "tribe", "genus", "species"])
        self.assertEqual(out["summary"][0]["pct"], ">99%")
        self.assertEqual(out["summary"][0]["barBg"], "#4b5563")
        self.assertEqual(out["summary"][2]["taxonClass"], "italic")
        self.assertEqual(out["summary"][3]["taxonClass"], "italic")
        self.assertEqual(out["summary"][3]["uncertainSuffix"], " ?")
        self.assertIn("text-gray-500", out["summary"][3]["valClass"])
        self.assertEqual(out["summary"][3]["href"], "/taxonomy/?species=1733")
        self.assertEqual(out["singlePct"], "77%")
        self.assertEqual(out["singleHref"], "/taxonomy/?species=1733")

    def test_bulk_validate_and_classify_scripts_parse_cleanly_in_node(self):
        node = shutil.which("node")
        if not node:
            return

        class _InlineScriptExtractor(HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_script = False
                self.chunks = []
                self.scripts = []

            def handle_starttag(self, tag, attrs):
                if tag.lower() == "script" and not dict(attrs).get("src"):
                    self.in_script = True
                    self.chunks = []

            def handle_endtag(self, tag):
                if tag.lower() == "script" and self.in_script:
                    self.scripts.append("".join(self.chunks))
                    self.in_script = False
                    self.chunks = []

            def handle_data(self, data):
                if self.in_script:
                    self.chunks.append(data)

        for name in ("bulk_validate.html", "tool_classify.html"):
            src = (TEMPLATES / name).read_text(encoding="utf-8")
            parser = _InlineScriptExtractor()
            parser.feed(src)
            scripts = [s for s in parser.scripts if s.strip()]
            self.assertTrue(scripts, name)
            for idx, js in enumerate(scripts):
                # Substitute simple Django template expressions with safe JS literals for syntax validation
                cleaned = re.sub(r"\{\{[^}]+\}\}", "0", js)
                cleaned = re.sub(r"\{%[^%]+%\}", "", cleaned)
                with self.subTest(template=name, script=idx):
                    res = subprocess.run([node, "--check", "-"], input=cleaned, capture_output=True, text=True)
                    self.assertEqual(res.returncode, 0, res.stderr)
