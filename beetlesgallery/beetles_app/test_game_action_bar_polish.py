"""
Tests for game action-bar polish across all 4 game shells and 8 modes:
1. Previous-round button renamed from "Back" to single-word "Last" across all 4 shells
   (while previous-round modal close buttons keep "Back to game").
2. Skip button (and all compact 1fr action buttons) stay cleanly inside their box when
   clicked with a loading spinner (hide .kbd inside [aria-busy="true"], use
   .loading-spinner-xs on Skip, enforce min-width: 0; overflow: hidden; white-space: nowrap).
3. Minimal one-phrase instructions placed strictly ABOVE Skip | Last | Submit (never below,
   never verbose) across all 8 game modes.
"""
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from beetlesgallery.beetles_app.test_game_submit_loading_indicators import _MINI_DOM_JS

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates" / "beetles"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"
STATIC_CSS = REPO_ROOT / "beetlesgallery" / "static" / "css"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _run_node(script: str, *args: str) -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node runtime is not available")
    proc = subprocess.run(
        [node, "-e", script, *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node harness failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout.strip())


class LastButtonNamingTests(SimpleTestCase):
    """Previous-round action button says 'Previous' with Backspace across all 4 game shells; modal close keeps 'Back to game'."""

    def test_previous_round_action_button_is_labeled_last_across_all_four_shells(self):
        # 1. Classic / Mixed (game_play.html)
        play = _read(TEMPLATES / "game_play.html")
        actions_start = play.index('<div id="actions">')
        actions_end = play.index("</div>", actions_start) + len("</div>")
        actions_html = play[actions_start:actions_end]
        self.assertIn(
            'id="back" aria-disabled="true" title="Previous round (Backspace)"><span>Previous</span><kbd class="kbd" aria-hidden="true">&#9003;</kbd>',
            actions_html,
        )
        self.assertNotIn("Back<kbd", actions_html)
        self.assertNotIn(">Last<", actions_html)

        # 2. Aspect (orient_game_question.html, orient_game_result.html, orient_game.html)
        og_q = _read(TEMPLATES / "includes/orient_game_question.html")
        self.assertEqual(og_q.count("data-og-back"), 2)
        self.assertEqual(og_q.count("<span>Previous</span>"), 2)
        self.assertNotIn("<span>Back</span>", og_q)
        self.assertNotIn("<span>Last</span>", og_q)

        og_r = _read(TEMPLATES / "includes/orient_game_result.html")
        self.assertIn("data-og-back", og_r)
        self.assertIn("<span>Previous</span>", og_r)
        self.assertNotIn("<span>Back</span>", og_r)
        self.assertNotIn("<span>Last</span>", og_r)

        og_page = _read(TEMPLATES / "orient_game.html")
        self.assertIn('{% include "beetles/includes/game_shortcuts_content.html" %}', og_page)

        # 3. Morphology (morph_game_question.html, morph_game_result.html, morph_game.html)
        mg_q = _read(TEMPLATES / "includes/morph_game_question.html")
        self.assertEqual(mg_q.count('data-testid="mg-back"'), 3)
        self.assertEqual(mg_q.count("<span>Previous</span>"), 3)
        self.assertNotIn("<span>Back</span>", mg_q)
        self.assertNotIn("<span>Last</span>", mg_q)

        mg_r = _read(TEMPLATES / "includes/morph_game_result.html")
        self.assertIn('data-testid="mg-back"', mg_r)
        self.assertIn("<span>Previous</span>", mg_r)
        self.assertNotIn("<span>Back</span>", mg_r)
        self.assertNotIn("<span>Last</span>", mg_r)

        mg_page = _read(TEMPLATES / "morph_game.html")
        self.assertIn('{% include "beetles/includes/game_shortcuts_content.html" %}', mg_page)

        # 4. Fact Check (fact_game.html, fact_game_question.html, fact_game_result.html)
        fg_page = _read(TEMPLATES / "fact_game.html")
        self.assertNotIn('id="fg-back-btn"', fg_page)
        self.assertNotIn("<span>Back</span>", fg_page)
        self.assertNotIn("<span>Last</span>", fg_page)
        self.assertIn('{% include "beetles/includes/game_shortcuts_content.html" %}', fg_page)

        fg_q = _read(TEMPLATES / "includes/fact_game_question.html")
        self.assertEqual(fg_q.count('data-testid="fg-back"'), 4)
        self.assertEqual(fg_q.count("<span>Previous</span>"), 4)
        self.assertNotIn("<span>Back</span>", fg_q)
        self.assertNotIn("<span>Last</span>", fg_q)

        fg_r = _read(TEMPLATES / "includes/fact_game_result.html")
        self.assertIn('data-testid="fg-back"', fg_r)
        self.assertIn("<span>Previous</span>", fg_r)
        self.assertNotIn("<span>Back</span>", fg_r)
        self.assertNotIn("<span>Last</span>", fg_r)

        # 5. Shared shortcuts table + onboarding tour
        shortcuts = _read(TEMPLATES / "includes/game_shortcuts_content.html")
        self.assertIn("<td>Previous (review previous round)</td>", shortcuts)
        self.assertNotIn("<td>Back (review previous round)</td>", shortcuts)
        self.assertNotIn("<td>Last (review previous round)</td>", shortcuts)

        tour = _read(STATIC_JS / "game_tour.js")
        self.assertIn("Previous (Backspace) shows your previous round and what you answered.", tour)

    def test_previous_round_modal_close_buttons_keep_back_to_game(self):
        for rel in (
            "game_play.html",
            "includes/morph_game_dialogs.html",
            "includes/fact_game_previous.html",
        ):
            src = _read(TEMPLATES / rel)
            self.assertIn(">Back to game</button>", src, f"{rel} must keep 'Back to game' close button")
        og_js = _read(STATIC_JS / "orient_game.js")
        self.assertIn('returnSpan.textContent = "Back to game";', og_js)


class SkipSpinnerBoxContainmentTests(SimpleTestCase):
    """Compact 1fr action buttons hide .kbd while busy, clamp overflow, and use 14px .loading-spinner-xs on Skip."""

    def test_compiled_style_css_already_contains_loading_spinner_xs(self):
        style_css = _read(STATIC_CSS / "style.css")
        self.assertIn(".loading-spinner-xs", style_css)
        self.assertIn("width: 14px;", style_css)

    def test_all_four_shells_hide_kbd_when_busy_and_enforce_box_containment(self):
        # Classic (game_play.html)
        play = _read(TEMPLATES / "game_play.html")
        self.assertIn('id="skip-spin" class="loading-spinner loading-spinner-xs loading-spinner-current hidden"', play)
        self.assertIn('#game.has-kbd #actions button[aria-busy="true"] .kbd', play)
        self.assertIn('#actions button[aria-busy="true"] .kbd { display: none; }', play)
        actions_btn_rule = play[play.index("#actions button {"):play.index("}", play.index("#actions button {")) + 1]
        for prop in ("display: inline-flex", "min-width: 0", "overflow: hidden", "white-space: nowrap", "gap: 0.35rem"):
            self.assertIn(prop, actions_btn_rule)
        self.assertNotIn("margin-right: 0.35rem", play[play.index("#skip #skip-spin"):play.index("#skip[aria-busy")])
        self.assertNotIn("margin-left: 0.4rem", play[play.index("#submit #submit-spin"):play.index("#skip #skip-spin")])

        # Aspect (orient_game.css + orient_game.js)
        og_css = _read(STATIC_CSS / "orient_game.css")
        self.assertIn('#og-shell.has-kbd .og-panel-foot button[aria-busy="true"] .kbd', og_css)
        self.assertIn('.og-panel-foot button[aria-busy="true"] .kbd', og_css)
        og_btn_start = og_css.index(".og-skip-btn,")
        og_btn_rule = og_css[og_btn_start:og_css.index("}", og_btn_start) + 1]
        for prop in ("min-width: 0;", "overflow: hidden;", "white-space: nowrap;", "gap: 0.35rem;"):
            self.assertIn(prop, og_btn_rule)

        # Morphology (morph_game.css + morph_game.js)
        mg_css = _read(STATIC_CSS / "morph_game.css")
        self.assertIn('#morph-game.has-kbd .mg-actions button[aria-busy="true"] .kbd', mg_css)
        self.assertIn('#game.has-kbd .mg-card .mg-actions button[aria-busy="true"] .kbd', mg_css)
        self.assertIn('.mg-alt-btn[aria-busy="true"] .kbd', mg_css)
        mg_btn_start = mg_css.index(".mg-actions .btn-primary,")
        mg_btn_rule = mg_css[mg_btn_start:mg_css.index("}", mg_btn_start) + 1]
        for prop in ("min-width: 0;", "overflow: hidden;", "white-space: nowrap;", "gap: 0.35rem;"):
            self.assertIn(prop, mg_btn_rule)

        # Fact Check (fact_game.css + fact_game.js)
        fg_css = _read(STATIC_CSS / "fact_game.css")
        self.assertIn('#fact-game.has-kbd .fg-actions button[aria-busy="true"] .kbd', fg_css)
        self.assertIn('#game.has-kbd .fg-card .fg-actions button[aria-busy="true"] .kbd', fg_css)
        fg_sec_start = fg_css.index(".fg-actions .btn-secondary {")
        fg_sec_rule = fg_css[fg_sec_start:fg_css.index("}", fg_sec_start) + 1]
        for prop in ("min-width: 0;", "overflow: hidden;", "white-space: nowrap;", "gap: 0.35rem;"):
            self.assertIn(prop, fg_sec_rule)

        for js_name in ("orient_game.js", "morph_game.js", "fact_game.js"):
            js = _read(STATIC_JS / js_name)
            self.assertIn("loading-spinner-xs", js, js_name)
            self.assertNotIn("MutationObserver", js, js_name)


class MinimalInstructionsAboveActionsTests(SimpleTestCase):
    """All 8 modes show a single brief one-phrase instruction strictly ABOVE Skip | Last | Submit."""

    def test_classic_and_mixed_instructions_are_brief_and_above_actions(self):
        play = _read(TEMPLATES / "game_play.html")
        review_pos = play.index('id="review"')
        hint_pos = play.index('id="submit-hint"')
        ranks_pos = play.index('id="ranks"')
        actions_pos = play.index('<div id="actions">')
        actions_end = play.index("</div>", actions_pos) + len("</div>")
        panel_end = play.index("</div>\n  </div>", actions_end)
        self.assertLess(review_pos, hint_pos)
        self.assertLess(hint_pos, ranks_pos)
        self.assertLess(hint_pos, actions_pos)
        after_actions = play[actions_end:panel_end].strip()
        self.assertEqual(after_actions, "", "No instructions or filler may appear below #actions in game_play.html")

        # Embedded Aspect instruction sits directly below its prompt and above its choice menu
        orient_prompt_pos = play.index("Which aspect is shown?")
        orient_hint_pos = play.index('id="orient-tilted-summary"')
        orient_menu_pos = play.index('data-testid="mixed-orient-menu"')
        self.assertLess(orient_prompt_pos, orient_hint_pos)
        self.assertLess(orient_hint_pos, orient_menu_pos)
        self.assertIn(">Pick up to 3.</p>", play)

        self.assertIn('return "Pick a subfamily first.";', play)
        self.assertIn('return "Pick how closely related.";', play)
        self.assertNotIn("Choose how closely related they are", play)
        self.assertIn('return "Pick at least " + (oddWant > 1 ? oddWant : "one") + ".";', play)
        self.assertIn('return "Pick all that match.";', play)

    def test_aspect_rendered_question_has_brief_hint_above_actions_and_none_below(self):
        html = render_to_string(
            "beetles/includes/orient_game_question.html",
            {
                "q": {
                    "id": 1,
                    "crop_small": "/media/s.jpg",
                    "crop_large": "/media/l.jpg",
                    "aspect_ratio": "1.2",
                    "choices": [{"key": "dorsal", "label": "Dorsal", "hint": "Top view", "shortcut": "1"}],
                },
            },
        )
        prompt_pos = html.index('class="og-prompt"')
        hint_pos = html.index('data-testid="og-submit-hint"')
        menu_pos = html.index('data-testid="og-orient-menu"')
        bar_pos = html.index("og-actions-bar")
        bar_end = html.index("</div>", bar_pos) + len("</div>")
        self.assertLess(prompt_pos, hint_pos)
        self.assertLess(hint_pos, menu_pos)
        self.assertLess(hint_pos, bar_pos)
        self.assertIn(">Pick up to 3.</p>", html)
        self.assertNotIn("<p", html[bar_end:])

    def test_morphology_map_and_picker_rendered_questions_have_minimal_hint_strictly_above_actions(self):
        cases = [
            (
                "locate_pin",
                {
                    "format": "check_photo",
                    "id": 10,
                    "needs_pin": True,
                    "body_part": "pronotum",
                    "crop_small": "/media/s.jpg",
                    "crop_large": "/media/l.jpg",
                    "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                },
                'data-testid="mg-pin-prompt"',
                "Tap/click the body part.",
            ),
            (
                "locate_pin_review",
                {
                    "format": "check_photo",
                    "id": 11,
                    "is_pin_review": True,
                    "body_part": "pronotum",
                    "crop_small": "/media/s.jpg",
                    "crop_large": "/media/l.jpg",
                    "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                    "review_pins": [{"slot": 0, "label": "1", "x": 0.4, "y": 0.4}],
                },
                'data-testid="mg-pin-review-prompt"',
                "Pick the closest location.",
            ),
            (
                "locate_pin_review_eight_points",
                {
                    "format": "check_photo",
                    "id": 14,
                    "is_pin_review": True,
                    "review_max_picks": 2,
                    "body_part": "pronotum",
                    "crop_small": "/media/s.jpg",
                    "crop_large": "/media/l.jpg",
                    "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                    "review_pins": [
                        {"slot": idx, "label": str(idx + 1), "x": 0.2 + 0.08 * idx, "y": 0.4}
                        for idx in range(8)
                    ],
                },
                'data-testid="mg-pin-review-prompt"',
                "Pick 1 or 2 locations.",
            ),
            (
                "locate_spotlight_mcq",
                {
                    "format": "check_photo",
                    "id": 12,
                    "needs_pin": False,
                    "body_part": "pronotum",
                    "crop_small": "/media/s.jpg",
                    "crop_large": "/media/l.jpg",
                    "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                    "options": [{"value": "opt:0", "label": "Smooth"}],
                },
                'data-testid="mg-spotlight-prompt"',
                "Pick one option.",
            ),
            (
                "match_beetle_picker",
                {
                    "format": "match_beetle",
                    "id": 13,
                    "body_part": "pronotum",
                    "trait_title": "Pronotum: convex",
                    "photos": [
                        {"slot": 0, "small": "/media/1.jpg", "large": "/media/1l.jpg", "crop_small": "/media/1.jpg", "crop_large": "/media/1l.jpg"},
                        {"slot": 1, "small": "/media/2.jpg", "large": "/media/2l.jpg", "crop_small": "/media/2.jpg", "crop_large": "/media/2l.jpg"},
                    ],
                },
                'data-testid="mg-trait-chip"',
                "Pick all that match, or none.",
            ),
        ]
        for label, q_ctx, prompt_marker, expected_hint in cases:
            with self.subTest(case=label):
                html = render_to_string(
                    "beetles/includes/morph_game_question.html",
                    {"q": q_ctx, "areas": {"game_flag": True}},
                )
                prompt_pos = html.index(prompt_marker)
                hint_pos = html.index('data-testid="mg-submit-hint"')
                media_pos = html.index("mg-area-media")
                bar_pos = html.index("mg-actions-bar")
                bar_end = html.index("</div>", bar_pos) + len("</div>")
                self.assertLess(prompt_pos, hint_pos, f"{label}: hint must sit below prompt")
                if label != "locate_spotlight_mcq":
                    self.assertLess(hint_pos, media_pos, f"{label}: hint must sit inside prompt area above media/controls")
                self.assertLess(hint_pos, bar_pos, f"{label}: hint must precede action buttons")
                self.assertIn(f">{expected_hint}</p>", html)
                self.assertNotIn("<p", html[bar_end:], f"{label}: zero instructions allowed below action buttons")
                self.assertNotIn("Select every matching beetle", html)
                self.assertNotIn("Skipping costs nothing", html)
                self.assertIn("<span>Previous</span>", html)
                self.assertNotIn("<span>Back</span>", html)

    def test_fact_check_rendered_questions_have_minimal_hint_strictly_above_actions(self):
        cases = [
            (
                "recall",
                {
                    "id": 20,
                    "is_recall": True,
                    "kind": "Host",
                    "name": "Ips typographus",
                    "says": {"what": "Host", "value": "Picea abies", "italic": True},
                },
                "Pick yes or no.",
            ),
            (
                "mcq",
                {
                    "id": 21,
                    "style": "mcq",
                    "citation": "Smith (2026)",
                    "link": "https://example.org/p1",
                    "options": [{"index": 0, "species": "Ips typographus", "relation": "feeds on", "value": "Picea abies", "italic": True}],
                },
                "Open the source, then pick one.",
            ),
            (
                "verify",
                {
                    "id": 22,
                    "style": "verify",
                    "kind": "Host",
                    "name": "Ips typographus",
                    "says": {"what": "Host", "value": "Picea abies", "italic": True},
                    "citation": "Smith (2026)",
                    "link": "https://example.org/p2",
                },
                "Open the source, then pick one.",
            ),
        ]
        for label, q_ctx, expected_hint in cases:
            with self.subTest(case=label):
                html = render_to_string(
                    "beetles/includes/fact_game_question.html",
                    {"q": q_ctx},
                )
                legend_pos = html.index('class="fg-legend"')
                hint_pos = html.index('data-testid="fg-submit-hint"')
                option_pos = html.index('<label class="fg-option')
                bar_pos = html.index("fg-actions-bar")
                bar_end = html.index("</div>", bar_pos) + len("</div>")
                self.assertLess(legend_pos, hint_pos, f"{label}: hint must sit directly below legend prompt")
                self.assertLess(hint_pos, option_pos, f"{label}: hint must sit above radio options")
                self.assertLess(hint_pos, bar_pos, f"{label}: hint must precede action buttons")
                self.assertIn(f">{expected_hint}</p>", html)
                self.assertNotIn("<p", html[bar_end:], f"{label}: zero instructions allowed below action buttons")
                self.assertNotIn("Skipping costs nothing", html)
                self.assertNotIn("Memory checks earn bonus points", html)
                self.assertNotIn("If you answer", html)
                self.assertIn("<span>Previous</span>", html)
                self.assertNotIn("<span>Back</span>", html)

    def test_zero_prose_dashes_in_updated_copy(self):
        for rel in (
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
            "includes/fact_game_question.html",
            "includes/fact_game_result.html",
            "includes/game_shortcuts_content.html",
        ):
            src = _read(TEMPLATES / rel)
            self.assertNotIn("\u2014", src, rel)
            self.assertNotIn("\u2013", src, rel)
            self.assertIsNone(re.search(r" - ", src), rel)


class ActionBarPolishRuntimeTests(SimpleTestCase):
    """Node.js DOM runtime checks for compact Skip spinners and dynamic submit-hint transitions."""

    def test_orient_morph_and_fact_use_xs_spinner_on_skip_and_toggle_submit_hints(self):
        harness = _MINI_DOM_JS + r"""
const fs = require("fs");
const vm = require("vm");

function runOrient() {
  const src = fs.readFileSync(process.argv[1], "utf8");
  const body = makeEl("body");
  const shell = makeEl("div", {
    id: "og-shell",
    "data-next-url": "/game/aspect/next/",
    "data-answer-url": "/game/aspect/answer/",
    "data-report-url": "/game/aspect/report/",
    "data-home-url": "/game/",
  }, body);
  const card = makeEl("div", { id: "og-card" }, shell);
  const stage = makeEl("div", { class: "og-stage", "data-og-phase": "question", "data-row-id": "7" }, card);
  const form = makeEl("form", { class: "og-panel", "data-og-form": "answer" }, stage);
  const errEl = makeEl("p", { class: "og-error", "data-og-error": "", hidden: true }, form);
  const skipBtn = makeEl("button", { type: "button", class: "btn-secondary og-skip-btn", "data-choice": "skip", "data-testid": "og-skip-btn" }, form);
  const submitBtn = makeEl("button", { type: "submit", class: "btn-primary og-submit-btn", "data-testid": "og-submit" }, form);
  form.append(errEl, skipBtn, submitBtn);
  stage.append(form);
  card.append(stage);
  shell.append(card);
  body.append(shell);

  let skipDef = deferred();
  const doc = {
    body,
    cookie: "",
    activeElement: null,
    _listeners: {},
    createElement: (tag) => makeEl(tag),
    getElementById: (id) => (id === "og-shell" ? shell : id === "og-card" ? card : null),
    querySelector: (sel) => body.querySelector(sel),
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
  };
  const win = {
    document: doc,
    location: { href: "http://localhost/game/aspect/", origin: "http://localhost" },
    performance: { now: () => 5000 },
    matchMedia: () => ({ matches: true }),
    addEventListener() {},
    fetch: () => skipDef.promise,
    beginTabLoading() {},
    endTabLoading() {},
  };
  vm.runInNewContext(src, {
    window: win, document: doc, performance: win.performance, fetch: win.fetch,
    Image: function () {}, URL, setTimeout, clearTimeout, Promise, Map, Set, Array, Number, Boolean, String, Math, Date, Object,
  });

  skipBtn.click();
  const skipSp = skipBtn.querySelector(".og-btn-spinner");
  const out = {
    hasXs: Boolean(skipSp && skipSp.classList.contains("loading-spinner-xs")),
    hasSm: Boolean(skipSp && skipSp.classList.contains("loading-spinner-sm")),
    ariaBusy: skipBtn.getAttribute("aria-busy"),
  };
  skipDef.resolve({ ok: true, status: 200, json: async () => ({ skipped: true }) });
  return out;
}

async function runMorph() {
  const src = fs.readFileSync(process.argv[2], "utf8");
  const body = makeEl("body");
  const host = makeEl("div", { id: "mixed-extra" }, body);
  const card = makeEl("div", { id: "mixed-extra-inner" }, host);
  host.append(card);
  body.append(host);

  let skipDef = deferred();
  const doc = {
    body,
    _listeners: {},
    createElement: (tag) => makeEl(tag),
    getElementById: (id) => (id === "mixed-extra" ? host : id === "mixed-extra-inner" ? card : null),
    querySelector: (sel) => body.querySelector(sel),
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
    dispatchEvent() {},
  };
  let now = 5000;
  const win = {
    document: doc,
    location: { href: "http://localhost/game/play/mixed/", origin: "http://localhost" },
    performance: { now: () => now },
    matchMedia: () => ({ matches: true }),
    addEventListener() {},
    removeEventListener() {},
    fetch: () => skipDef.promise,
    beginTabLoading() {},
    endTabLoading() {},
    FormData: function () { this._m = {}; this.set = (k, v) => { this._m[k] = v; }; this.get = (k) => this._m[k] || ""; },
    CustomEvent: function (t, o) { return { type: t, detail: o && o.detail }; },
    Event: function (t, o) { return { type: t, bubbles: Boolean(o && o.bubbles) }; },
  };
  vm.runInNewContext(src, {
    window: win, document: doc, performance: win.performance, fetch: win.fetch,
    FormData: win.FormData, CustomEvent: win.CustomEvent, Event: win.Event,
    Image: function () {}, URL, setTimeout, clearTimeout, Promise, Map, Set, Array, Number, Boolean, String, Math, Date: { now: () => now }, Object,
  });

  const emb = win.MorphGameCard.createHost({ hostEl: host, cardEl: card, isActive: () => true });
  now = 6000;
  const form = makeEl("form", { "data-mg": "answer", "data-format": "match_beetle", action: "/game/morphology/answer/" }, card);
  const cb = makeEl("input", { type: "checkbox", name: "pick_slots", value: "0" }, form);
  cb.form = form;
  const hint = makeEl("p", { class: "mg-submit-hint", "data-mg": "submit-hint", text: "Pick all that match, or none." }, form);
  const skipBtn = makeEl("button", { type: "button", "data-pick": "skip", "data-testid": "mg-skip" }, form);
  const submitBtn = makeEl("button", { type: "submit", "data-testid": "mg-answer", disabled: true }, form);
  form.append(cb, hint, skipBtn, submitBtn);
  card.append(form);

  const hintBefore = !hint.classList.contains("is-hidden");
  cb.checked = true;
  cb.dispatchEvent({ type: "change", bubbles: true, target: cb });
  const hintVisibleAfterPick = !hint.classList.contains("is-hidden");
  const submitEnabledAfterPick = !submitBtn.disabled;
  cb.checked = false;
  cb.dispatchEvent({ type: "change", bubbles: true, target: cb });
  const hintAfterUnpick = !hint.classList.contains("is-hidden");

  skipBtn.click();
  const skipSp = skipBtn.querySelector("[data-mg-spinner]");
  const skipHasXs = Boolean(skipSp && skipSp.classList.contains("loading-spinner-xs"));
  const skipHasSm = Boolean(skipSp && skipSp.classList.contains("loading-spinner-sm"));
  const skipAriaBusy = skipBtn.getAttribute("aria-busy");
  skipDef.resolve({ ok: true, status: 200, json: async () => ({ skipped: true }) });
  await flushMicrotasks();
  return { hintBefore, hintVisibleAfterPick, submitEnabledAfterPick, hintAfterUnpick, skipHasXs, skipHasSm, skipAriaBusy, embOk: Boolean(emb) };
}

async function runFact() {
  const src = fs.readFileSync(process.argv[3], "utf8");
  const body = makeEl("body");
  const host = makeEl("div", { id: "mixed-extra" }, body);
  const card = makeEl("div", { id: "mixed-extra-inner" }, host);
  host.append(card);
  body.append(host);

  let skipDef = deferred();
  const doc = {
    body,
    _listeners: {},
    createElement: (tag) => makeEl(tag),
    getElementById: (id) => (id === "mixed-extra" ? host : id === "mixed-extra-inner" ? card : null),
    querySelector: (sel) => body.querySelector(sel),
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
  };
  let now = 5000;
  const win = {
    document: doc,
    location: { href: "http://localhost/game/play/mixed/", origin: "http://localhost" },
    performance: { now: () => now },
    matchMedia: () => ({ matches: true }),
    addEventListener() {},
    fetch: () => skipDef.promise,
    beginTabLoading() {},
    endTabLoading() {},
    FormData: function () { this._m = {}; this.set = (k, v) => { this._m[k] = v; }; this.get = (k) => this._m[k] || ""; },
    Event: function (t, o) { return { type: t, bubbles: Boolean(o && o.bubbles) }; },
  };
  vm.runInNewContext(src, {
    window: win, document: doc, performance: win.performance, fetch: win.fetch,
    FormData: win.FormData, Event: win.Event,
    URL, setTimeout, clearTimeout, Promise, Map, Set, Array, Number, Boolean, String, Math, Date, Object,
  });

  const emb = win.FactGameCard.createHost({ hostEl: host, cardEl: card, isActive: () => true });
  now = 6000;
  const form = makeEl("form", { "data-fg": "answer", "data-fg-style": "mcq", action: "/game/source/answer/" }, card);
  const openedInp = makeEl("input", { type: "hidden", name: "source_opened", value: "0", "data-fg-source-opened": "" }, form);
  const openLink = makeEl("a", { "data-testid": "fg-open" }, form);
  const openLbl = makeEl("span", { "data-fg-open-label": "", text: "Open the source" }, openLink);
  openLink.append(openLbl);
  const radio = makeEl("input", { type: "radio", name: "pick", value: "opt:0" }, form);
  radio.form = form;
  const hint = makeEl("p", { class: "fg-submit-hint", "data-fg": "submit-hint", text: "Open the source, then pick one." }, form);
  const skipBtn = makeEl("button", { type: "button", "data-pick": "skip", "data-testid": "fg-skip" }, form);
  const submitBtn = makeEl("button", { type: "submit", "data-testid": "fg-answer", disabled: true }, form);
  form.append(openedInp, openLink, radio, hint, skipBtn, submitBtn);
  card.append(form);

  const hintInitial = hint.textContent;
  openLink.click();
  const hintAfterOpen = hint.textContent;
  const hintVisibleAfterOpen = !hint.classList.contains("is-hidden");
  radio.checked = true;
  radio.dispatchEvent({ type: "change", bubbles: true, target: radio });
  const hintVisibleAfterPick = !hint.classList.contains("is-hidden");

  skipBtn.click();
  const skipSp = skipBtn.querySelector("[data-fg-dyn-spin]");
  const skipHasXs = Boolean(skipSp && skipSp.classList.contains("loading-spinner-xs"));
  const skipHasSm = Boolean(skipSp && skipSp.classList.contains("loading-spinner-sm"));
  const skipAriaBusy = skipBtn.getAttribute("aria-busy");
  skipDef.resolve({ ok: true, status: 200, json: async () => ({ card: "" }) });
  await flushMicrotasks();
  return { hintInitial, hintAfterOpen, hintVisibleAfterOpen, hintVisibleAfterPick, skipHasXs, skipHasSm, skipAriaBusy, embOk: Boolean(emb) };
}

(async () => {
  const orient = runOrient();
  const morph = await runMorph();
  const fact = await runFact();
  console.log(JSON.stringify({ orient, morph, fact }));
})();
"""
        out = _run_node(
            harness,
            str(STATIC_JS / "orient_game.js"),
            str(STATIC_JS / "morph_game.js"),
            str(STATIC_JS / "fact_game.js"),
        )
        # Aspect Skip spinner is compact xs (14px) and sets aria-busy
        self.assertTrue(out["orient"]["hasXs"])
        self.assertFalse(out["orient"]["hasSm"])
        self.assertEqual(out["orient"]["ariaBusy"], "true")

        # Morphology Picker prompt-adjacent hint stays visible on pick/unpick while Submit enables; Skip uses compact xs spinner
        self.assertTrue(out["morph"]["embOk"])
        self.assertTrue(out["morph"]["hintBefore"])
        self.assertTrue(out["morph"]["hintVisibleAfterPick"])
        self.assertTrue(out["morph"]["submitEnabledAfterPick"])
        self.assertTrue(out["morph"]["hintAfterUnpick"])
        self.assertTrue(out["morph"]["skipHasXs"])
        self.assertFalse(out["morph"]["skipHasSm"])
        self.assertEqual(out["morph"]["skipAriaBusy"], "true")

        # Fact Check prompt-adjacent hint updates on source open and stays visible cleanly; Skip uses compact xs spinner
        self.assertTrue(out["fact"]["embOk"])
        self.assertEqual(out["fact"]["hintInitial"], "Open the source, then pick one.")
        self.assertEqual(out["fact"]["hintAfterOpen"], "Pick one.")
        self.assertTrue(out["fact"]["hintVisibleAfterOpen"])
        self.assertTrue(out["fact"]["hintVisibleAfterPick"])
        self.assertTrue(out["fact"]["skipHasXs"])
        self.assertFalse(out["fact"]["skipHasSm"])
        self.assertEqual(out["fact"]["skipAriaBusy"], "true")
