"""Cross-mode UI standardization tests for image buttons, points formatting/pills,
verdict/status wording, and shared header chrome across all 4 game shells:
game_play.html (Classic + All modes), orient_game, morph_game, and fact_game.
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from beetlesgallery.beetles_app import game_answer_review, morph_game, orient_game
from beetlesgallery.beetles_app.models import (
    MorphGameAnswer,
    OrientGameAnswer,
)
from beetlesgallery.beetles_app.templatetags.beetle_tags import (
    format_points_pts,
    format_signed_points,
    signed_points as beetle_signed_points,
)
from beetlesgallery.beetles_app.templatetags.fact_game_tags import (
    signed_points as fact_signed_points,
)
from beetlesgallery.beetles_app.test_game import GameCase

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
STATIC_CSS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "css"
PROSE_DASH_RE = re.compile(r"[\u2014\u2013]|&mdash;|&ndash;| - ")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_comments(html: str) -> str:
    text = re.sub(r"\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}", "", html, flags=re.S)
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return text


class PointsFormattingStandardizationTests(SimpleTestCase):
    """Every backend formatter and template tag formats signed points identically."""

    def test_all_python_points_formatters_agree_identically(self):
        cases = [
            (0, "0", "0 pts"),
            (0.0, "0", "0 pts"),
            (-0.04, "0", "0 pts"),
            (0.04, "0", "0 pts"),
            (0.25, "+0.3", "+0.3 pts"),
            (-0.25, "\u22120.3", "\u22120.3 pts"),
            (0.5, "+0.5", "+0.5 pts"),
            (-0.5, "\u22120.5", "\u22120.5 pts"),
            (1.33, "+1.3", "+1.3 pts"),
            (-1.33, "\u22121.3", "\u22121.3 pts"),
            (2.0, "+2", "+2 pts"),
            (-2.0, "\u22122", "\u22122 pts"),
            (45, "+45", "+45 pts"),
            (-45, "\u221245", "\u221245 pts"),
            (1200, "+1\u202f200", "+1\u202f200 pts"),
            (-1250.45, "\u22121\u202f250.5", "\u22121\u202f250.5 pts"),
        ]
        for raw, expected_signed, expected_pts in cases:
            with self.subTest(raw=raw):
                self.assertEqual(format_signed_points(raw), expected_signed)
                self.assertEqual(beetle_signed_points(raw), expected_signed)
                self.assertEqual(fact_signed_points(raw), expected_signed)
                self.assertEqual(game_answer_review._signed(raw), expected_signed)
                self.assertEqual(format_points_pts(raw), expected_pts)
                # Losses MUST use real Unicode minus (U+2212), never ASCII hyphen
                self.assertNotIn("-", expected_signed)
                self.assertNotIn("-", format_signed_points(raw))

    def test_invalid_inputs_return_empty_string_safely(self):
        for bad in (None, True, False, "", "abc", float("nan"), float("inf")):
            with self.subTest(bad=bad):
                self.assertEqual(format_signed_points(bad), "")
                self.assertEqual(fact_signed_points(bad), "")
                self.assertEqual(format_points_pts(bad), "")

    def test_game_play_js_pts_rounds_to_one_decimal_with_real_minus(self):
        src = _read(TEMPLATES / "game_play.html")
        self.assertIn("const abs = Math.round(Math.abs(raw) * 10) / 10;", src)
        self.assertIn('if (abs === 0) return "0 pts";', src)
        self.assertIn('(raw > 0 ? "+" : "−") + digitGroupsText(abs, Number.isInteger(abs) ? 0 : 1) + " pts"', src)

    def test_orient_scoring_copy_uses_signed_points_filter_and_pts(self):
        src = _strip_comments(_read(TEMPLATES / "orient_game.html"))
        self.assertIn("{{ orient_pts.check_correct|signed_points }} pts when correct", src)
        self.assertIn("({{ orient_pts.check_wrong|signed_points }} pts when missed)", src)
        self.assertIn("{{ orient_pts.open_vote|signed_points }} pts right away", src)
        self.assertNotIn("when right", src)
        self.assertNotIn(" pt right away", src)


class PointsPillVisualStandardizationTests(SimpleTestCase):
    """All 4 result headers render a cohesive points pill with gain/loss semantic classes."""

    def test_all_four_stylesheets_share_canonical_points_pill_tokens(self):
        targets = [
            ("game_play.html", _read(TEMPLATES / "game_play.html"), ".rv-points"),
            ("orient_game.css", _read(STATIC_CSS / "orient_game.css"), ".og-points-pill"),
            ("morph_game.css", _read(STATIC_CSS / "morph_game.css"), ".mg-points"),
            ("fact_game.css", _read(STATIC_CSS / "fact_game.css"), ".fg-points"),
        ]
        for name, css, cls in targets:
            with self.subTest(file=name, cls=cls):
                self.assertIn(f"{cls} {{", css)
                self.assertIn(f"{cls}.is-gain", css)
                self.assertIn(f"{cls}.is-loss", css)
                self.assertIn(f"{cls}:empty", css)
                # Extract base pill rule
                start = css.index(f"{cls} {{")
                rule = css[start:css.index("}", start)]
                for token in (
                    "border-radius: 9999px;",
                    "background: #f3f4f6;",
                    "color: #374151;",
                    "font-size: 0.8125rem;",
                    "font-weight: 700;",
                    "font-variant-numeric: tabular-nums;",
                    "white-space: nowrap;",
                ):
                    self.assertIn(token, rule, f"{name} {cls} missing {token}")
                # Gain / loss colors
                gain_start = css.index(f"{cls}.is-gain")
                gain_rule = css[gain_start:css.index("}", gain_start)]
                self.assertIn("#dcfce7", gain_rule)
                self.assertIn("#166534", gain_rule)
                loss_start = css.index(f"{cls}.is-loss")
                loss_rule = css[loss_start:css.index("}", loss_start)]
                self.assertIn("#fee2e2", loss_rule)
                self.assertIn("#991b1b", loss_rule)

    def test_all_four_result_templates_apply_gain_and_loss_pill_classes(self):
        play_src = _read(TEMPLATES / "game_play.html")
        self.assertIn("function pointsPill(text, amount)", play_src)
        self.assertIn('el.dataset.testid = "rv-points";', play_src)
        self.assertIn("pointsPill(headPts, earned)", play_src)
        self.assertIn("pointsPill(r.points_text || \"\", r.points)", play_src)

        og_res = _read(TEMPLATES / "includes/orient_game_result.html")
        self.assertIn("og-points-pill{% if r.points > 0 %} is-gain{% elif r.points < 0 %} is-loss{% endif %}", og_res)

        mg_res = _read(TEMPLATES / "includes/morph_game_result.html")
        self.assertIn(
            "mg-points{% if points > 0 %} is-gain{% elif points < 0 %} is-loss{% endif %}",
            mg_res,
        )

        fg_res = _read(TEMPLATES / "includes/fact_game_result.html")
        self.assertIn("fg-points{% if row.points > 0 %} is-gain{% elif row.points < 0 %} is-loss{% endif %}", fg_res)


class ImageOverlayButtonsStandardizationTests(SimpleTestCase):
    """Classic, Aspect, and Morphology share identical photo overlay icons, tooltips, styling, and hover rules."""

    def test_canonical_icons_and_zero_zoom_out_icon_across_all_photo_templates(self):
        for rel in (
            "game_play.html",
            "orient_game.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
            "includes/morph_game_dialogs.html",
        ):
            src = _strip_comments(_read(TEMPLATES / rel))
            self.assertNotIn("fi-rr-zoom-out", src, f"{rel} should use fi-rr-compress-alt for Reset zoom")

        for rel in (
            "game_play.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
        ):
            src = _strip_comments(_read(TEMPLATES / rel))
            for icon in ("fi-rr-expand", "fi-rr-flag", "fi-rr-brightness", "fi-rr-compress-alt"):
                self.assertIn(icon, src, f"{rel} missing canonical icon {icon}")

    def test_canonical_tooltips_and_aria_labels_across_all_photo_shells(self):
        for rel in (
            "game_play.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
        ):
            src = _strip_comments(_read(TEMPLATES / rel))
            for expected in (
                "Inspect specimen (Q)",
                "Flag photo (R)",
                "Adjust brightness and contrast (L)",
                "Reset zoom",
            ):
                self.assertIn(expected, src, f"{rel} missing canonical tooltip/label: {expected}")

            for stale in (
                "Flag this photo",
                "Flag a bad photo",
                "Flag bad photo, box, or name",
                "See the whole photo",
                "Adjust photo brightness and contrast",
            ):
                self.assertNotIn(stale, src, f"{rel} still contains stale tooltip/label: {stale}")

        # Lightboxes also expose Reset zoom with canonical icon & tooltip
        self.assertIn('id="lb-reset-zoom"', _read(TEMPLATES / "game_play.html"))
        self.assertIn('title="Reset zoom"', _read(TEMPLATES / "orient_game.html"))
        self.assertIn('title="Reset zoom"', _read(TEMPLATES / "includes/morph_game_dialogs.html"))

    def test_translucent_pill_visual_tokens_and_hover_dim_reveal_across_photo_css(self):
        play_css = _read(TEMPLATES / "game_play.html")
        play_css = play_css[play_css.index("<style>"):play_css.index("</style>")]
        og_css = _read(STATIC_CSS / "orient_game.css")
        mg_css = _read(STATIC_CSS / "morph_game.css")

        for name, css in (("game_play.html", play_css), ("orient_game.css", og_css), ("morph_game.css", mg_css)):
            with self.subTest(stylesheet=name):
                self.assertIn("rgba(255, 255, 255, 0.94)", css)
                self.assertIn("1px solid #d1d5db", css)
                self.assertIn("0 1px 3px rgba(0, 0, 0, 0.12)", css)
                self.assertIn("@media (hover: hover)", css)
                self.assertIn("opacity: 0.25;", css)

        # Aspect places Reset zoom beside Expand in top-right (matching Morphology)
        self.assertIn('class="og-photo-top-right"', _read(TEMPLATES / "includes/orient_game_question.html"))
        self.assertIn('class="og-photo-top-right"', _read(TEMPLATES / "includes/orient_game_result.html"))
        self.assertIn(".og-photo-top-right {", og_css)

        # Morphology Picker compact grid tiles keep reveal-on-hover behavior
        self.assertIn(":is(.mg-match-tile, .mg-match-result-tile)", mg_css)
        self.assertIn("opacity: 0.55;", mg_css)

    def test_standardized_corner_placement_across_all_photo_modes_and_lightboxes(self):
        # 1. Standalone Aspect: Expand (top-right) and Flag (bottom-left) sit INSIDE the shrink-wrapped photo frame,
        #    Lighting stays at stage bottom-right, and More photos is removed.
        for rel in ("includes/orient_game_question.html", "includes/orient_game_result.html"):
            src = _strip_comments(_read(TEMPLATES / rel))
            frame_start = src.index('data-og-frame')
            light_pos = src.index('data-og-light-toggle')
            frame_close = src.rindex("</div>", frame_start, light_pos)
            frame_html = src[frame_start:frame_close]
            self.assertIn('class="og-photo-top-right"', frame_html, f"{rel} Expand must sit inside .og-photo-frame")
            self.assertIn('data-og-expand', frame_html, f"{rel} Expand must sit inside .og-photo-frame")
            self.assertIn('data-og-flag-open', frame_html, f"{rel} Flag must sit inside .og-photo-frame")
            self.assertNotIn("data-og-more-photos", src, f"{rel} must not include More photos button")
            self.assertNotIn('data-testid="more-photos"', src, f"{rel} must not include More photos button")

        og_css = _read(STATIC_CSS / "orient_game.css")
        self.assertIn("container-type: size;", og_css)
        self.assertIn("left: 0.5rem;\n  bottom: 0.5rem;", og_css)
        self.assertIn("right: 0.5rem;\n  bottom: 0.5rem;", og_css)

        # 2. Aspect Lightbox places Reset zoom (top-right) and Flag (bottom-left) in body, and Lighting (bottom-right) in lightbox viewport
        og_page = _strip_comments(_read(TEMPLATES / "orient_game.html"))
        lb_start = og_page.index('id="og-lightbox"')
        lb_body_start = og_page.index('class="og-lightbox-body"', lb_start)
        lb_tax_pos = og_page.index('id="og-lb-taxonomy"', lb_body_start)
        lb_end = og_page.index("</dialog>", lb_tax_pos)
        lb_head = og_page[lb_start:lb_body_start]
        lb_body = og_page[lb_body_start:lb_tax_pos]
        lb_after_tax = og_page[lb_tax_pos:lb_end]
        self.assertNotIn('id="og-lb-flag"', lb_head)
        self.assertNotIn('id="og-lb-light-toggle"', lb_head)
        self.assertIn('data-og-lb-reset', lb_body)
        self.assertIn('id="og-lb-flag"', lb_body)
        self.assertIn('id="og-lb-light-toggle"', lb_after_tax)
        self.assertIn('id="og-lb-light-panel"', lb_after_tax)

        # 3. Mixed Aspect shrink-wraps .cell identically to Naming, keeps .rv-whole at top-right
        play = _read(TEMPLATES / "game_play.html")
        self.assertIn('#game[data-mode="orient"] #photos .cell { flex: 0 1 auto;', play)
        self.assertIn('if (MODE === "orient" && im.ar) photoShape(cell, im.ar);', play)
        self.assertIn(':is(#photos, #previous-photos) .cell > .rv-whole { top: 0.5rem; right: 0.5rem; bottom: auto; left: auto; }', play)

        # 4. Morphology Picker places Lighting toolbar below the grid (bottom-right) with upward-opening panel
        mg_q = _strip_comments(_read(TEMPLATES / "includes/morph_game_question.html"))
        self.assertLess(mg_q.index('class="mg-match-grid'), mg_q.index('class="mg-match-toolbar"'))
        mg_r = _strip_comments(_read(TEMPLATES / "includes/morph_game_result.html"))
        self.assertLess(mg_r.index('data-testid="mg-match-results"'), mg_r.index('class="mg-match-toolbar"'))
        mg_css = _read(STATIC_CSS / "morph_game.css")
        self.assertIn(".mg-match-toolbar .mg-light-panel { bottom: calc(100% + 0.375rem); top: auto; right: 0; }", mg_css)


class VerdictWordingAndChromeStandardizationTests(SimpleTestCase):
    """Consistent verdict vocabulary, stats labels, header chrome, and zero prose dashes."""

    def test_no_stale_right_or_thank_you_verdicts_in_result_templates(self):
        for rel in (
            "includes/orient_game_result.html",
            "includes/morph_game_result.html",
            "includes/fact_game_result.html",
        ):
            src = _strip_comments(_read(TEMPLATES / rel))
            for stale in ("Right.", "Partly right", "Thank you.", "Good catch.", "Partially right."):
                self.assertNotIn(stale, src, f"{rel} should not contain {stale!r}")

        # Fact Check uses canonical period-free leads
        fg_res = _strip_comments(_read(TEMPLATES / "includes/fact_game_result.html"))
        for lead in ("Correct", "Not quite", "Recorded", "Submitted for review"):
            self.assertIn(lead, fg_res)

        # Stats includes standardize "correct" and "no points"
        fg_read = _strip_comments(_read(TEMPLATES / "includes/fact_game_reading.html"))
        self.assertIn("Checks correct", fg_read)
        self.assertIn("{{ reader.points|signed_points }} pts", fg_read)
        self.assertNotIn("were right", fg_read)
        self.assertNotIn("get right", fg_read)

        mg_stats = _strip_comments(_read(TEMPLATES / "includes/morph_game_stats.html"))
        self.assertIn("were correct", mg_stats)
        self.assertIn("no points", mg_stats)
        self.assertNotIn("were right", mg_stats)
        self.assertNotIn("no pts", mg_stats)

        # Morphology result uses "Your pick" consistently
        mg_res = _strip_comments(_read(TEMPLATES / "includes/morph_game_result.html"))
        self.assertNotIn("Your choice", mg_res)

    def test_header_chrome_and_last_button_parity_across_all_four_shells(self):
        play_src = _read(TEMPLATES / "game_play.html")
        self.assertIn('<i class="fi fi-rr-flame" id="chip-flame">', play_src)
        self.assertIn("gap-1.5 px-2 h-14", play_src)
        self.assertIn("#exit:hover { border-color: #6b7280; background: #f9fafb; }", play_src)
        self.assertIn("#focus-btn:hover { background: #f9fafb;", play_src)
        self.assertIn("#focus-btn.is-active { background: #f3f4f6;", play_src)

        for css_name in ("orient_game.css", "morph_game.css", "fact_game.css"):
            css = _read(STATIC_CSS / css_name)
            self.assertIn("gap: 0.375rem;", css, css_name)
            self.assertIn("background: #f9fafb;", css, css_name)
            self.assertIn("max-width: 46vw;", css, css_name)

        # Aspect result Previous button uses standard <span>Previous</span><kbd>&#9003;</kbd> without stray arrow icon
        og_res = _read(TEMPLATES / "includes/orient_game_result.html")
        self.assertIn('<span>Previous</span><kbd class="kbd" aria-hidden="true">&#9003;</kbd>', og_res)
        self.assertNotIn("fi-rr-angle-left", og_res)

    def test_zero_prose_dashes_in_standardized_templates(self):
        for rel in (
            "orient_game.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
            "includes/morph_game_dialogs.html",
            "includes/morph_game_stats.html",
            "includes/fact_game_result.html",
            "includes/fact_game_reading.html",
        ):
            visible = _strip_comments(_read(TEMPLATES / rel))
            self.assertIsNone(PROSE_DASH_RE.search(visible), f"Prose dash found in {rel}")


class LiveEngineStandardizationTests(GameCase):
    """Live Python engine checks verifying canonical verdict headlines and Unicode-minus points."""

    def test_orient_game_result_uses_canonical_verdicts_and_real_minus_points(self):
        cases = [
            ("dorsal", "dorsal", OrientGameAnswer.Kind.CHECK, 2.0, "Correct · Dorsal", "+2 pts"),
            ("lateral", "dorsal", OrientGameAnswer.Kind.CHECK, -1.0, "Not quite · Dorsal", "\u22121 pts"),
            ("dorsal+lateral", "dorsal+lateral+posterior", OrientGameAnswer.Kind.CHECK, 1.33, "Partly correct · 2 of 3 views matched", "+1.3 pts"),
            ("dorsal", "", OrientGameAnswer.Kind.OPEN, 1.0, "Submitted for review", "+1 pts"),
            ("unclear", "dorsal", OrientGameAnswer.Kind.CHECK, 0.0, "Recorded · Unclear", ""),
            ("skip", "dorsal", OrientGameAnswer.Kind.CHECK, 0.0, "Skipped", ""),
        ]
        for choice, expected, kind, pts, want_headline, want_pts in cases:
            with self.subTest(choice=choice, expected=expected, kind=kind):
                roi = self.roi(self.t_affinis, validated=True)
                roi.aspect = "" if kind == OrientGameAnswer.Kind.OPEN else "dorsal"
                roi.save(update_fields=["aspect"])
                row = OrientGameAnswer.objects.create(
                    player=self.user,
                    beetle=roi,
                    kind=kind,
                    choice=choice,
                    expected=expected,
                    points=pts,
                )
                res = orient_game.result(row)
                self.assertEqual(res["headline"], want_headline)
                self.assertEqual(res["points_text"], want_pts)
                self.assertNotIn("-", res["points_text"])
                self.assertIsNone(PROSE_DASH_RE.search(res["headline"]))
                self.assertIsNone(PROSE_DASH_RE.search(res["detail"]))

    def test_morph_game_look_uses_canonical_verdict_vocabulary(self):
        roi = self.roi(self.t_affinis, validated=True)
        base_shown = {
            "format": "check_photo",
            "mode": "pin",
            "beetle_id": str(roi.id),
            "species_id": self.t_affinis.valid_species_id,
            "species_name": self.t_affinis.scientific_name,
            "body_part": "pronotum",
            "body_part_display": "pronotum",
            "body_region": "thorax",
            "character_label": "shape",
            "recorded_state": "convex",
            "needs_pin": True,
            "radius": 0.18,
        }
        cases = [
            (MorphGameAnswer.Choice.MATCH, True, True, 3.5, "right", "Correct"),
            (MorphGameAnswer.Choice.MATCH, True, False, -3.5, "wrong", "Not quite"),
            (MorphGameAnswer.Choice.MATCH, False, None, 2.0, "open", "Submitted for review"),
            (MorphGameAnswer.Choice.NOT_VISIBLE, False, None, 0.5, "open", "Submitted for review"),
            (MorphGameAnswer.Choice.SKIP, False, None, 0.0, "open", "Skipped"),
        ]
        for idx, (choice, pin_check, pin_hit, pts, want_verdict, want_prefix) in enumerate(cases):
            with self.subTest(choice=choice, pin_check=pin_check, pin_hit=pin_hit):
                row = MorphGameAnswer.objects.create(
                    player=self.user,
                    question=f"std-morph-{idx}",
                    format=MorphGameAnswer.Format.CHECK_PHOTO,
                    kind=MorphGameAnswer.Kind.REAL,
                    subject=f"species:{self.t_affinis.valid_species_id}",
                    character="pronotum.shape",
                    body_part="pronotum",
                    body_region="thorax",
                    beetle_id=str(roi.id),
                    choice=choice,
                    pin_check=pin_check,
                    pin_hit=pin_hit,
                    points=pts,
                    shown=base_shown,
                )
                ctx = morph_game.look(row)
                self.assertEqual(ctx["verdict"], want_verdict)
                self.assertTrue(ctx["verdict_text"].startswith(want_prefix), ctx["verdict_text"])
                self.assertIsNone(PROSE_DASH_RE.search(ctx["verdict_text"]))
