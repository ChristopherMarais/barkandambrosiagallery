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
    removeAttribute(k) { delete this.attrs[k]; if (k === "open") this.open = false; },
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
