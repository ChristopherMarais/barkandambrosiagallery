"""
Focused regression tests for Stream B: Standalone Aspect Shell Standardization
(Audit items B2-standalone, B5c, B5e, #1, #3, #5, #6, #7, #9, #10, #11, #12,
#14, #15, #16, #17, #21, #22, #24).
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import orient_game
from beetlesgallery.beetles_app.models import OrientGameAnswer
from beetlesgallery.beetles_app.test_orient_game import OrientGameBaseCase

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates" / "beetles"
STATIC_CSS = REPO_ROOT / "beetlesgallery" / "static" / "css"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"

PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


def _strip_comments(text):
    return re.sub(
        r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|<!--.*?-->|/\*.*?\*/",
        "",
        text,
        flags=re.S,
    )


def _extract_rule_block(css, selector):
    marker = selector + " {"
    start = css.index(marker)
    depth = 0
    for idx in range(start, len(css)):
        ch = css[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return css[start : idx + 1]
    raise AssertionError(f"Unclosed CSS block for {selector}")


class AspectCssAndTemplateStandardizationTests(SimpleTestCase):
    """Static verification of CSS tokens, templates, layout parity, and zero prose dashes."""

    def test_photo_frame_shrink_wraps_without_conflicting_dimensions_and_has_1rem_radius(self):
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")
        frame_rule = _extract_rule_block(og_css, ".og-photo-frame")
        self.assertIn("height: auto;", frame_rule)
        self.assertNotRegex(frame_rule, r"(?m)^\s*height:\s*100%;")
        self.assertNotRegex(frame_rule, r"(?m)^\s*width:\s*100%;")
        self.assertIn("width: min(100cqw, calc(100cqh * var(--og-ar, 1.3333)));", frame_rule)
        self.assertIn("aspect-ratio: var(--og-ar, 4 / 3);", frame_rule)
        self.assertIn("border-radius: 1rem;", frame_rule)
        self.assertIn("cursor: zoom-in;", frame_rule)

        canvas_rule = _extract_rule_block(og_css, ".og-photo-canvas")
        self.assertIn("width: 100%;", canvas_rule)
        self.assertIn("height: 100%;", canvas_rule)
        self.assertIn("border-radius: inherit;", canvas_rule)

    def test_header_chip_pop_ellipsis_dead_streak_removed_and_exit_polish(self):
        og_html = _strip_comments((TEMPLATES / "orient_game.html").read_text(encoding="utf-8"))
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")
        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")

        # Dead #og-streak removed everywhere
        self.assertNotIn("og-streak", og_html)
        self.assertNotIn(".og-streak", og_css)
        self.assertNotIn("og-streak", og_js)

        # Inner chip text ellipsis + .pop animation + reduced-motion guard
        chip_text_rule = _extract_rule_block(og_css, "#og-chip-text")
        self.assertIn("min-width: 0;", chip_text_rule)
        self.assertIn("overflow: hidden;", chip_text_rule)
        self.assertIn("text-overflow: ellipsis;", chip_text_rule)
        self.assertIn(".og-chip.pop {", og_css)
        self.assertIn("animation: og-chip-pop 0.6s ease;", og_css)
        self.assertIn("transform: scale(1.18);", og_css)
        rm_block = _extract_rule_block(og_css, "@media (prefers-reduced-motion: reduce)")
        self.assertIn(".og-chip.pop", rm_block)
        self.assertIn("animation: none;", rm_block)

        # #og-exit centering and hover transition, plus mobile right-group gap
        exit_rule = _extract_rule_block(og_css, ".og-exit")
        self.assertIn("transition:", exit_rule)
        self.assertIn(".og-exit > i::before {", og_css)
        self.assertIn("display: block;", _extract_rule_block(og_css, ".og-exit > i::before"))
        mob_block = _extract_rule_block(og_css, "@media (max-width: 479px)")
        self.assertIn(".og-header-right", mob_block)
        self.assertIn("gap: 0.25rem;", mob_block)

    def test_sidebar_width_padding_prompt_sizes_corner_buttons_and_contrast_250(self):
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")

        # #6 & #7: desktop sidebar clamp(24rem, 30vw, 30rem), 1.25rem horizontal padding, prompt typography
        lg_block = _extract_rule_block(og_css, "@media (min-width: 64rem)")
        self.assertIn("clamp(24rem, 30vw, 30rem)", lg_block)
        self.assertNotIn("clamp(26rem, 36vw, 33rem)", og_css)
        self.assertIn("padding: 1.125rem 1.25rem 0;", lg_block)
        self.assertIn("font-size: 1.0625rem;", lg_block)
        self.assertIn("padding: 0.75rem 0 calc(1rem + env(safe-area-inset-bottom));", lg_block)

        prompt_rule = _extract_rule_block(og_css, ".og-prompt")
        self.assertIn("font-size: 1rem;", prompt_rule)
        hint_rule = _extract_rule_block(og_css, ".og-submit-hint")
        self.assertIn("font-size: 0.8125rem;", hint_rule)
        self.assertIn("margin: 0 0 0.5rem;", hint_rule)

        # #9: corner button offsets 0.5rem and standardized circle/icon sizes
        flag_rule = _extract_rule_block(og_css, ".og-flag-btn")
        self.assertIn("left: 0.5rem;", flag_rule)
        self.assertIn("bottom: 0.5rem;", flag_rule)
        self.assertIn("width: 2.5rem;", flag_rule)
        self.assertIn("height: 2.5rem;", flag_rule)
        self.assertIn("font-size: 1.0625rem;", flag_rule)

        expand_rule = _extract_rule_block(og_css, ".og-expand-btn")
        self.assertIn("width: 2rem;", expand_rule)
        self.assertIn("height: 2rem;", expand_rule)
        self.assertIn("font-size: 0.75rem;", expand_rule)

        light_rule = _extract_rule_block(og_css, ".og-light-btn")
        self.assertIn("right: 0.5rem;", light_rule)
        self.assertIn("bottom: 0.5rem;", light_rule)

        # #10: Contrast slider max="250" on stage question, stage result, and lightbox
        for rel in (
            "orient_game.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
        ):
            src = _strip_comments((TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                self.assertIn('data-og-contrast min="50" max="250"', src)
                self.assertNotIn('data-og-contrast min="50" max="200"', src)

    def test_borderless_choice_buttons_footer_polish_and_green_gain_pill_everywhere(self):
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")

        # #12: No outer border box on .og-orient-menu; standalone unified button tokens
        menu_rule = _extract_rule_block(og_css, ".og-orient-menu")
        self.assertIn("border: 0;", menu_rule)
        self.assertIn("background: transparent;", menu_rule)

        choice_rule = _extract_rule_block(og_css, ".og-choice-btn")
        self.assertIn("border-radius: 0.75rem;", choice_rule)
        self.assertIn("border: 1px solid #d1d5db;", choice_rule)
        self.assertIn("min-height: 2.75rem;", choice_rule)

        hover_rule = _extract_rule_block(og_css, ".og-choice-btn:hover")
        self.assertIn("background: #f9fafb;", hover_rule)
        self.assertIn("border-color: #9ca3af;", hover_rule)

        self.assertIn("box-shadow: 0 0 0 1px #4b5563;", og_css)
        self.assertIn("background: #f3f4f6;", _extract_rule_block(og_css, ".og-choice-btn.is-selected,\n.og-choice-btn.is-selected:hover"))

        # #14: Disabled Previous opacity 1, Next gap 0.35rem, subtle footer border-top
        foot_rule = _extract_rule_block(og_css, ".og-panel-foot")
        self.assertIn("border-top: 1px solid #f3f4f6;", foot_rule)
        back_dis = _extract_rule_block(og_css, '.og-back-btn:disabled,\n.og-back-btn[aria-disabled="true"]')
        self.assertIn("opacity: 1;", back_dis)
        self.assertIn("color: #9ca3af;", back_dis)
        self.assertIn("border-color: #e5e7eb;", back_dis)
        self.assertIn("background: #ffffff;", back_dis)
        next_rule = _extract_rule_block(og_css, ".og-next-btn,\n.og-review-return")
        self.assertIn("gap: 0.35rem;", next_rule)

        # #16: No purple override on positive points pill (community consensus uses dot & photo ring)
        self.assertNotIn(".og-consensus-players .og-points-pill.is-gain", og_css)
        self.assertIn(".og-consensus-players .og-verdict-dot", og_css)
        self.assertIn(".og-photo-frame--result.is-ring-community", og_css)

    def test_full_viewport_previous_overlay_and_result_error_slot_and_zero_dashes(self):
        og_html = _strip_comments((TEMPLATES / "orient_game.html").read_text(encoding="utf-8"))
        og_q = _strip_comments((TEMPLATES / "includes/orient_game_question.html").read_text(encoding="utf-8"))
        og_r = _strip_comments((TEMPLATES / "includes/orient_game_result.html").read_text(encoding="utf-8"))
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")

        # B5e: error slot inside result template
        self.assertIn('<p class="og-error" data-og-error role="alert" hidden></p>', og_r)

        # #5: empty-state Exit routed via data-game-exit
        self.assertIn('data-game-exit data-testid="og-empty-exit">Exit</a>', og_html)
        self.assertIn('data-game-exit data-testid="og-empty-exit">Exit</a>', og_q)

        # #3: Info dialog footer includes Full rules, Take walkthrough, Cookie settings
        self.assertIn('href="{% url \'game_how\' %}"', og_html)
        self.assertIn("Full rules", og_html)
        self.assertIn("data-og-walkthrough", og_html)
        self.assertIn("Take walkthrough", og_html)
        self.assertIn("{% if ga_measurement_id %}", og_html)
        self.assertIn("data-open-consent", og_html)
        self.assertIn("Cookie settings", og_html)

        # #22: Full-viewport Previous round overlay (#og-review.og-previous-page), dead #og-previous-dialog deleted
        self.assertNotIn("og-previous-dialog", og_html)
        self.assertIn('<div id="og-review" class="og-previous-page"', og_html)
        self.assertIn('id="og-review-close" class="og-previous-close', og_html)
        self.assertIn('<h2 id="og-review-title">Previous round</h2>', og_html)
        self.assertIn('id="og-review-body" class="og-previous-body"', og_html)

        prev_rule = _extract_rule_block(og_css, ".og-previous-page")
        self.assertIn("position: fixed;", prev_rule)
        self.assertIn("inset: 0;", prev_rule)
        self.assertIn("z-index: 65;", prev_rule)
        head_rule = _extract_rule_block(og_css, ".og-previous-head")
        self.assertIn("height: 3.5rem;", head_rule)
        close_rule = _extract_rule_block(og_css, ".og-previous-close")
        self.assertIn("width: 2.5rem;", close_rule)
        self.assertIn("height: 2.5rem;", close_rule)
        self.assertIn("background: #f3f4f6;", _extract_rule_block(og_css, ".og-previous-close:hover"))

        # Zero prose dashes across all 3 templates
        for name, src in (
            ("orient_game.html", og_html),
            ("orient_game_question.html", og_q),
            ("orient_game_result.html", og_r),
        ):
            self.assertIsNone(PROSE_DASH_RE.search(src), f"Prose dash found in {name}")

    def test_game_tour_clean_and_css_cleanup_applied(self):
        tour_js = (STATIC_JS / "game_tour.js").read_text(encoding="utf-8")
        self.assertNotIn("Not a beetle", tour_js)
        self.assertNotIn("\u2014", tour_js)
        self.assertNotIn("\u2013", tour_js)
        for literal in re.findall(r'"[^"\n]*"|\'[^\'\n]*\'', tour_js):
            self.assertNotIn(" - ", literal, f"Spaced hyphen in game_tour.js literal: {literal}")

        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        self.assertNotIn("#previous-photos .cell .reset-zoom-chip { right: 0.5rem; top: 0.5rem; }", play_html)
        self.assertIn("#previous-photos .cell .reset-zoom-chip { right: 2.875rem; top: 0.5rem; }", play_html)
        self.assertNotIn("#actions button { font-size: 0.875rem; padding: 0 0.3rem; gap: 0.25rem; }", play_html)
        self.assertIn("#actions button { font-size: 0.875rem; padding: 0 0.5rem; gap: 0.25rem; }", play_html)

        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")
        for dead in (".og-mode-label", ".og-verdict-icon", ".og-report-opt", ".og-report-note"):
            self.assertNotIn(dead, og_css)


class AspectViewsAndEngineStandardizationTests(OrientGameBaseCase):
    """Live Django engine and view tests for #3, #15, #16, #17, #21."""

    def test_open_vote_headline_zero_pts_hiding_and_trimmed_check_detail(self):
        roi_open = self.make_roi(aspect="", validated=False, taxon=self.taxon)
        roi_check = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)

        # Open vote: headline is "Submitted for review", first-vote detail preserved, +1 pts shown
        row_open = OrientGameAnswer.objects.create(
            player=self.player, beetle=roi_open, kind=OrientGameAnswer.Kind.OPEN, expected="", choice="dorsal", points=1.0,
        )
        res_open = orient_game.result(row_open)
        self.assertEqual(res_open["headline"], "Submitted for review")
        self.assertEqual(res_open["detail"], "Submitted for review by curators.")
        self.assertEqual(res_open["points_text"], "+1 pts")
        html_open = render_to_string("beetles/includes/orient_game_result.html", {"r": res_open})
        self.assertIn("Submitted for review", html_open)
        self.assertIn("+1 pts", html_open)
        self.assertIn("Submitted for review by curators.", html_open)

        # Open vote with 0 points hides 0 pts pill
        row_open_zero = OrientGameAnswer.objects.create(
            player=self.player, beetle=self.make_roi(aspect=""), kind=OrientGameAnswer.Kind.OPEN, expected="", choice="lateral", points=0.0,
        )
        res_open_zero = orient_game.result(row_open_zero)
        self.assertEqual(res_open_zero["points_text"], "")
        html_open_zero = render_to_string("beetles/includes/orient_game_result.html", {"r": res_open_zero})
        self.assertNotIn('data-testid="og-result-points"', html_open_zero)
        self.assertNotIn("0 pts", html_open_zero)

        # Unclear hides 0 pts pill
        row_unclear = OrientGameAnswer.objects.create(
            player=self.player, beetle=self.make_roi(aspect="dorsal", validated=True),
            kind=OrientGameAnswer.Kind.CHECK, expected="dorsal", choice="unclear", points=0.0,
        )
        res_unclear = orient_game.result(row_unclear)
        self.assertEqual(res_unclear["points_text"], "")
        html_unclear = render_to_string("beetles/includes/orient_game_result.html", {"r": res_unclear})
        self.assertNotIn('data-testid="og-result-points"', html_unclear)
        self.assertNotIn("0 pts", html_unclear)

        # Skip hides 0 pts pill
        row_skip = OrientGameAnswer.objects.create(
            player=self.player, beetle=self.make_roi(aspect="dorsal", validated=True),
            kind=OrientGameAnswer.Kind.CHECK, expected="dorsal", choice="skip", points=0.0,
        )
        res_skip = orient_game.result(row_skip)
        self.assertEqual(res_skip["points_text"], "")
        html_skip = render_to_string("beetles/includes/orient_game_result.html", {"r": res_skip})
        self.assertNotIn('data-testid="og-result-points"', html_skip)
        self.assertNotIn("0 pts", html_skip)

        # Right check trims redundant detail sentence (meta <dl> already shows Your pick + Recorded aspect)
        row_right = OrientGameAnswer.objects.create(
            player=self.player, beetle=roi_check, kind=OrientGameAnswer.Kind.CHECK, expected="dorsal", choice="dorsal", correct=True, points=2.0,
        )
        res_right = orient_game.result(row_right)
        self.assertEqual(res_right["headline"], "Correct · Dorsal")
        self.assertEqual(res_right["detail"], "")
        html_right = render_to_string("beetles/includes/orient_game_result.html", {"r": res_right})
        self.assertNotIn("og-result-detail", html_right)
        self.assertIn("Your pick", html_right)
        self.assertIn("Recorded aspect", html_right)

        # Wrong check trims redundant "You picked ..." detail sentence
        row_wrong = OrientGameAnswer.objects.create(
            player=self.player, beetle=self.make_roi(aspect="dorsal", validated=True),
            kind=OrientGameAnswer.Kind.CHECK, expected="dorsal", choice="lateral", correct=False, points=-4.5,
        )
        res_wrong = orient_game.result(row_wrong)
        self.assertEqual(res_wrong["headline"], "Not quite · Dorsal")
        self.assertEqual(res_wrong["detail"], "")
        html_wrong = render_to_string("beetles/includes/orient_game_result.html", {"r": res_wrong})
        self.assertNotIn("og-result-detail", html_wrong)
        self.assertIn("Lateral", html_wrong)
        self.assertIn("Dorsal", html_wrong)

    def test_info_dialog_renders_cookie_settings_only_when_ga_configured_and_flag_omits_stale_note(self):
        roi1 = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        self.make_roi(aspect="lateral", validated=True, taxon=self.taxon)
        orient_game.clear_cache()
        self.client.force_login(self.player)

        with override_settings(GA_MEASUREMENT_ID=""):
            html_no_ga = self.client.get(reverse("orient_game")).content.decode("utf-8")
            self.assertIn(reverse("game_how"), html_no_ga)
            self.assertIn("Take walkthrough", html_no_ga)
            self.assertNotIn('data-testid="og-info-consent"', html_no_ga)

        with override_settings(GA_MEASUREMENT_ID="G-TEST12345"):
            html_ga = self.client.get(reverse("orient_game")).content.decode("utf-8")
            self.assertIn('data-testid="og-info-consent"', html_ga)
            self.assertIn("Cookie settings", html_ga)

        # Flagging an unanswered photo advances without injecting a redundant .og-note banner
        pending = OrientGameAnswer.objects.get(player=self.player, choice="")
        rep = self.client.post(
            reverse("orient_game_report_image"),
            {"id": str(pending.pk), "reason": "bad_image", "note": "Blurry"},
        )
        self.assertEqual(rep.status_code, 200)
        rep_body = rep.json()
        self.assertTrue(rep_body["advanced"])
        self.assertNotIn("og-note", rep_body["card"])
        self.assertNotIn("Here is the next one.", rep_body["card"])
        self.assertNotEqual(rep_body["q"]["id"], pending.pk)
        self.assertTrue(roi1.id)

    def test_aspect_confetti_settled_purple_check_green_open_grey(self):
        self.client.force_login(self.player)

        def post_answer(row, choice):
            resp = self.client.post(
                reverse("orient_game_answer"),
                json.dumps({"id": row.pk, "choice": choice, "seconds": 2}),
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)
            return resp.json()

        # 1. Kind.SETTLED exact player consensus match fires purple confetti
        roi_settled_exact = self.make_roi(aspect="", validated=False, taxon=self.taxon)
        row_settled_exact = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi_settled_exact,
            kind=OrientGameAnswer.Kind.SETTLED,
            expected="dorsal",
            choice="",
        )
        body_settled_exact = post_answer(row_settled_exact, "dorsal")
        self.assertIsNotNone(body_settled_exact["celebrate"])
        self.assertEqual(body_settled_exact["celebrate"]["colour"], "purple")

        # 2. Kind.SETTLED partial consensus overlap fires purple confetti
        roi_settled_partly = self.make_roi(aspect="", validated=False, taxon=self.taxon)
        row_settled_partly = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi_settled_partly,
            kind=OrientGameAnswer.Kind.SETTLED,
            expected="dorsal+lateral",
            choice="",
        )
        body_settled_partly = post_answer(row_settled_partly, "dorsal")
        self.assertIsNotNone(body_settled_partly["celebrate"])
        self.assertEqual(body_settled_partly["celebrate"]["colour"], "purple")

        # 3. Kind.SETTLED miss fires no confetti
        roi_settled_wrong = self.make_roi(aspect="", validated=False, taxon=self.taxon)
        row_settled_wrong = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi_settled_wrong,
            kind=OrientGameAnswer.Kind.SETTLED,
            expected="dorsal",
            choice="",
        )
        body_settled_wrong = post_answer(row_settled_wrong, "ventral")
        self.assertIsNone(body_settled_wrong["celebrate"])

        # 4. Kind.CHECK verified gold match fires green confetti
        roi_check = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        row_check = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi_check,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal",
            choice="",
        )
        body_check = post_answer(row_check, "dorsal")
        self.assertIsNotNone(body_check["celebrate"])
        self.assertEqual(body_check["celebrate"]["colour"], "green")

        # 5. Unsettled Kind.OPEN first vote fires neutral grey confetti
        roi_open = self.make_roi(aspect="", validated=False, taxon=self.taxon)
        row_open = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi_open,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
            choice="",
        )
        body_open = post_answer(row_open, "lateral")
        self.assertIsNotNone(body_open["celebrate"])
        self.assertEqual(body_open["celebrate"]["colour"], "grey")


class AspectJsRuntimeStandardizationTests(SimpleTestCase):
    """Node.js VM runtime tests verifying interactive JS behaviors across all Stream B items."""

    def test_orient_game_js_runtime_behaviors(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary not available")

        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const { ogJs } = JSON.parse(fs.readFileSync(0, "utf8"));

let nowMs = 10000;
const timers = [];
function fakeSetTimeout(fn, delay) {
  const id = timers.length + 1;
  timers.push({ id, fn, delay: delay || 0, cleared: false });
  return id;
}
function fakeClearTimeout(id) {
  const t = timers.find((x) => x.id === id);
  if (t) t.cleared = true;
}
function flushTimers() {
  for (const t of timers.slice()) {
    if (!t.cleared) {
      t.cleared = true;
      t.fn();
    }
  }
}

function makeClassList(initial) {
  const set = new Set((initial || "").split(/\s+/).filter(Boolean));
  return {
    add(...cs) { cs.forEach((c) => { if (c) set.add(c); }); },
    remove(...cs) { cs.forEach((c) => set.delete(c)); },
    toggle(c, f) {
      if (f === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (f) set.add(c); else set.delete(c);
      return Boolean(f);
    },
    contains(c) { return set.has(c); },
    [Symbol.iterator]() { return set.values(); },
  };
}

function makeEl(tag, attrs, parent) {
  const dataset = {};
  const rawAttrs = Object.assign({}, attrs || {});
  for (const [k, v] of Object.entries(rawAttrs)) {
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
      dataset[camel] = String(v);
    }
  }
  const el = {
    tagName: tag.toUpperCase(),
    id: rawAttrs.id || "",
    attrs: rawAttrs,
    dataset,
    className: rawAttrs.class || "",
    classList: makeClassList(rawAttrs.class || ""),
    textContent: rawAttrs.text || "",
    value: rawAttrs.value || "100",
    hidden: Boolean(rawAttrs.hidden),
    disabled: Boolean(rawAttrs.disabled),
    open: Boolean(rawAttrs.open),
    src: rawAttrs.src || "",
    alt: "",
    complete: Boolean(rawAttrs.complete),
    naturalWidth: rawAttrs.naturalWidth || 0,
    naturalHeight: rawAttrs.naturalHeight || 0,
    offsetWidth: 100,
    focused: false,
    children: [],
    parentNode: null,
    parentElement: null,
    style: {
      _p: {},
      transform: "",
      transition: "",
      aspectRatio: "",
      width: "",
      setProperty(k, v) { this._p[k] = String(v); },
      getPropertyValue(k) { return this._p[k] || ""; },
    },
    _cap: {},
    _bub: {},
    getAttribute(k) { return k === "id" ? (this.id || null) : (k in this.attrs ? String(this.attrs[k]) : null); },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === "id") this.id = String(v);
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
        this.dataset[camel] = String(v);
      }
      if (k === "open") this.open = true;
    },
    removeAttribute(k) {
      delete this.attrs[k];
      if (k === "open") this.open = false;
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
        delete this.dataset[camel];
      }
    },
    hasAttribute(k) { return k in this.attrs; },
    addEventListener(type, fn, capture) {
      const map = capture ? this._cap : this._bub;
      (map[type] = map[type] || []).push(fn);
    },
    removeEventListener(type, fn, capture) {
      const map = capture ? this._cap : this._bub;
      if (!map[type]) return;
      map[type] = map[type].filter((f) => f !== fn);
    },
    setPointerCapture() {},
    scrollIntoView() {},
    focus() { this.focused = true; doc.activeElement = this; },
    blur() { this.focused = false; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 300 }; },
    contains(other) {
      let c = other;
      while (c) {
        if (c === this) return true;
        c = c.parentNode;
      }
      return false;
    },
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((p) => {
        if (!p) return false;
        if (p.startsWith("#")) return this.id === p.slice(1);
        if (p.startsWith(".")) return this.classList.contains(p.slice(1)) || this.className.split(/\s+/).includes(p.slice(1));
        if (p.startsWith("[") && p.endsWith("]")) {
          const inner = p.slice(1, -1);
          const eq = inner.indexOf("=");
          if (eq === -1) return inner in this.attrs || inner.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase()) in this.dataset;
          const k = inner.slice(0, eq);
          const v = inner.slice(eq + 1).replace(/^['"]|['"]$/g, "");
          if (k.startsWith("data-")) {
            const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
            if (camel in this.dataset) return String(this.dataset[camel]) === v;
          }
          return String(this.attrs[k] || "") === v;
        }
        return this.tagName.toLowerCase() === p.toLowerCase();
      });
    },
    closest(sel) {
      let c = this;
      while (c) {
        if (c.matches(sel)) return c;
        c = c.parentNode;
      }
      return null;
    },
    append(...nodes) {
      nodes.forEach((n) => { n.parentNode = this; n.parentElement = this; this.children.push(n); });
    },
    appendChild(n) { n.parentNode = this; n.parentElement = this; this.children.push(n); return n; },
    removeChild(n) {
      this.children = this.children.filter((c) => c !== n);
      n.parentNode = null;
      n.parentElement = null;
      return n;
    },
    prepend(n) { n.parentNode = this; n.parentElement = this; this.children.unshift(n); },
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
    replaceWith(n) {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) {
        n.parentNode = this.parentNode;
        n.parentElement = this.parentNode;
        this.parentNode.children[idx] = n;
      }
    },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode = null;
      this.parentElement = null;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const ch of n.children) {
          if (ch.matches(sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };
  if (tag === "dialog") {
    el.showModal = () => { el.open = true; };
    el.close = () => { el.open = false; };
  }
  if (parent) parent.appendChild(el);
  return el;
}

const doc = makeEl("#document");
doc.cookie = "csrftoken=tok";
doc.activeElement = null;
const byId = {};
function reg(el) { if (el.id) byId[el.id] = el; return el; }

function dispatch(target, type, extra) {
  const path = [];
  let cur = target;
  while (cur) {
    path.unshift(cur);
    cur = cur.parentNode;
  }
  const ev = Object.assign({
    type,
    target,
    button: 0,
    pointerId: 1,
    pointerType: "mouse",
    clientX: 200,
    clientY: 150,
    deltaY: 0,
    deltaMode: 0,
    timeStamp: nowMs,
    defaultPrevented: false,
    _stopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this._stopped = true; },
  }, extra || {});
  for (const node of path) {
    if (ev._stopped) break;
    for (const fn of (node._cap[type] || []).slice()) fn(ev);
  }
  for (let i = path.length - 1; i >= 0; i -= 1) {
    if (ev._stopped) break;
    for (const fn of (path[i]._bub[type] || []).slice()) fn(ev);
  }
  return ev;
}

const shell = reg(makeEl("div", {
  id: "og-shell",
  "data-next-url": "/game/orientation/next/",
  "data-answer-url": "/game/orientation/answer/",
  "data-report-url": "/game/orientation/report-image/",
  "data-home-url": "/game/",
}, doc));
const chipEl = reg(makeEl("span", { id: "og-chip", class: "og-chip" }, shell));
const chipFlame = reg(makeEl("i", { id: "og-chip-flame" }, chipEl));
const chipText = reg(makeEl("span", { id: "og-chip-text" }, chipEl));
const chipCheck = reg(makeEl("i", { id: "og-chip-check", hidden: true }, chipEl));
const toastsEl = reg(makeEl("div", { id: "og-toasts" }, shell));

const card = reg(makeEl("div", { id: "og-card" }, shell));
const reviewEl = reg(makeEl("div", { id: "og-review", class: "og-previous-page", hidden: true }, shell));
const reviewHead = makeEl("div", { class: "og-previous-head" }, reviewEl);
const reviewClose = reg(makeEl("button", { id: "og-review-close", "data-og-review-return": "" }, reviewHead));
const reviewBody = reg(makeEl("div", { id: "og-review-body", class: "og-previous-body" }, reviewEl));

const infoDlg = reg(makeEl("dialog", { id: "og-info-dialog" }, shell));
const walkthroughBtn = makeEl("button", { "data-og-walkthrough": "" }, infoDlg);
const consentBtn = makeEl("button", { "data-open-consent": "" }, infoDlg);

const lbDlg = reg(makeEl("dialog", { id: "og-lightbox", class: "og-dialog og-lightbox" }, shell));
const lbClose = makeEl("button", { "data-og-lightbox-close": "" }, lbDlg);
const lbFrame = makeEl("div", { class: "og-lightbox-body", "data-og-lb-frame": "" }, lbDlg);
const lbCanvas = reg(makeEl("div", { id: "og-lightbox-canvas", "data-og-lb-canvas": "" }, lbFrame));
const lbImg = reg(makeEl("img", { id: "og-lightbox-img" }, lbCanvas));
const lbReset = makeEl("button", { "data-og-lb-reset": "", hidden: true }, lbFrame);
const lbLightToggle = reg(makeEl("button", { id: "og-lb-light-toggle", "data-og-lb-light-toggle": "" }, lbDlg));
const lbLightPanel = reg(makeEl("div", { id: "og-lb-light-panel", "data-og-lb-light-panel": "", hidden: true }, lbDlg));
const lbBrightness = makeEl("input", { "data-og-brightness": "", value: "100" }, lbLightPanel);
const lbContrast = makeEl("input", { "data-og-contrast": "", value: "100" }, lbLightPanel);
const lbTax = reg(makeEl("div", { id: "og-lb-taxonomy", hidden: true }, lbDlg));

function buildDom(container, token) {
  container.children = [];
  if (!token) return;
  if (token.startsWith("Q:")) {
    const rid = token.slice(2);
    const st = makeEl("div", { class: "og-stage", "data-og-phase": "question", "data-row-id": rid, "data-crop-small": "/s" + rid, "data-crop-large": "/l" + rid }, container);
    const frame = makeEl("div", { class: "og-photo-frame", "data-og-frame": "" }, st);
    const canvas = makeEl("div", { class: "og-photo-canvas", "data-og-canvas": "" }, frame);
    makeEl("img", { class: "og-photo-img", "data-og-img": "", src: "/s" + rid, "data-src-large": "/l" + rid, complete: true, naturalWidth: 300, naturalHeight: 600 }, canvas);
    makeEl("button", { "data-og-zoom-reset": "", hidden: true }, frame);
    makeEl("button", { "data-og-expand": "" }, frame);
    makeEl("button", { "data-og-flag-open": "" }, frame);
    makeEl("button", { "data-og-light-toggle": "" }, st);
    const lp = makeEl("div", { id: "og-light-panel", "data-og-light-panel": "", hidden: true }, st);
    makeEl("input", { "data-og-brightness": "", value: "100" }, lp);
    const form = makeEl("form", { class: "og-panel", "data-og-form": "answer" }, st);
    const body = makeEl("div", { class: "og-panel-body" }, form);
    makeEl("p", { class: "og-error", "data-og-error": "", hidden: true }, body);
    const choices = makeEl("div", { class: "og-choices" }, body);
    makeEl("button", { class: "og-choice-btn", "data-choice": "dorsal", "data-shortcut": "1" }, choices);
    makeEl("button", { class: "og-choice-btn", "data-choice": "unclear", "data-shortcut": "6" }, choices);
    const foot = makeEl("div", { class: "og-panel-foot" }, form);
    makeEl("button", { type: "button", "data-choice": "skip" }, foot);
    makeEl("button", { type: "button", "data-og-back": "", disabled: true, "aria-disabled": "true" }, foot);
    makeEl("button", { type: "submit", "data-testid": "og-submit", disabled: true }, foot);
  } else if (token.startsWith("R:")) {
    const rid = token.slice(2);
    const st = makeEl("div", { class: "og-stage", "data-og-phase": "result", "data-row-id": rid, "data-crop-small": "/s" + rid, "data-crop-large": "/l" + rid }, container);
    const frame = makeEl("div", { class: "og-photo-frame", "data-og-frame": "" }, st);
    const canvas = makeEl("div", { class: "og-photo-canvas", "data-og-canvas": "" }, frame);
    makeEl("img", { class: "og-photo-img", "data-og-img": "", src: "/s" + rid, "data-src-large": "/l" + rid, complete: true, naturalWidth: 600, naturalHeight: 300 }, canvas);
    makeEl("button", { "data-og-zoom-reset": "", hidden: true }, frame);
    makeEl("button", { "data-og-expand": "" }, frame);
    makeEl("button", { "data-og-flag-open": "" }, frame);
    makeEl("button", { "data-og-light-toggle": "" }, st);
    const lp = makeEl("div", { id: "og-light-panel", "data-og-light-panel": "", hidden: true }, st);
    makeEl("input", { "data-og-brightness": "", value: "100" }, lp);
    const panel = makeEl("div", { class: "og-panel" }, st);
    const body = makeEl("div", { class: "og-panel-body" }, panel);
    makeEl("p", { class: "og-error", "data-og-error": "", hidden: true }, body);
    const foot = makeEl("div", { class: "og-panel-foot" }, panel);
    makeEl("button", { type: "button", "data-og-back": "", disabled: true, "aria-disabled": "true" }, foot);
    makeEl("button", { type: "button", "data-og-next": "" }, foot);
  } else if (token === "EMPTY") {
    const empty = makeEl("div", { class: "og-empty" }, container);
    makeEl("a", { href: "/game/", "data-game-exit": "", "data-testid": "og-empty-exit" }, empty);
  }
}

[card, reviewBody].forEach((host) => {
  Object.defineProperty(host, "innerHTML", {
    get() { return this._html || ""; },
    set(v) { this._html = v; buildDom(this, v); },
  });
});
card.innerHTML = "Q:1";

doc.getElementById = (id) => byId[id] || null;
doc.querySelector = (sel) => {
  if (sel === 'meta[name="csrf-token"]') return { content: "tok" };
  if (sel === "dialog[open]") return [lbDlg, infoDlg].find((d) => d.open) || null;
  return doc.querySelectorAll(sel)[0] || null;
};
doc.createElement = (t) => makeEl(t);
doc.dispatchEvent = () => true;

const recordedAnswers = [];
const shownToasts = [];
let exitModalOpens = 0;
let tourOpens = 0;
let failNextOnce = false;
let nextId = 1;

const win = {
  innerWidth: 400,
  location: { href: "http://testserver/game/orientation/", origin: "http://testserver" },
  matchMedia: () => ({ matches: true }),
  addEventListener() {},
  GameProgressPopover: {
    recordAnswer(v) { recordedAnswers.push(v); },
    update() {},
  },
  GamePopups: {
    show(ev) { shownToasts.push(ev); },
    showAll() {},
  },
  GameExitModal: {
    open() { exitModalOpens += 1; },
  },
  gameTour: {
    open() { tourOpens += 1; },
  },
  FlagRoiModal: {
    open(cfg) {
      if (cfg.payload.id === "2") {
        nextId = 3;
        cfg.onSuccess({ ok: true, advanced: true, card: "Q:3" });
      } else {
        cfg.onSuccess({ ok: true, advanced: false });
      }
    },
  },
};

function fakeFetch(url, opts) {
  const body = JSON.parse((opts && opts.body) || "{}");
  if (url.includes("/next/")) {
    if (failNextOnce) {
      failNextOnce = false;
      return Promise.reject(new Error("offline"));
    }
    nextId += 1;
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ card: "Q:" + nextId }) });
  }
  if (url.includes("/answer/")) {
    if (body.choice === "skip") {
      nextId += 1;
      return Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({
          skipped: true,
          skipped_card: "R:" + body.id,
          result: { id: Number(body.id), verdict: "skip", points: 0 },
          card: "Q:" + nextId,
        }),
      });
    }
    if (body.choice === "unclear") {
      return Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({
          skipped: false,
          result: { id: Number(body.id), verdict: "unclear", points: 0 },
          card: "R:" + body.id,
          chip: { today: 19, goal: 20, goal_met: false, streak: 2, streak_step: "none" },
        }),
      });
    }
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        skipped: false,
        result: { id: Number(body.id), verdict: "right", points: 2 },
        card: "R:" + body.id,
        chip: { today: 20, goal: 20, goal_met: true, streak: 3, streak_step: "fair" },
      }),
    });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
}

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, JSON, URL,
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  setTimeout: fakeSetTimeout,
  clearTimeout: fakeClearTimeout,
  getComputedStyle: () => ({ display: "flex", gridTemplateColumns: "" }),
  Image: class { set src(_v) {} },
  fetch: fakeFetch,
  document: doc,
  window: win,
};
vm.runInNewContext(ogJs, sandbox);

function flushMicrotasks() {
  return new Promise((r) => setImmediate(r)).then(() => new Promise((r) => setImmediate(r)));
}

(async () => {
  const out = {};

  // 1. B2-standalone: portrait aspect synced from naturalWidth/naturalHeight (300/600 = 0.5)
  const qFrame = card.querySelector("[data-og-frame]");
  const qCanvas = card.querySelector("[data-og-canvas]");
  out.portraitArSynced = qFrame.style.getPropertyValue("--og-ar") === "0.5" && qCanvas.style.aspectRatio === "0.5";

  // 2. #10: Opening stage lighting panel auto-focuses Brightness slider
  const qLightBtn = card.querySelector("[data-og-light-toggle]");
  const qBrightness = card.querySelector("[data-og-brightness]");
  dispatch(qLightBtn, "click");
  out.stageLightFocusesBrightness = qBrightness.focused === true;
  dispatch(qLightBtn, "click");

  // 3. #11: Single-clicking question photo opens lightbox (after tap delay), while zoom + drag does NOT open it
  dispatch(qFrame, "pointerdown", { clientX: 200, clientY: 150 });
  dispatch(qFrame, "pointerup", { clientX: 200, clientY: 150 });
  dispatch(qFrame, "click", { clientX: 200, clientY: 150 });
  flushTimers();
  out.questionClickOpensLightbox = lbDlg.open === true && lbImg.src === "/l1";
  dispatch(lbClose, "click");

  // Zoom question photo via double-click, drag it, and verify click after drag does NOT open lightbox
  nowMs += 500;
  dispatch(qFrame, "dblclick", { clientX: 200, clientY: 150 });
  const stageZoomed25 = qFrame.classList.contains("is-zoomed") && qCanvas.style.transform.includes("scale(2.5)");
  dispatch(qFrame, "pointerdown", { pointerId: 2, clientX: 200, clientY: 150 });
  dispatch(qFrame, "pointermove", { pointerId: 2, clientX: 240, clientY: 170 });
  dispatch(qFrame, "pointerup", { pointerId: 2, clientX: 240, clientY: 170 });
  dispatch(qFrame, "click", { clientX: 240, clientY: 170 });
  flushTimers();
  out.stageZoomAndDragDoesNotOpenLightbox = stageZoomed25 && lbDlg.open === false;
  dispatch(card.querySelector("[data-og-zoom-reset]"), "click");
  // Re-open lightbox via expand for lightbox gesture tests
  dispatch(card.querySelector("[data-og-expand]"), "click");

  // 4. #11: Inside lightbox, single-clicking photo does NOT zoom; double-tap toggles 2.5x; wheel uses exp(-dy*0.002)
  nowMs += 500;
  dispatch(lbFrame, "click", { clientX: 200, clientY: 150 });
  out.lbSingleClickNoZoom = !lbFrame.classList.contains("is-zoomed");

  nowMs += 100;
  dispatch(lbFrame, "click", { clientX: 200, clientY: 150 });
  out.lbDoubleTapZooms25 = lbFrame.classList.contains("is-zoomed") && lbCanvas.style.transform.includes("scale(2.5)");

  // Tight pan clamping (no +24px overscroll slack): at scale=2.5 on 400x300, maxX = 400*(1.5)/2 = 300
  dispatch(lbFrame, "pointerdown", { pointerId: 1, clientX: 200, clientY: 150 });
  dispatch(lbFrame, "pointermove", { pointerId: 1, clientX: 900, clientY: 900 });
  dispatch(lbFrame, "pointerup", { pointerId: 1, clientX: 900, clientY: 900 });
  out.tightPanClampNoSlack = lbCanvas.style.transform.includes("translate3d(300px, 225px, 0)");

  // Reset via double-tap (after post-drag tick clears moved flag)
  flushTimers();
  nowMs += 500;
  dispatch(lbFrame, "pointerdown", { pointerId: 3, clientX: 200, clientY: 150 });
  dispatch(lbFrame, "pointerup", { pointerId: 3, clientX: 200, clientY: 150 });
  dispatch(lbFrame, "click", { clientX: 200, clientY: 150 });
  nowMs += 100;
  dispatch(lbFrame, "pointerdown", { pointerId: 3, clientX: 200, clientY: 150 });
  dispatch(lbFrame, "pointerup", { pointerId: 3, clientX: 200, clientY: 150 });
  dispatch(lbFrame, "click", { clientX: 200, clientY: 150 });
  out.lbDoubleTapResets = !lbFrame.classList.contains("is-zoomed");

  // Smooth exponential wheel zoom: dy = -100 -> exp(0.2) ~= 1.2214
  dispatch(lbFrame, "wheel", { deltaY: -100, deltaMode: 0, clientX: 200, clientY: 150 });
  const mScale = lbCanvas.style.transform.match(/scale\(([^)]+)\)/);
  const wheelScale = mScale ? Number(mScale[1]) : 1;
  out.smoothExpWheelZoom = Math.abs(wheelScale - Math.exp(0.2)) < 0.001;
  dispatch(lbReset, "click");

  // 5. B5c + #10: Lightbox lighting auto-focuses brightness; clicking photo or backdrop closes popover
  dispatch(lbLightToggle, "click");
  out.lbLightFocusesBrightness = !lbLightPanel.hidden && lbBrightness.focused === true;
  dispatch(lbImg, "pointerdown");
  dispatch(lbImg, "click");
  out.lbPhotoClickClosesLightPopover = lbLightPanel.hidden === true && lbDlg.open === true;

  dispatch(lbLightToggle, "click");
  dispatch(lbDlg, "pointerdown");
  dispatch(lbDlg, "click");
  out.lbBackdropClickClosesLightPopoverFirst = lbLightPanel.hidden === true && lbDlg.open === true;

  // Clicking dark backdrop when popover is closed closes lightbox
  dispatch(lbDlg, "pointerdown");
  dispatch(lbDlg, "click");
  out.lbBackdropClickClosesLightbox = lbDlg.open === false;

  // 6. #11: Touch swipe-down inside lightbox closes it
  dispatch(card.querySelector("[data-og-expand]"), "click");
  nowMs += 500;
  dispatch(lbFrame, "pointerdown", { pointerType: "touch", pointerId: 9, clientX: 200, clientY: 100, timeStamp: nowMs });
  nowMs += 100;
  dispatch(lbFrame, "pointerup", { pointerType: "touch", pointerId: 9, clientX: 200, clientY: 220, timeStamp: nowMs });
  out.lbTouchSwipeDownCloses = lbDlg.open === false;
  flushTimers();

  // 7. #21 + #24: Skip does NOT populate Previous history, and calls recordAnswer(false)
  dispatch(card.querySelector("[data-choice='skip']"), "click");
  await flushMicrotasks();
  out.skipExcludedFromHistory = card.querySelector("[data-og-back]").disabled === true;
  out.skipRecordedFalse = recordedAnswers[0] === false;

  // 8. #21: Flagging unanswered primary photo (Q:2 -> Q:3) emits unified Photo flagged toast
  dispatch(card.querySelector("[data-og-flag-open]"), "click");
  out.primaryFlagEmitsToast = shownToasts.length === 1
    && shownToasts[0].title === "Photo flagged"
    && shownToasts[0].text === "Sent to curators for review.";

  // 9. #21: Unclear calls recordAnswer(false) (never inflates session/combo!)
  dispatch(card.querySelector("[data-choice='unclear']"), "click");
  dispatch(card.querySelector("[data-og-form='answer']"), "submit");
  await flushMicrotasks();
  out.unclearRecordedFalse = recordedAnswers[1] === false;

  // 10. B5e + #5: Answer Q:3 (unclear -> R:3), advance to Q:4, then answer Q:4 (dorsal -> R:4, crosses goal -> .pop!)
  // Fail prefetch AND Next so R:4 displays inline error with Retry button, then clicking Retry loads Q:5!
  nowMs += 1000;
  dispatch(card.querySelector("[data-og-next]"), "click");
  await flushMicrotasks();

  // Now on Q:4: answer dorsal -> crosses daily goal (chip.pop!) -> fail prefetchNext on mountCard
  failNextOnce = true;
  dispatch(card.querySelector("[data-choice='dorsal']"), "click");
  dispatch(card.querySelector("[data-og-form='answer']"), "submit");
  await flushMicrotasks();
  out.goalCrossedTriggersPop = chipEl.classList.contains("is-lit") && chipEl.classList.contains("pop");
  out.normalAnswerRecordedTrue = recordedAnswers[recordedAnswers.length - 1] === true;

  // Now on R:4: fail Next click -> shows error with Retry button
  failNextOnce = true;
  nowMs += 1000;
  dispatch(card.querySelector("[data-og-next]"), "click");
  await flushMicrotasks();
  const retryBtn = card.querySelector("[data-testid='og-retry']");
  out.resultNetworkErrorShowsRetry = Boolean(retryBtn) && retryBtn.textContent === "Retry" && !card.querySelector("[data-og-error]").hidden;

  // Clicking Retry loads the next question (Q:5) cleanly!
  dispatch(retryBtn, "click");
  await flushMicrotasks();
  const afterRetryStage = card.querySelector(".og-stage");
  out.retryRecoversNext = Boolean(afterRetryStage) && afterRetryStage.dataset.ogPhase === "question" && afterRetryStage.dataset.rowId === "5";

  // 11. #22: Previous opens full-viewport #og-review overlay, top-left X closes Previous (not Exit!), Back to game focused
  dispatch(card.querySelector("[data-og-back]"), "click");
  const revReturn = reviewEl.querySelector("[data-testid='og-review-return']");
  out.prevOpenedWithBodyAndFocus = !reviewEl.hidden
    && Boolean(reviewBody.querySelector(".og-stage"))
    && Boolean(revReturn)
    && revReturn.focused === true
    && exitModalOpens === 0;
  // L, Q, R shortcuts work inside full-viewport #og-review, and Escape closes lighting before closing Previous
  dispatch(doc, "keydown", { key: "l", repeat: false });
  const revLightPanel = reviewBody.querySelector("[data-og-light-panel]");
  const revLightOpened = Boolean(revLightPanel) && revLightPanel.hidden === false;
  dispatch(doc, "keydown", { key: "Escape", repeat: false });
  const escClosedRevLightOnly = Boolean(revLightPanel) && revLightPanel.hidden === true && reviewEl.hidden === false;
  dispatch(doc, "keydown", { key: "q", repeat: false });
  const qOpenedLbInReview = lbDlg.open === true;
  dispatch(doc, "keydown", { key: "q", repeat: false });
  const qClosedLbInReview = lbDlg.open === false;
  dispatch(doc, "keydown", { key: "r", repeat: false });
  const rFlaggedInReview = Boolean(reviewBody.querySelector("[data-testid='og-flagged-note']"));
  out.prevShortcutsWork = revLightOpened && escClosedRevLightOnly && qOpenedLbInReview && qClosedLbInReview && rFlaggedInReview;

  dispatch(reviewClose, "click");
  out.prevHeaderXClosesReviewNotExit = reviewEl.hidden === true && exitModalOpens === 0;

  // 12. #3: Info dialog Take walkthrough closes dialog and opens gameTour; Cookie settings closes dialog
  infoDlg.showModal();
  dispatch(walkthroughBtn, "click");
  out.walkthroughClosesDialogAndOpensTour = infoDlg.open === false && tourOpens === 1;
  infoDlg.showModal();
  dispatch(consentBtn, "click");
  out.consentClosesInfoDialog = infoDlg.open === false;

  // 13. #5: Empty-state Exit button routes through GameExitModal
  card.innerHTML = "EMPTY";
  dispatch(card.querySelector("[data-testid='og-empty-exit']"), "click");
  out.emptyExitRoutesThroughRecap = exitModalOpens === 1;

  process.stdout.write(JSON.stringify(out));
})();
"""
        with tempfile.NamedTemporaryFile("w", suffix=".cjs", delete=False, encoding="utf-8") as fh:
            fh.write(harness)
            path = fh.name
        try:
            proc = subprocess.run(
                [node, path],
                input=json.dumps({"ogJs": og_js}),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode != 0:
                self.fail(
                    f"Node Aspect UI standardization test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
                )
            res = json.loads(proc.stdout.strip())
        finally:
            Path(path).unlink(missing_ok=True)

        for key, val in res.items():
            with self.subTest(check=key):
                self.assertTrue(val, f"Expected {key}=True, got full result: {res}")

    def test_orient_focus_safety_popover_close_and_standalone_popstate_layers(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary not available")

        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")
        exit_js = (STATIC_JS / "game_exit_modal.js").read_text(encoding="utf-8")
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const { ogJs, exitJs } = JSON.parse(fs.readFileSync(0, "utf8"));

let nowMs = 10000;
const winListeners = {};

function makeClassList(initial) {
  const set = new Set((initial || "").split(/\s+/).filter(Boolean));
  return {
    add(...cs) { cs.forEach((c) => { if (c) set.add(c); }); },
    remove(...cs) { cs.forEach((c) => set.delete(c)); },
    toggle(c, f) {
      if (f === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (f) set.add(c); else set.delete(c);
      return Boolean(f);
    },
    contains(c) { return set.has(c); },
    [Symbol.iterator]() { return set.values(); },
  };
}

const byId = {};
function makeEl(tag, attrs, parent) {
  const rawAttrs = Object.assign({}, attrs || {});
  const dataset = {};
  for (const [k, v] of Object.entries(rawAttrs)) {
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
      dataset[camel] = String(v);
    }
  }
  const el = {
    tagName: tag.toUpperCase(),
    id: rawAttrs.id || "",
    attrs: rawAttrs,
    dataset,
    className: rawAttrs.class || "",
    classList: makeClassList(rawAttrs.class || ""),
    textContent: rawAttrs.text || "",
    value: rawAttrs.value || "100",
    hidden: Boolean(rawAttrs.hidden),
    disabled: Boolean(rawAttrs.disabled),
    open: Boolean(rawAttrs.open),
    src: rawAttrs.src || "",
    alt: "",
    href: rawAttrs.href || "",
    complete: true,
    naturalWidth: 400,
    naturalHeight: 300,
    offsetWidth: 100,
    children: [],
    parentNode: null,
    parentElement: null,
    style: {
      _p: {},
      transform: "",
      transition: "",
      aspectRatio: "",
      width: "",
      setProperty(k, v) { this._p[k] = String(v); },
      getPropertyValue(k) { return this._p[k] || ""; },
    },
    _cap: {},
    _bub: {},
    getAttribute(k) { return k === "id" ? (this.id || null) : (k in this.attrs ? String(this.attrs[k]) : null); },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === "id") { this.id = String(v); byId[this.id] = this; }
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
        this.dataset[camel] = String(v);
      }
      if (k === "open") this.open = true;
    },
    removeAttribute(k) {
      delete this.attrs[k];
      if (k === "open") this.open = false;
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
        delete this.dataset[camel];
      }
    },
    hasAttribute(k) { return k in this.attrs; },
    addEventListener(type, fn, capture) {
      const map = capture ? this._cap : this._bub;
      (map[type] = map[type] || []).push(fn);
    },
    removeEventListener(type, fn, capture) {
      const map = capture ? this._cap : this._bub;
      if (!map[type]) return;
      map[type] = map[type].filter((f) => f !== fn);
    },
    click() { dispatch(this, "click"); },
    focus() { doc.activeElement = this; },
    blur() {},
    scrollIntoView() {},
    setPointerCapture() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 300 }; },
    contains(other) {
      let c = other;
      while (c) {
        if (c === this) return true;
        c = c.parentNode;
      }
      return false;
    },
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((p) => {
        if (!p) return false;
        if (p === "dialog[open]") return this.tagName === "DIALOG" && Boolean(this.open);
        if (p.startsWith("#")) return this.id === p.slice(1);
        if (p.startsWith(".")) return this.classList.contains(p.slice(1)) || this.className.split(/\s+/).includes(p.slice(1));
        if (p.startsWith("[") && p.endsWith("]")) {
          const inner = p.slice(1, -1);
          const eq = inner.indexOf("=");
          if (eq === -1) return inner in this.attrs || inner.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase()) in this.dataset;
          const k = inner.slice(0, eq);
          const v = inner.slice(eq + 1).replace(/^['"]|['"]$/g, "");
          if (k.startsWith("data-")) {
            const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
            if (camel in this.dataset) return String(this.dataset[camel]) === v;
          }
          return String(this.attrs[k] || "") === v;
        }
        const m = p.match(/^([a-z]+)\[([^\]]+)\]$/i);
        if (m) return this.tagName.toLowerCase() === m[1].toLowerCase() && this.matches("[" + m[2] + "]");
        return this.tagName.toLowerCase() === p.toLowerCase();
      });
    },
    closest(sel) {
      let c = this;
      while (c) {
        if (c.matches(sel)) return c;
        c = c.parentNode;
      }
      return null;
    },
    append(...nodes) {
      nodes.forEach((n) => {
        if (!n || typeof n === "string") return;
        n.parentNode = this; n.parentElement = this; this.children.push(n);
      });
    },
    appendChild(n) { n.parentNode = this; n.parentElement = this; this.children.push(n); return n; },
    removeChild(n) {
      this.children = this.children.filter((c) => c !== n);
      n.parentNode = null; n.parentElement = null;
      return n;
    },
    prepend(n) { n.parentNode = this; n.parentElement = this; this.children.unshift(n); },
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
    replaceWith(n) {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) { n.parentNode = this.parentNode; n.parentElement = this.parentNode; this.parentNode.children[idx] = n; }
    },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode = null; this.parentElement = null;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const ch of n.children) {
          if (ch.matches(sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };
  if (tag === "dialog") {
    el.showModal = () => { el.open = true; };
    el.close = () => { el.open = false; };
  }
  if (el.id) byId[el.id] = el;
  if (parent) parent.appendChild(el);
  return el;
}

const doc = makeEl("#document");
doc.cookie = "csrftoken=tok";
doc.readyState = "complete";
doc.activeElement = null;
doc.body = makeEl("body", {}, doc);

function dispatch(target, type, extra) {
  const path = [];
  let cur = target;
  while (cur) { path.unshift(cur); cur = cur.parentNode; }
  const ev = Object.assign({
    type,
    target,
    button: 0,
    pointerId: 1,
    pointerType: "mouse",
    clientX: 200,
    clientY: 150,
    timeStamp: nowMs,
    repeat: false,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    defaultPrevented: false,
    _stopped: false,
    _immStopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this._stopped = true; },
    stopImmediatePropagation() { this._stopped = true; this._immStopped = true; },
  }, extra || {});
  for (const node of path) {
    if (ev._stopped) break;
    for (const fn of (node._cap[type] || []).slice()) {
      fn(ev);
      if (ev._immStopped) break;
    }
  }
  for (let i = path.length - 1; i >= 0; i -= 1) {
    if (ev._stopped) break;
    for (const fn of (path[i]._bub[type] || []).slice()) {
      fn(ev);
      if (ev._immStopped) break;
    }
  }
  return ev;
}

const shell = makeEl("div", {
  id: "og-shell",
  "data-next-url": "/game/orientation/next/",
  "data-answer-url": "/game/orientation/answer/",
  "data-report-url": "/game/orientation/report-image/",
  "data-home-url": "/game/",
  "data-exit-url": "/game/api/exit/",
}, doc.body);

const exitLink = makeEl("a", { id: "og-exit", href: "/game/" }, shell);
const progressBtn = makeEl("button", { id: "og-progress-btn", "aria-controls": "progress-pop", "aria-expanded": "false" }, shell);
const infoBtn = makeEl("button", { id: "og-info-btn" }, shell);
const progressPop = makeEl("div", { id: "progress-pop", class: "hidden" }, shell);
const tourEl = makeEl("div", { id: "tour", class: "hidden" }, doc.body);
const modePicker = makeEl("dialog", { id: "game-mode-picker" }, shell);

const card = makeEl("div", { id: "og-card" }, shell);
const reviewEl = makeEl("div", { id: "og-review", class: "og-previous-page", hidden: true }, shell);
const reviewHead = makeEl("div", { class: "og-previous-head" }, reviewEl);
makeEl("button", { id: "og-review-close", "data-og-review-return": "" }, reviewHead);
const reviewBody = makeEl("div", { id: "og-review-body", class: "og-previous-body" }, reviewEl);

const lbDlg = makeEl("dialog", { id: "og-lightbox", class: "og-dialog og-lightbox" }, shell);
makeEl("button", { "data-og-lightbox-close": "" }, lbDlg);
const lbFrame = makeEl("div", { class: "og-lightbox-body", "data-og-lb-frame": "" }, lbDlg);
const lbCanvas = makeEl("div", { id: "og-lightbox-canvas", "data-og-lb-canvas": "" }, lbFrame);
makeEl("img", { id: "og-lightbox-img" }, lbCanvas);
makeEl("button", { "data-og-lb-reset": "", hidden: true }, lbFrame);
makeEl("button", { id: "og-lb-light-toggle", "data-og-lb-light-toggle": "" }, lbDlg);
const lbLightPanel = makeEl("div", { id: "og-lb-light-panel", "data-og-lb-light-panel": "", hidden: true }, lbDlg);
makeEl("input", { "data-og-brightness": "", value: "100" }, lbLightPanel);
makeEl("input", { "data-og-contrast": "", value: "100" }, lbLightPanel);
const lbTax = makeEl("div", { id: "og-lb-taxonomy", hidden: true }, lbDlg);

const recapDlg = makeEl("dialog", { id: "recap", "data-exit-url": "/game/api/exit/", "data-home-url": "/game/" }, shell);
makeEl("h2", { id: "recap-title" }, recapDlg);
makeEl("p", { id: "recap-sub" }, recapDlg);
makeEl("div", { id: "recap-stats" }, recapDlg);
makeEl("div", { id: "recap-badges" }, recapDlg);
makeEl("p", { id: "recap-empty" }, recapDlg);
makeEl("p", { id: "recap-err", class: "hidden" }, recapDlg);
makeEl("button", { id: "recap-more" }, recapDlg);
makeEl("button", { id: "recap-learn", class: "hidden" }, recapDlg);
makeEl("a", { id: "recap-home", href: "/game/" }, recapDlg);
const lossDlg = makeEl("dialog", { id: "recap-losses-dialog" }, shell);
makeEl("div", { id: "recap-losses-body" }, lossDlg);

function buildDom(container, token) {
  container.children = [];
  if (!token) return;
  if (token.startsWith("Q:")) {
    const rid = token.slice(2);
    const st = makeEl("div", { class: "og-stage", "data-og-phase": "question", "data-row-id": rid, "data-crop-small": "/s" + rid, "data-crop-large": "/l" + rid, "data-og-show-taxonomy": "1" }, container);
    const frame = makeEl("div", { class: "og-photo-frame", "data-og-frame": "" }, st);
    const canvas = makeEl("div", { class: "og-photo-canvas", "data-og-canvas": "" }, frame);
    makeEl("img", { class: "og-photo-img", "data-og-img": "", src: "/s" + rid }, canvas);
    makeEl("button", { "data-og-expand": "" }, frame);
    makeEl("button", { "data-og-flag-open": "" }, frame);
    makeEl("button", { "data-og-light-toggle": "" }, st);
    const lp = makeEl("div", { id: "og-light-panel", "data-og-light-panel": "", hidden: true }, st);
    makeEl("input", { "data-og-brightness": "", value: "100" }, lp);
    const form = makeEl("form", { class: "og-panel", "data-og-form": "answer" }, st);
    const body = makeEl("div", { class: "og-panel-body" }, form);
    const choices = makeEl("div", { class: "og-choices" }, body);
    makeEl("button", { class: "og-choice-btn", "data-choice": "dorsal", "data-shortcut": "1" }, choices);
    const foot = makeEl("div", { class: "og-panel-foot" }, form);
    makeEl("button", { type: "button", "data-og-back": "", disabled: true, "aria-disabled": "true" }, foot);
    makeEl("button", { type: "submit", "data-testid": "og-submit", disabled: true }, foot);
  } else if (token.startsWith("R:")) {
    const rid = token.slice(2);
    const st = makeEl("div", { class: "og-stage", "data-og-phase": "result", "data-row-id": rid, "data-crop-small": "/s" + rid, "data-crop-large": "/l" + rid, "data-og-show-taxonomy": "1" }, container);
    const frame = makeEl("div", { class: "og-photo-frame", "data-og-frame": "" }, st);
    const canvas = makeEl("div", { class: "og-photo-canvas", "data-og-canvas": "" }, frame);
    makeEl("img", { class: "og-photo-img", "data-og-img": "", src: "/s" + rid }, canvas);
    makeEl("button", { "data-og-expand": "" }, frame);
    makeEl("button", { "data-og-flag-open": "" }, frame);
    makeEl("button", { "data-og-light-toggle": "" }, st);
    const lp = makeEl("div", { id: "og-light-panel", "data-og-light-panel": "", hidden: true }, st);
    makeEl("input", { "data-og-brightness": "", value: "100" }, lp);
    const panel = makeEl("div", { class: "og-panel" }, st);
    const body = makeEl("div", { class: "og-panel-body" }, panel);
    makeEl("a", { href: "/taxon/1/", class: "gtax-link" }, body);
    const foot = makeEl("div", { class: "og-panel-foot" }, panel);
    makeEl("button", { type: "button", "data-og-back": "", disabled: true, "aria-disabled": "true" }, foot);
    makeEl("button", { type: "button", "data-og-next": "" }, foot);
  }
}

[card, reviewBody].forEach((host) => {
  Object.defineProperty(host, "innerHTML", {
    get() { return this._html || ""; },
    set(v) { this._html = v; buildDom(this, v); },
  });
});
card.innerHTML = "Q:1";

doc.getElementById = (id) => byId[id] || null;
doc.querySelector = (sel) => {
  if (sel === 'meta[name="csrf-token"]') return { content: "tok" };
  return doc.querySelectorAll(sel)[0] || null;
};
doc.createElement = (t) => makeEl(t);
doc.dispatchEvent = (ev) => { dispatch(doc, ev.type, ev); return true; };

let popoverCloseCalls = 0;
let nextCalls = 0;
let nextId = 1;
const historyStates = [];
let tourCloseEvents = 0;
doc.addEventListener("game:close-overlays", () => {
  if (tourEl.hasAttribute("data-overlay-open")) {
    tourEl.removeAttribute("data-overlay-open");
    tourEl.classList.add("hidden");
    tourCloseEvents += 1;
  }
});

const win = {
  innerWidth: 1024,
  location: { href: "http://testserver/game/orientation/", origin: "http://testserver", assign() {} },
  matchMedia: () => ({ matches: true }),
  history: {
    state: null,
    pushState(st) { this.state = st; historyStates.push(st); },
  },
  addEventListener(type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
  GameProgressPopover: {
    isOpen() { return !progressPop.classList.contains("hidden"); },
    open() { progressPop.classList.remove("hidden"); progressBtn.setAttribute("aria-expanded", "true"); },
    close() {
      popoverCloseCalls += 1;
      progressPop.classList.add("hidden");
      progressBtn.setAttribute("aria-expanded", "false");
    },
    recordAnswer() {},
    update() {},
    resetSession() {},
  },
};

function fakeFetch(url, opts) {
  if (url.includes("/exit/")) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ labelled: 1, points: 2, badges: [], losses: [] }) });
  }
  if (url.includes("/next/")) {
    nextCalls += 1;
    nextId += 1;
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ card: "Q:" + nextId }) });
  }
  if (url.includes("/answer/")) {
    const body = JSON.parse((opts && opts.body) || "{}");
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        skipped: false,
        result: { id: Number(body.id), verdict: "right", points: 2 },
        card: "R:" + body.id,
      }),
    });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
}

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, JSON, URL,
  CustomEvent: function (type) { this.type = type; },
  FormData: class { append() {} },
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  getComputedStyle: () => ({ display: "flex", gridTemplateColumns: "" }),
  Image: class { set src(_v) {} },
  navigator: { sendBeacon: () => true },
  sessionStorage: { _m: {}, getItem(k) { return this._m[k] || null; }, setItem(k, v) { this._m[k] = String(v); }, removeItem(k) { delete this._m[k]; } },
  fetch: fakeFetch,
  document: doc,
  window: win,
};
vm.runInNewContext(exitJs, sandbox);
vm.runInNewContext(ogJs, sandbox);

const flush = () => new Promise((r) => setImmediate(r)).then(() => new Promise((r) => setImmediate(r)));
function firePopstate() {
  (winListeners.popstate || []).forEach((fn) => fn({ state: null }));
}

(async () => {
  const out = {};

  // Trigger catchBack via user click, answer Q:1 -> R:1 (populates history & prefetches Q:2), then test Result focus safety
  dispatch(card.querySelector("[data-choice='dorsal']"), "click");
  dispatch(card.querySelector("[data-og-form='answer']"), "submit");
  await flush();

  const nextBeforeFocusChecks = nextCalls;
  nowMs += 1000;
  const resultControls = [
    exitLink,
    infoBtn,
    progressBtn,
    card.querySelector("[data-og-expand]"),
    card.querySelector("[data-og-flag-open]"),
    card.querySelector("[data-og-light-toggle]"),
    card.querySelector("[data-og-back]"),
    card.querySelector("a.gtax-link"),
  ];
  let resultAllPassedNative = true;
  for (const ctrl of resultControls) {
    const eEnter = dispatch(ctrl, "keydown", { key: "Enter" });
    const eSpace = dispatch(ctrl, "keydown", { key: " " });
    if (eEnter.defaultPrevented || eSpace.defaultPrevented) resultAllPassedNative = false;
  }
  out.resultFocusedControlsPassNative = resultAllPassedNative && card.querySelector(".og-stage").dataset.ogPhase === "result" && nextCalls === nextBeforeFocusChecks;

  // Pressing Enter on [data-og-next] DOES advance from R:1 to Q:2
  const nextEv = dispatch(card.querySelector("[data-og-next]"), "keydown", { key: "Enter" });
  await flush();
  out.resultNextBtnEnterAdvances = nextEv.defaultPrevented && card.querySelector(".og-stage").dataset.ogPhase === "question" && card.querySelector(".og-stage").dataset.rowId === "2";

  // Open progress popover, then open #og-review -> closes progress popover automatically
  win.GameProgressPopover.open();
  const closesBefore = popoverCloseCalls;
  dispatch(card.querySelector("[data-og-back]"), "click");
  out.reviewClosesProgressPopover = !reviewEl.hidden && progressPop.classList.contains("hidden") && popoverCloseCalls > closesBefore;

  // Inside #og-review, Enter/Space on Expand, Flag, Lighting, or link does NOT preventDefault and does NOT close #og-review
  const reviewControls = [
    reviewBody.querySelector("[data-og-expand]"),
    reviewBody.querySelector("[data-og-flag-open]"),
    reviewBody.querySelector("[data-og-light-toggle]"),
    reviewBody.querySelector("a.gtax-link"),
  ];
  let reviewAllPassedNative = true;
  for (const ctrl of reviewControls) {
    const eEnter = dispatch(ctrl, "keydown", { key: "Enter" });
    const eSpace = dispatch(ctrl, "keydown", { key: " " });
    if (eEnter.defaultPrevented || eSpace.defaultPrevented) reviewAllPassedNative = false;
  }
  out.reviewFocusedControlsPassNative = reviewAllPassedNative && !reviewEl.hidden;

  // Single-layer popstate dismissal: #og-review + #og-lightbox (zoomed) + #og-lb-light-panel
  dispatch(reviewBody.querySelector("[data-og-expand]"), "click");
  dispatch(lbFrame, "dblclick", { clientX: 200, clientY: 150 });
  dispatch(byId["og-lb-light-toggle"], "click");
  const stackOpen = !reviewEl.hidden && lbDlg.open && lbFrame.classList.contains("is-zoomed") && !lbLightPanel.hidden;

  // Back #1: closes ONLY lightbox lighting panel
  firePopstate();
  const back1 = stackOpen && lbLightPanel.hidden && lbDlg.open && !reviewEl.hidden && !recapDlg.open;

  // Back #2: closes ONLY #og-lightbox via closeLightbox() (zoom reset + taxonomy cleared), #og-review stays open
  firePopstate();
  const back2 = !lbDlg.open && !lbFrame.classList.contains("is-zoomed") && lbTax.hidden && !reviewEl.hidden && !recapDlg.open;

  // Open #og-review stage lighting panel, then Back #3 closes ONLY that lighting panel
  dispatch(reviewBody.querySelector("[data-og-light-toggle]"), "click");
  const revLightEl = reviewBody.querySelector("[data-og-light-panel]");
  const revLightWasOpen = !revLightEl.hidden;
  firePopstate();
  const back3 = revLightWasOpen && revLightEl.hidden && !reviewEl.hidden && !recapDlg.open;

  // Back #4: closes ONLY #og-review
  firePopstate();
  const back4 = reviewEl.hidden && !recapDlg.open;

  // Back #5: nothing open -> opens Session summary exit modal
  firePopstate();
  await flush();
  const back5 = recapDlg.open;
  recapDlg.close();
  out.popstateSingleLayerStack = back1 && back2 && back3 && back4 && back5;

  // game-mode-picker + progress-pop: Back closes mode picker first, then progress popover
  win.GameProgressPopover.open();
  modePicker.showModal();
  firePopstate();
  const modePickerFirst = !modePicker.open && !progressPop.classList.contains("hidden");
  firePopstate();
  const progressPopSecond = progressPop.classList.contains("hidden") && !recapDlg.open;
  out.popstateModePickerThenProgress = modePickerFirst && progressPopSecond;

  // Tour [data-overlay-open] on top of #og-review: Back closes ONLY tour, #og-review stays open
  dispatch(card.querySelector("[data-og-back]"), "click");
  tourEl.classList.remove("hidden");
  tourEl.setAttribute("data-overlay-open", "");
  firePopstate();
  out.popstateTourBeforeReview = tourCloseEvents === 1 && !tourEl.hasAttribute("data-overlay-open") && !reviewEl.hidden;

  // game:close-overlays directly closes stage lighting + lightbox via closeLightbox()
  dispatch(reviewBody.querySelector("[data-og-expand]"), "click");
  dispatch(lbFrame, "dblclick", { clientX: 200, clientY: 150 });
  dispatch(byId["og-lb-light-toggle"], "click");
  doc.dispatchEvent(new sandbox.CustomEvent("game:close-overlays"));
  out.closeOverlaysCleansLightbox = !lbDlg.open && !lbFrame.classList.contains("is-zoomed") && lbLightPanel.hidden;

  // Focused Back to game button Enter closes #og-review
  const revReturn = reviewEl.querySelector("[data-og-review-return]");
  dispatch(revReturn, "keydown", { key: "Enter" });
  out.reviewReturnEnterCloses = reviewEl.hidden === true;

  process.stdout.write(JSON.stringify(out));
})();
"""
        with tempfile.NamedTemporaryFile("w", suffix=".cjs", delete=False, encoding="utf-8") as fh:
            fh.write(harness)
            path = fh.name
        try:
            proc = subprocess.run(
                [node, path],
                input=json.dumps({"ogJs": og_js, "exitJs": exit_js}),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode != 0:
                self.fail(
                    f"Node orient focus/popstate test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
                )
            res = json.loads(proc.stdout.strip())
        finally:
            Path(path).unlink(missing_ok=True)

        for key, val in res.items():
            with self.subTest(check=key):
                self.assertTrue(val, f"Expected {key}=True, got full result: {res}")

    def test_game_play_mixed_aspect_flags_keyboard_guards_and_gallery_labels(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary not available")

        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        marker = "<script>\n(function () {"
        start = play_html.index(marker) + len("<script>\n")
        end = play_html.index("</script>", start)
        play_js = play_html[start:end]
        exit_js = (STATIC_JS / "game_exit_modal.js").read_text(encoding="utf-8")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const { playJs, exitJs } = JSON.parse(fs.readFileSync(0, "utf8"));

let nowMs = 20000;
const byId = {};
const docCap = {};
const docBub = {};
const winListeners = {};

function makeClassList(initial) {
  const set = new Set((initial || "").split(/\s+/).filter(Boolean));
  return {
    add(...cs) { cs.forEach((c) => { if (c) set.add(c); }); },
    remove(...cs) { cs.forEach((c) => set.delete(c)); },
    contains(c) { return set.has(c); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    [Symbol.iterator]() { return set.values(); },
  };
}

function matchesSimple(el, sel) {
  if (!el || el.nodeType !== 1) return false;
  let rest = sel.trim();
  const notMatches = [];
  rest = rest.replace(/:not\(([^)]+)\)/g, (_, inner) => { notMatches.push(inner); return ""; });
  for (const nm of notMatches) {
    if (matchesSimple(el, nm)) return false;
  }
  if (rest === "dialog[open]") return el.tagName === "DIALOG" && Boolean(el.open);
  if (rest.startsWith(":scope >")) rest = rest.slice(8).trim();
  const tagM = rest.match(/^([a-zA-Z0-9_-]+)/);
  if (tagM && !rest.startsWith(".") && !rest.startsWith("#") && !rest.startsWith("[")) {
    if (el.tagName !== tagM[1].toUpperCase()) return false;
    rest = rest.slice(tagM[1].length);
  }
  const idM = rest.match(/#([a-zA-Z0-9_-]+)/);
  if (idM) {
    if (el.id !== idM[1]) return false;
    rest = rest.replace(idM[0], "");
  }
  const attrRe = /\[([^\]]+)\]/g;
  let am;
  while ((am = attrRe.exec(rest)) !== null) {
    const inner = am[1];
    const eq = inner.indexOf("=");
    if (eq === -1) {
      if (inner === "open") { if (!el.open) return false; }
      else if (el.getAttribute(inner) === null) return false;
    } else {
      const k = inner.slice(0, eq).trim();
      const v = inner.slice(eq + 1).trim().replace(/^['"]|['"]$/g, "");
      if (el.getAttribute(k) !== v) return false;
    }
  }
  rest = rest.replace(attrRe, "");
  for (const cm of (rest.match(/\.[a-zA-Z0-9_-]+/g) || [])) {
    if (!el.classList.contains(cm.slice(1))) return false;
  }
  return true;
}

function matchesSelector(el, sel) {
  return sel.split(",").some((part) => {
    const p = part.trim();
    if (!p) return false;
    if (p.includes(" ") && !p.startsWith(":scope >")) {
      const toks = p.split(/\s+/).filter(Boolean);
      if (!matchesSimple(el, toks[toks.length - 1])) return false;
      let cur = el.parentNode;
      let i = toks.length - 2;
      while (cur && i >= 0) {
        if (matchesSimple(cur, toks[i])) i -= 1;
        cur = cur.parentNode;
      }
      return i < 0;
    }
    return matchesSimple(el, p);
  });
}

function makeNode(tag, attrs, parent) {
  const attrMap = Object.assign({}, attrs || {});
  const dataset = {};
  Object.keys(attrMap).forEach((k) => {
    if (k.startsWith("data-")) {
      dataset[k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase())] = String(attrMap[k]);
    }
  });
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    _id: attrMap.id || "",
    get id() { return this._id; },
    set id(v) { this._id = String(v || ""); if (this._id) byId[this._id] = this; },
    classList: makeClassList(attrMap.class || ""),
    children: [],
    childNodes: [],
    parentNode: null,
    parentElement: null,
    dataset,
    type: attrMap.type || "",
    value: attrMap.value !== undefined ? String(attrMap.value) : "",
    src: attrMap.src || "",
    href: attrMap.href || "",
    title: "",
    disabled: Boolean(attrMap.disabled),
    hidden: Boolean(attrMap.hidden),
    open: Boolean(attrMap.open),
    isConnected: true,
    _cap: {},
    _bub: {},
    style: {
      _p: {},
      setProperty(k, v) { this._p[k] = String(v); },
      removeProperty(k) { delete this._p[k]; },
      getPropertyValue(k) { return this._p[k] || ""; },
    },
    get className() { return Array.from(this.classList).join(" "); },
    set className(v) { this.classList = makeClassList(String(v || "")); },
    get textContent() {
      if (this._text !== undefined) return this._text;
      return this.childNodes.map((c) => (typeof c === "string" ? c : c.textContent)).join("");
    },
    set textContent(v) { this._text = String(v); this.children = []; this.childNodes = []; },
    get innerHTML() { return this._html || ""; },
    set innerHTML(v) { this._html = String(v || ""); this.children = []; this.childNodes = []; },
    get options() { return this.children; },
    get selectedIndex() { return this._selIdx || 0; },
    set selectedIndex(v) { this._selIdx = v; },
    getAttribute(k) {
      if (k === "id") return this.id || null;
      if (k === "href") return this.href || (k in attrMap ? String(attrMap[k]) : null);
      if (k === "src") return this.src || (k in attrMap ? String(attrMap[k]) : null);
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        if (camel in this.dataset) return this.dataset[camel];
      }
      return k in attrMap ? String(attrMap[k]) : null;
    },
    setAttribute(k, v) {
      attrMap[k] = String(v);
      if (k === "id") { this.id = String(v); byId[this.id] = this; }
      if (k === "open") this.open = true;
      if (k.startsWith("data-")) {
        this.dataset[k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase())] = String(v);
      }
    },
    removeAttribute(k) { delete attrMap[k]; if (k === "open") this.open = false; if (k === "src") this.src = ""; },
    hasAttribute(k) { return k in attrMap; },
    appendChild(ch) {
      if (!ch) return ch;
      if (ch.isFragment) { ch.childNodes.slice().forEach((x) => this.appendChild(x)); return ch; }
      this._text = undefined;
      if (typeof ch === "string") { this.childNodes.push(ch); return ch; }
      ch.parentNode = this; ch.parentElement = this;
      this.childNodes.push(ch);
      if (ch.nodeType === 1) this.children.push(ch);
      return ch;
    },
    append(...items) { items.forEach((x) => { if (x !== null && x !== undefined) this.appendChild(x); }); },
    prepend(...items) {
      items.reverse().forEach((x) => {
        if (!x) return;
        x.parentNode = this; x.parentElement = this;
        this.childNodes.unshift(x);
        if (x.nodeType === 1) this.children.unshift(x);
      });
    },
    replaceChildren(...items) { this.children = []; this.childNodes = []; this._text = undefined; this.append(...items); },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode.childNodes = this.parentNode.childNodes.filter((c) => c !== this);
      this.parentNode = null; this.parentElement = null;
    },
    addEventListener(type, fn, capture) {
      const map = capture ? this._cap : this._bub;
      (map[type] = map[type] || []).push(fn);
    },
    removeEventListener(type, fn, capture) {
      const map = capture ? this._cap : this._bub;
      if (!map[type]) return;
      map[type] = map[type].filter((f) => f !== fn);
    },
    click() { dispatchEl(this, "click"); },
    dispatchEvent(ev) { dispatchEl(this, ev.type, ev); return true; },
    focus() { doc.activeElement = this; },
    blur() {},
    scrollIntoView() {},
    contains(other) { let c = other; while (c) { if (c === this) return true; c = c.parentNode; } return false; },
    matches(sel) { return matchesSelector(this, sel); },
    closest(sel) { let c = this; while (c) { if (matchesSelector(c, sel)) return c; c = c.parentNode; } return null; },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const ch of n.children) {
          if (matchesSelector(ch, sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 300 }; },
    getClientRects() { return [{ width: 20, height: 20 }]; },
    getContext() { return { fillRect() {}, drawImage() {}, beginPath() {}, rect() {}, stroke() {} }; },
  };
  if (tag === "dialog") {
    el.showModal = () => { el.open = true; };
    el.close = () => { el.open = false; };
  }
  if (el.id) byId[el.id] = el;
  if (parent) parent.appendChild(el);
  return el;
}

function reg(tag, id, attrs, parent) { return makeNode(tag, Object.assign({ id }, attrs || {}), parent); }

const docBody = makeNode("body");
const doc = {
  body: docBody,
  documentElement: { style: { setProperty() {} } },
  cookie: "csrftoken=tok",
  readyState: "complete",
  visibilityState: "visible",
  activeElement: docBody,
  getElementById(id) { return byId[id] || null; },
  querySelector(sel) {
    if (sel === 'meta[name="csrf-token"]') return { content: "tok" };
    return docBody.querySelector(sel);
  },
  querySelectorAll(sel) { return docBody.querySelectorAll(sel); },
  createElement(tag) { return makeNode(tag); },
  createTextNode(t) { return String(t); },
  createDocumentFragment() { return { isFragment: true, childNodes: [], appendChild(c) { this.childNodes.push(c); return c; } }; },
  addEventListener(type, fn, capture) {
    const map = capture ? docCap : docBub;
    (map[type] = map[type] || []).push(fn);
  },
  removeEventListener(type, fn, capture) {
    const map = capture ? docCap : docBub;
    if (!map[type]) return;
    map[type] = map[type].filter((f) => f !== fn);
  },
  dispatchEvent(ev) {
    for (const fn of (docCap[ev.type] || []).slice()) fn(ev);
    for (const fn of (docBub[ev.type] || []).slice()) fn(ev);
    return true;
  },
};

function dispatchEl(target, type, extra) {
  const path = [];
  let cur = target;
  while (cur) { path.unshift(cur); cur = cur.parentNode; }
  const ev = Object.assign({
    type,
    target,
    button: 0,
    repeat: false,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    defaultPrevented: false,
    _stopped: false,
    _immStopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this._stopped = true; },
    stopImmediatePropagation() { this._stopped = true; this._immStopped = true; },
  }, extra || {});
  for (const fn of (docCap[type] || []).slice()) { fn(ev); if (ev._immStopped) break; }
  if (!ev._stopped) {
    for (const node of path) {
      if (ev._stopped) break;
      for (const fn of (node._cap[type] || []).slice()) { fn(ev); if (ev._immStopped) break; }
    }
  }
  if (!ev._stopped) {
    for (let i = path.length - 1; i >= 0; i -= 1) {
      if (ev._stopped) break;
      for (const fn of (path[i]._bub[type] || []).slice()) { fn(ev); if (ev._immStopped) break; }
    }
  }
  if (!ev._stopped) {
    for (const fn of (docBub[type] || []).slice()) { fn(ev); if (ev._immStopped) break; }
  }
  return ev;
}

const gameRoot = reg("div", "game", {
  "data-mode": "mixed",
  "data-start-url": "/game/api/start/",
  "data-answer-url": "/game/api/answer/00000000-0000-0000-0000-000000000000/",
  "data-break-minutes": "60",
  "data-exit-url": "/game/api/exit/",
  "data-idle-minutes": "10",
  "data-home-url": "/game/",
  "data-taxa-url": "/game/api/taxa/",
  "data-prefs-url": "/game/api/prefs/",
  "data-warm-url": "/game/api/warm/",
  "data-upcoming-url": "/game/api/upcoming/00000000-0000-0000-0000-000000000000/",
  "data-item-url": "/game/api/item/00000000-0000-0000-0000-000000000000/0/",
  "data-prepare-url": "/game/api/prepare/00000000-0000-0000-0000-000000000000/",
  "data-report-url": "/game/api/report/",
  "data-last-review-url": "",
  "data-mixed-url": "/game/play/mixed/",
  "data-orient-url": "/game/orientation/",
  "data-orient-on": "1",
  "data-orient-in-mixed": "1",
}, docBody);

reg("button", "exit", {}, gameRoot);
reg("h1", "game-title", {}, gameRoot);
reg("div", "focus-line", { class: "hidden" }, gameRoot);
const chipEl = reg("span", "chip", { class: "hidden" }, gameRoot);
reg("i", "chip-flame", {}, chipEl);
reg("span", "chip-text", {}, chipEl);
reg("i", "chip-check", { class: "hidden" }, chipEl);
reg("button", "progress-btn", { class: "hidden", "aria-expanded": "false" }, gameRoot);
const progressPop = reg("div", "progress-pop", { class: "hidden" }, gameRoot);
reg("span", "progress-dot", { class: "hidden" }, gameRoot);
const comboEl = reg("span", "combo", { class: "hidden" }, progressPop);
reg("span", "combo-text", {}, comboEl);
reg("span", "level-chip", { class: "hidden" }, progressPop);
reg("div", "pp-bar-row", { class: "hidden" }, progressPop);
reg("span", "pp-lv-from", {}, progressPop);
reg("div", "pp-lv-fill", {}, progressPop);
reg("span", "pp-lv-to", {}, progressPop);
reg("span", "pp-session-val", {}, progressPop);
reg("span", "pp-session-unit", {}, progressPop);
reg("span", "pp-today-val", {}, progressPop);
reg("div", "pp-streak-row", {}, progressPop);
reg("span", "pp-streak-val", {}, progressPop);
reg("span", "pp-streak-unit", {}, progressPop);
reg("span", "pp-ach-count", { class: "hidden" }, progressPop);
reg("ul", "session-achievements-list", { class: "hidden" }, progressPop);
reg("p", "session-achievements-empty", {}, progressPop);
reg("div", "level-track", {}, gameRoot);
reg("div", "level-bar", {}, gameRoot);
const toolbar = reg("div", "toolbar", { class: "hidden" }, gameRoot);
reg("button", "focus-btn", {}, toolbar);
reg("i", "focus-icon", {}, byId["focus-btn"]);
reg("span", "focus-label", {}, byId["focus-btn"]);
reg("button", "open-help", {}, gameRoot);
const helpSheet = reg("div", "help-sheet", { class: "hidden" }, gameRoot);
reg("button", "close-help", {}, helpSheet);
const focusSheet = reg("div", "focus-sheet", { class: "hidden" }, gameRoot);
reg("button", "close-focus", {}, focusSheet);
reg("div", "focus-ranks", {}, focusSheet);
reg("select", "focus-value", {}, focusSheet);
reg("button", "focus-save", {}, focusSheet);
reg("button", "focus-clear", {}, focusSheet);
const modePicker = reg("dialog", "game-mode-picker", {}, gameRoot);

reg("div", "error", { class: "hidden" }, gameRoot);
reg("span", "error-text", {}, byId["error"]);
reg("button", "retry", { class: "hidden" }, byId["error"]);
reg("div", "loading", {}, gameRoot);
reg("p", "loading-line", {}, byId["loading"]);
reg("div", "loading-bar", { class: "hidden" }, byId["loading"]);

const stageEl = reg("div", "stage", { class: "hidden" }, gameRoot);
const mixedExtra = reg("div", "mixed-extra", { class: "hidden" }, stageEl);
reg("div", "mixed-extra-inner", {}, mixedExtra);
const photoArea = reg("div", "photo-area", {}, stageEl);
reg("div", "odd", { class: "hidden" }, photoArea);
reg("p", "odd-prompt", {}, byId["odd"]);
reg("div", "select", { class: "hidden" }, photoArea);
reg("p", "select-prompt", {}, byId["select"]);
reg("div", "photos", {}, photoArea);
reg("button", "light-btn", { class: "hidden" }, photoArea);
const lightPanel = reg("div", "light-panel", { class: "hidden" }, photoArea);
reg("input", "light-brightness", { value: "100" }, lightPanel);
reg("input", "light-contrast", { value: "100" }, lightPanel);
reg("button", "light-reset", {}, lightPanel);
reg("div", "wait-bar", { class: "hidden" }, photoArea);

const panelEl = reg("div", "panel", {}, stageEl);
reg("div", "break-nudge", { class: "hidden" }, panelEl);
reg("span", "break-text", {}, panelEl);
reg("button", "break-done", {}, panelEl);
reg("button", "break-more", {}, panelEl);
reg("div", "review", { class: "hidden" }, panelEl);
const ranksEl = reg("div", "ranks", { class: "hidden" }, panelEl);
["subfamily", "tribe", "genus", "species"].forEach((rk) => {
  const row = makeNode("div", { class: "rank-row", "data-row": rk }, ranksEl);
  reg("select", "pick-" + rk, { "data-rank": rk }, row);
  reg("ul", "find-" + rk, { class: "hidden" }, ranksEl);
});
reg("div", "ladder", { class: "hidden" }, panelEl);
const orientPanel = reg("div", "orient-panel", { class: "hidden" }, panelEl);
const orientChoices = reg("div", "orient-choices", {}, orientPanel);
["dorsal", "lateral", "ventral", "frontal", "posterior", "unclear"].forEach((k) => {
  makeNode("button", { class: "orient-opt", "data-orient": k }, orientChoices);
});
reg("p", "orient-tilted-summary", { class: "hidden" }, orientPanel);
reg("p", "rank-lock", { class: "hidden" }, panelEl);
reg("span", "rank-lock-text", {}, byId["rank-lock"]);
reg("p", "submit-hint", { class: "hidden" }, panelEl);
const actionsEl = reg("div", "actions", {}, panelEl);
reg("button", "skip", {}, actionsEl);
reg("span", "skip-text", {}, byId["skip"]);
reg("button", "back", { "aria-disabled": "true" }, actionsEl);
reg("button", "submit", { disabled: true }, actionsEl);
reg("span", "submit-text", {}, byId["submit"]);
reg("span", "submit-spin", { class: "hidden" }, byId["submit"]);

reg("div", "caughtup", { class: "hidden" }, gameRoot);
reg("p", "caughtup-text", {}, gameRoot);
reg("button", "caughtup-focus", { class: "hidden" }, gameRoot);

const prevOverlay = reg("div", "previous", { class: "hidden" }, gameRoot);
reg("button", "close-previous", {}, prevOverlay);
reg("div", "previous-photos", {}, prevOverlay);
const prevSide = reg("div", "previous-side", {}, prevOverlay);
reg("div", "previous-review", {}, prevSide);
reg("button", "previous-done", {}, prevSide);

const selectTaxDlg = reg("dialog", "select-taxonomy-dialog", {}, docBody);
const selectTaxClose = reg("button", "select-taxonomy-close", {}, selectTaxDlg);
reg("dl", "select-taxonomy-list", {}, selectTaxDlg);

const mgLb = reg("dialog", "mg-lightbox", {}, docBody);

const recapDlg = reg("dialog", "recap", { "data-exit-url": "/game/api/exit/", "data-home-url": "/game/" }, docBody);
reg("h2", "recap-title", {}, recapDlg);
reg("p", "recap-sub", {}, recapDlg);
reg("div", "recap-stats", {}, recapDlg);
reg("div", "recap-badges", {}, recapDlg);
reg("p", "recap-empty", {}, recapDlg);
reg("p", "recap-err", { class: "hidden" }, recapDlg);
let recapMoreClicks = 0;
const recapMore = reg("button", "recap-more", {}, recapDlg);
recapMore.addEventListener("click", () => { recapMoreClicks += 1; });
const recapLearn = reg("button", "recap-learn", {}, recapDlg);
const recapHome = reg("a", "recap-home", { href: "/game/" }, recapDlg);
const lossDlg = reg("dialog", "recap-losses-dialog", {}, docBody);
reg("div", "recap-losses-body", {}, lossDlg);

reg("div", "toasts", {}, docBody);
reg("canvas", "confetti", {}, docBody);
const lightbox = reg("div", "lightbox", { class: "hidden" }, docBody);
const lbPhoto = reg("div", "lb-photo", {}, lightbox);
const lbFrame = reg("div", "lb-frame", {}, lbPhoto);
const lbZoomEl = reg("div", "lb-zoom", {}, lbFrame);
reg("img", "lightbox-img", {}, lbZoomEl);
const lbSoft = reg("span", "lb-soft", {}, lbZoomEl);
reg("img", "lb-soft-img", {}, lbSoft);
reg("span", "lb-primary", { class: "hidden" }, lbZoomEl);
reg("div", "lightbox-box", { class: "hidden" }, lbZoomEl);
reg("button", "report-cog", {}, lbPhoto);
reg("div", "lb-names", { class: "hidden" }, lightbox);
reg("button", "lb-light", { class: "hidden" }, lightbox);
reg("button", "lb-prev", { class: "hidden" }, lightbox);
reg("button", "lb-next", { class: "hidden" }, lightbox);
reg("div", "lb-count", { class: "hidden" }, lightbox);

const flagCalls = [];
let flagOpen = false;
let morphEscReturnsTrue = false;
let orientSeq = 202;

const basePrefs = {
  choose_game: true,
  focus: null,
  saved_focus: null,
  focus_ranks: [{ rank: "subfamily", unlocked: true, level: 1 }],
  games: [{ key: "classify", unlocked: true, level: 1 }],
  all_modes: {
    classic_count: 1,
    orient_in_mixed: true,
    orient_weight: 1.0,
    orient_next_url: "/game/orientation/next/",
    orient_answer_url: "/game/orientation/answer/",
    orient_report_url: "/game/orientation/report-image/",
    morph_in_mixed: false,
    fact_in_mixed: false,
  },
};

function fakeFetch(url, opts) {
  if (url.includes("/api/start/")) {
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        round: "classic-r1",
        prefs: basePrefs,
        chip: { today: 1, goal: 20, streak: 0, goal_met: false },
        item: {
          index: 0,
          mode: "classify",
          images: [{
            url: "/crop/c1-full.jpg",
            small: "/crop/c1-s.jpg",
            large: "/crop/c1-l.jpg",
            thumb: "/crop/c1-s.jpg",
            box: [0.1, 0.1, 0.8, 0.8],
            ar: 1.2,
            aspect: "Dorsal",
            photos: [{ url: "/crop/c1-2.jpg", box: [0.1, 0.1, 0.8, 0.8], thumb: "/crop/c1-2-s.jpg", aspect: "Lateral" }],
          }],
          prefetch: [],
        },
      }),
    });
  }
  if (url.includes("/api/taxa/")) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ options: [{ value: "Scolytinae" }] }) });
  }
  if (url.includes("/api/answer/")) {
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        chip: { today: 2, goal: 20, streak: 0, goal_met: false },
        review: {
          mode: "classify",
          verdict: "right",
          headline: "Correct · +2 pts",
          points: { earned: 2, basis: "truth" },
          images: [{
            url: "/crop/c1-full.jpg",
            small: "/crop/c1-s.jpg",
            large: "/crop/c1-l.jpg",
            thumb: "/crop/c1-s.jpg",
            box: [0.1, 0.1, 0.8, 0.8],
            ar: 1.2,
            aspect: "Dorsal",
            photos: [{ url: "/crop/c1-2.jpg", box: [0.1, 0.1, 0.8, 0.8], thumb: "/crop/c1-2-s.jpg", aspect: "Lateral" }],
          }],
          beetles: [{ validated: true, columns: [], ranks: [{ rank: "subfamily", name: "Scolytinae", dots: ["truth"], label: "Validated ID", columns: {} }] }],
          classify: { truth: true, ranks: [{ rank: "subfamily", yours: "Scolytinae", state: "right" }] },
        },
        next: 1,
      }),
    });
  }
  if (url.includes("/orientation/next/")) {
    const id = orientSeq++;
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        q: {
          id,
          crop_small: "/crop/o-" + id + "-s.jpg",
          crop_large: "/crop/o-" + id + "-l.jpg",
          aspect_ratio: 1.1,
          taxonomy: { has_any: true, validated: true, ranks: [{ rank: "subfamily", name: "Scolytinae" }] },
        },
      }),
    });
  }
  if (url.includes("/orientation/answer/")) {
    const body = JSON.parse((opts && opts.body) || "{}");
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        chip: { today: 3, goal: 20, streak: 0, goal_met: false },
        result: {
          id: Number(body.id),
          verdict: "right",
          headline: "Correct · Dorsal",
          choice_label: "Dorsal",
          expected_label: "Dorsal",
          points: 2,
          points_text: "+2 pts",
          crop_small: "/crop/o-" + body.id + "-s.jpg",
          crop_large: "/crop/o-" + body.id + "-l.jpg",
          aspect_ratio: 1.1,
          consensus_source: "truth",
          taxonomy: { has_any: true, validated: true, ranks: [{ rank: "subfamily", name: "Scolytinae" }] },
        },
      }),
    });
  }
  if (url.includes("/api/exit/")) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ labelled: 2, points: 4, badges: [], losses: [{ headline: "Miss" }] }) });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ items: [] }) });
}

class FakeImage {
  set src(v) {
    this._src = v;
    this.naturalWidth = 400;
    this.naturalHeight = 300;
    Promise.resolve().then(() => { if (this.onload) this.onload(); });
  }
  decode() { return Promise.resolve(); }
}

const win = {
  innerWidth: 1024,
  innerHeight: 768,
  location: { href: "http://testserver/game/play/mixed/", origin: "http://testserver", assign() {} },
  history: { state: null, pushState(st) { this.state = st; } },
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  addEventListener(type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
  onLongPress() {},
  FlagRoiModal: {
    isOpen: () => flagOpen,
    close: () => { flagOpen = false; },
    open(cfg) { flagOpen = true; flagCalls.push(cfg); },
  },
  MorphGameCard: {
    isPreviousOpen: () => false,
    closePrevious() {},
    createHost: () => ({
      handleEscape: () => morphEscReturnsTrue,
      handleKeydown() {},
      hasPrevious: () => false,
      closePrevious() {},
      syncBackButton() {},
    }),
  },
};

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, JSON, URL, URLSearchParams,
  digitGroupsText: (n) => String(n),
  history: win.history,
  location: win.location,
  innerWidth: win.innerWidth,
  innerHeight: win.innerHeight,
  CustomEvent: function (type) { this.type = type; },
  Event: function (type) { this.type = type; },
  FormData: class { append() {} },
  Date: { now: () => nowMs },
  performance: { now: () => nowMs, mark() {}, measure() {}, clearMarks() {}, getEntriesByName: () => [] },
  requestAnimationFrame: (fn) => { fn(); return 1; },
  cancelAnimationFrame() {},
  setTimeout: () => 1,
  clearTimeout() {},
  setInterval: () => 1,
  clearInterval() {},
  getComputedStyle: () => ({ fontSize: "16px", visibility: "visible", gridTemplateColumns: "1fr" }),
  Image: FakeImage,
  navigator: { sendBeacon: () => true },
  sessionStorage: { _m: {}, getItem(k) { return this._m[k] || null; }, setItem(k, v) { this._m[k] = String(v); }, removeItem(k) { delete this._m[k]; } },
  localStorage: { _m: {}, getItem(k) { return this._m[k] || null; }, setItem(k, v) { this._m[k] = String(v); } },
  fetch: fakeFetch,
  document: doc,
  window: win,
};
sandbox.Math = Object.create(Math);
sandbox.Math.random = () => 0.1;

vm.runInNewContext(exitJs, sandbox);
vm.runInNewContext(playJs, sandbox);

const flush = async (n = 8) => {
  for (let i = 0; i < n; i += 1) await new Promise((r) => setImmediate(r));
};

(async () => {
  const out = {};
  await flush(10);

  // Round 1 (Classic Naming): answer so `previous.where` = { round: "classic-r1", index: 0 } and has 2 gallery photos
  nowMs += 1000;
  byId["pick-subfamily"].value = "Scolytinae";
  byId["pick-subfamily"].dispatchEvent({ type: "change" });
  await flush(6);
  byId["submit"].click();
  await flush(10);

  // Advance to Round 2 (Mixed Aspect rowId 202)
  nowMs += 1000;
  byId["submit"].click();
  await flush(10);
  out.enteredMixedAspect202 = gameRoot.dataset.mode === "orient";

  // Bug 11a & 11c: Open progress popover, then open Previous (Classic Round 1) -> progress closes; open Classic 2-photo lightbox during live Aspect -> shows Classic labels
  progressPop.classList.remove("hidden");
  byId["back"].click();
  await flush(6);
  out.previousClosedProgressPop = !prevOverlay.classList.contains("hidden") && progressPop.classList.contains("hidden");
  const prevClassicZoom = byId["previous-photos"].querySelector("[data-testid='review-whole-photo']");
  prevClassicZoom.click();
  await flush(4);
  out.classicPrevGalleryLabelsClean = byId["lb-count"].textContent === "Photo 1 of 2 · Dorsal"
    && byId["lb-primary"].title === "The photo to name";
  dispatchEl(docBody, "keydown", { key: "q" });

  // Bug 5: While #previous AND #select-taxonomy-dialog are open, keys do not fire on #previous
  selectTaxDlg.showModal();
  const evTaxEnter = dispatchEl(selectTaxClose, "keydown", { key: "Enter" });
  const evTaxBack = dispatchEl(selectTaxClose, "keydown", { key: "Backspace" });
  const evTaxR = dispatchEl(selectTaxClose, "keydown", { key: "r" });
  out.selectTaxDialogGuardsPrevious = !evTaxEnter.defaultPrevented && !evTaxBack.defaultPrevented && !evTaxR.defaultPrevented && !prevOverlay.classList.contains("hidden") && flagCalls.length === 0;
  selectTaxDlg.close();
  byId["previous-done"].click();

  // Bug 11b: Lone Ctrl keyup ignored when #help-sheet is open or #game-mode-picker is open
  helpSheet.classList.remove("hidden");
  dispatchEl(docBody, "keydown", { key: "Control" });
  dispatchEl(docBody, "keyup", { key: "Control" });
  const ctrlIgnoredInHelp = prevOverlay.classList.contains("hidden");
  helpSheet.classList.add("hidden");
  modePicker.showModal();
  dispatchEl(docBody, "keydown", { key: "Control" });
  dispatchEl(docBody, "keyup", { key: "Control" });
  const ctrlIgnoredInModePicker = prevOverlay.classList.contains("hidden");
  modePicker.close();
  out.loneCtrlGuardsHelpAndModePicker = ctrlIgnoredInHelp && ctrlIgnoredInModePicker;

  // Bug 4: #recap Enter on #recap-learn, a[href], or while #recap-losses-dialog is open must NOT click #recap-more
  byId["exit"].click();
  await flush(6);
  recapLearn.focus();
  dispatchEl(recapLearn, "keydown", { key: "Enter" });
  recapHome.focus();
  dispatchEl(recapHome, "keydown", { key: "Enter" });
  lossDlg.showModal();
  docBody.focus();
  dispatchEl(docBody, "keydown", { key: "Enter" });
  out.recapEnterNotHijacked = recapMoreClicks === 0 && recapDlg.open;
  lossDlg.close();
  recapDlg.close();

  // Bug 6: Escape in Mixed mode when mixedMorphHost.handleEscape() returns true calls preventDefault()
  mgLb.showModal();
  morphEscReturnsTrue = true;
  const evMorphEsc = dispatchEl(docBody, "keydown", { key: "Escape" });
  out.mixedMorphEscPreventsDefault = evMorphEsc.defaultPrevented === true;
  morphEscReturnsTrue = false;
  mgLb.close();

  // Bug 1a: Question-phase embedded Aspect stage Flag + #lightbox Flag (#report-cog and R) -> orient_report_url, id "202", includeWrongName: false, advances to "203"
  byId["report-chip-0"].click();
  const qStageFlag = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  const qZoom = byId["photos"].querySelector("[data-testid='whole-photo']");
  qZoom.click();
  await flush(4);
  byId["report-cog"].click();
  const qLbFlag = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  dispatchEl(docBody, "keydown", { key: "r" });
  const qLbKeyFlag = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  // Triggering onSuccess on question-phase lightbox flag advances to Aspect row 203
  qLbFlag.onSuccess({ advanced: true });
  await flush(10);
  out.orientQuestionFlagsRouteAndAdvance =
    qStageFlag && qStageFlag.url === "/game/orientation/report-image/" && qStageFlag.payload.id === "202" && qStageFlag.includeWrongName === false
    && qLbFlag && qLbFlag.url === "/game/orientation/report-image/" && qLbFlag.payload.id === "202" && qLbFlag.includeWrongName === false
    && qLbKeyFlag && qLbKeyFlag.url === "/game/orientation/report-image/" && qLbKeyFlag.payload.id === "202" && qLbKeyFlag.includeWrongName === false
    && gameRoot.dataset.mode === "orient";

  // Bug 2: Answer Aspect row 203 -> live review phase (while `previous.where` still holds Classic round!).
  // Stage Flag (#report-chip-0 and R) AND live review #lightbox Flag MUST target orient_report_url with id "203", NEVER previous.where, and NOT advance!
  nowMs += 1000;
  orientChoices.children[0].click();
  byId["submit"].click();
  await flush(10);
  byId["report-chip-0"].click();
  const revStageClick = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  dispatchEl(docBody, "keydown", { key: "r" });
  const revStageKey = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  const revZoom = byId["photos"].querySelector("[data-testid='whole-photo']");
  revZoom.click();
  await flush(4);
  byId["report-cog"].click();
  const revLbFlag = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  const seqBeforeRevSuccess = orientSeq;
  revStageClick.onSuccess({ advanced: false });
  revLbFlag.onSuccess({ advanced: false });
  await flush(4);
  out.orientLiveReviewFlagsTargetOrientNotClassic =
    revStageClick && revStageClick.url === "/game/orientation/report-image/" && revStageClick.payload.id === "203" && revStageClick.includeWrongName === false
    && revStageKey && revStageKey.url === "/game/orientation/report-image/" && revStageKey.payload.id === "203" && revStageKey.includeWrongName === false
    && revLbFlag && revLbFlag.url === "/game/orientation/report-image/" && revLbFlag.payload.id === "203" && revLbFlag.includeWrongName === false
    && orientSeq === seqBeforeRevSuccess && gameRoot.dataset.phase === "review";

  // Bug 1c: Advance to Aspect row 204 (phase="answer"), open Previous (Aspect row 203):
  // Previous Aspect stage Flag AND Previous Aspect #lightbox Flag target id "203", includeWrongName: false, and do NOT advance live question 204!
  nowMs += 1000;
  byId["submit"].click();
  await flush(10);
  byId["back"].click();
  await flush(6);
  const prevOrientFlag = byId["previous-photos"].querySelector("[data-testid='prev-report-chip']");
  prevOrientFlag.click();
  const prevStageFlag = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  const prevOrientWhole = byId["previous-photos"].querySelector("[data-testid='review-whole-photo']");
  prevOrientWhole.click();
  await flush(4);
  byId["report-cog"].click();
  const prevLbFlag = flagCalls[flagCalls.length - 1];
  flagOpen = false;
  const seqBeforePrevSuccess = orientSeq;
  prevStageFlag.onSuccess({ advanced: false });
  prevLbFlag.onSuccess({ advanced: false });
  await flush(4);
  out.orientPreviousFlagsTarget203WithoutAdvancing204 =
    prevStageFlag && prevStageFlag.url === "/game/orientation/report-image/" && prevStageFlag.payload.id === "203" && prevStageFlag.includeWrongName === false
    && prevLbFlag && prevLbFlag.url === "/game/orientation/report-image/" && prevLbFlag.payload.id === "203" && prevLbFlag.includeWrongName === false
    && orientSeq === seqBeforePrevSuccess;

  process.stdout.write(JSON.stringify(out));
})();
"""
        with tempfile.NamedTemporaryFile("w", suffix=".cjs", delete=False, encoding="utf-8") as fh:
            fh.write(harness)
            path = fh.name
        try:
            proc = subprocess.run(
                [node, path],
                input=json.dumps({"playJs": play_js, "exitJs": exit_js}),
                capture_output=True,
                text=True,
                timeout=25,
                check=False,
            )
            if proc.returncode != 0:
                self.fail(
                    f"Node mixed game_play regression test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
                )
            res = json.loads(proc.stdout.strip())
        finally:
            Path(path).unlink(missing_ok=True)

        for key, val in res.items():
            with self.subTest(check=key):
                self.assertTrue(val, f"Expected {key}=True, got full result: {res}")
