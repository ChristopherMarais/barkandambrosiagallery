"""Tests for PR #2:
1. Stale Classic sidebar & ghost panel fix in mixed/all-modes shuffle (game_play.html).
2. Fact Check standardized two-column layout, sidebar MCQ, pinned Skip/Back/Submit & Back/Next footer,
   and strict select-then-submit (standalone and mixed mode).
3. Find Them All green-to-grey & red-to-grey verdict gradient and removal of orange verdict dot.
4. Mobile polish across game shells (zero horizontal overflow, sticky safe-area footers, clean copy).
"""
from datetime import timedelta
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import fact_game
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import GamePreference
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, ReadingCase
from beetlesgallery.beetles_app.test_fact_game_pages import REAL, draws

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
STATIC_JS = BASE / "static" / "js"
STATIC_CSS = BASE / "static" / "css"

HSL_RE = re.compile(r"^hsl\(\s*(\d+)\s*,\s*(\d+)%\s*,\s*(\d+)%\s*\)$")
PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


class _TagCollector(HTMLParser):
    """Collect inline <script> blocks and structured element summaries using stdlib HTMLParser."""

    def __init__(self):
        super().__init__()
        self._in_script = False
        self._in_style = False
        self._buf = []
        self.scripts = []
        self.styles = []
        self.elements = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        self.elements.append((tag, attr_map))
        if tag == "script":
            self._in_script = True
            self._buf = []
        elif tag == "style":
            self._in_style = True
            self._buf = []

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._buf))
            self._in_script = False
            self._buf = []
        elif tag == "style" and self._in_style:
            self.styles.append("".join(self._buf))
            self._in_style = False
            self._buf = []

    def handle_data(self, data):
        if self._in_script or self._in_style:
            self._buf.append(data)


def _parse_html(text):
    parser = _TagCollector()
    parser.feed(text)
    parser.close()
    return parser


def _extract_js_function(script_text, name):
    """Extract a balanced-brace JS function declaration starting with `function <name>(`."""
    marker = f"function {name}("
    start = script_text.index(marker)
    brace_start = script_text.index("{", start)
    depth = 0
    for idx in range(brace_start, len(script_text)):
        ch = script_text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return script_text[start : idx + 1]
    raise AssertionError(f"Unclosed function {name}")


def _parse_hsl(color_str):
    match = HSL_RE.match(color_str or "")
    if not match:
        raise AssertionError(f"Expected hsl(H, S%, L%) color, got {color_str!r}")
    return tuple(int(part) for part in match.groups())


class FactCheckLayoutAndFooterTests(ReadingCase):
    """Rendered Fact Check question (MCQ, Verify, Recall) & result cards use the standardized 2-column layout."""

    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def _assert_question_two_column(self, card_html, *, expect_open_link=True):
        parsed = _parse_html(card_html)
        classes = [attrs.get("class", "") for _tag, attrs in parsed.elements]
        testids = [attrs.get("data-testid", "") for _tag, attrs in parsed.elements]
        self.assertTrue(any("fg-play-grid" in c for c in classes))
        self.assertTrue(any("fg-source-stage" in c for c in classes))
        self.assertTrue(any("fg-side" in c for c in classes))
        self.assertTrue(any("fg-side-body" in c for c in classes))
        self.assertTrue(any("fg-side-footer" in c for c in classes))
        self.assertTrue(any("fg-actions-bar" in c for c in classes))
        self.assertIn("fg-skip", testids)
        self.assertIn("fg-back", testids)
        self.assertIn("fg-answer", testids)
        if expect_open_link:
            self.assertIn("fg-open", testids)
        else:
            self.assertNotIn("fg-open", testids)
        # Submit button starts disabled and Back starts aria-disabled="true"
        submit_attrs = next(attrs for tag, attrs in parsed.elements if tag == "button" and attrs.get("data-testid") == "fg-answer")
        self.assertIn("disabled", submit_attrs)
        back_attrs = next(attrs for tag, attrs in parsed.elements if tag == "button" and attrs.get("data-testid") == "fg-back")
        self.assertEqual(back_attrs.get("aria-disabled"), "true")

    def _assert_result_two_column(self, card_html, *, expect_open_link=True):
        parsed = _parse_html(card_html)
        classes = [attrs.get("class", "") for _tag, attrs in parsed.elements]
        testids = [attrs.get("data-testid", "") for _tag, attrs in parsed.elements]
        self.assertIn("fg-result", testids)
        self.assertTrue(any("fg-play-grid" in c for c in classes))
        self.assertTrue(any("fg-source-stage" in c for c in classes))
        self.assertTrue(any("fg-side" in c for c in classes))
        self.assertTrue(any("fg-side-body" in c for c in classes))
        self.assertTrue(any("fg-side-footer" in c for c in classes))
        self.assertTrue(any("fg-actions-result" in c for c in classes))
        self.assertIn("fg-back", testids)
        self.assertIn("fg-next", testids)
        if expect_open_link:
            self.assertIn("fg-open", testids)
        else:
            self.assertNotIn("fg-open", testids)

    def test_mcq_verify_and_recall_render_standardized_two_column_question_and_result(self):
        # 1. MCQ question & result
        with draws(REAL):
            mcq_next = self.client.post(reverse("fact_game_next"))
        self.assertEqual(mcq_next.status_code, 200)
        mcq_card = mcq_next.json()["card"]
        self._assert_question_two_column(mcq_card, expect_open_link=True)
        mcq_row = FactGameAnswer.objects.filter(player=self.anna, choice="").latest("pk")
        cand = mcq_row.shown["candidate_index"]
        mcq_ans = self.client.post(
            reverse("fact_game_answer"),
            {"id": mcq_row.pk, "pick": f"opt:{cand}", "source_opened": "1"},
        )
        self.assertEqual(mcq_ans.status_code, 200)
        self._assert_result_two_column(mcq_ans.json()["card"], expect_open_link=True)

        # 2. Verify question & result
        FactGameAnswer.objects.all().delete()
        verify_row = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        verify_row.shown = {**verify_row.shown, "style": "verify"}
        verify_row.save(update_fields=["shown"])
        verify_card = self.client.post(reverse("fact_game_next")).json()["card"]
        self._assert_question_two_column(verify_card, expect_open_link=True)
        verify_ans = self.client.post(
            reverse("fact_game_answer"),
            {"id": verify_row.pk, "pick": "yes", "source_opened": "1"},
        )
        self.assertEqual(verify_ans.status_code, 200)
        self._assert_result_two_column(verify_ans.json()["card"], expect_open_link=True)

        # 3. Recall question & result
        FactGameAnswer.objects.all().delete()
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        recall_row = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(recall_row)
        recall_card = self.client.post(reverse("fact_game_next")).json()["card"]
        self._assert_question_two_column(recall_card, expect_open_link=False)
        recall_ans = self.client.post(
            reverse("fact_game_answer"),
            {"id": recall_row.pk, "pick": "yes"},
        )
        self.assertEqual(recall_ans.status_code, 200)
        self._assert_result_two_column(recall_ans.json()["card"], expect_open_link=False)


class StaleSidebarAndMobileCssTests(SimpleTestCase):
    """Static guarantees for stale Classic panel hiding, zero orange dots, and mobile polish."""

    def test_game_play_hides_classic_panel_at_desktop_specificity_and_clears_stale_review(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        parsed = _parse_html(play_html)
        style_css = "\n".join(parsed.styles)
        scripts = "\n".join(parsed.scripts)

        # High-specificity .hidden override must appear AFTER the @media (min-width: 64rem) desktop #panel rule
        desktop_panel_pos = style_css.index("#panel, #game #stage:has(#photos) #panel")
        hidden_override_pos = style_css.index("#game #stage:has(#photos) #panel.hidden")
        self.assertGreater(hidden_override_pos, desktop_panel_pos)
        for sel in (
            "#panel.hidden",
            "#game #stage #panel.hidden",
            "#game #stage:has(#photos) #panel.hidden",
            "#photo-area.hidden",
            "#game #stage #photo-area.hidden",
            "#mixed-extra.hidden",
        ):
            self.assertIn(sel, style_css)

        # No orange #f97316 left on .rv-verdict.partly or .cell.ring-partly
        self.assertNotIn("#f97316", style_css)
        self.assertIn(".rv-verdict.partly { background: hsl(142, 26%, 47%); }", style_css)
        self.assertIn(".cell.ring-partly { --ring: hsl(142, 26%, 47%); }", style_css)

        # setMode clears Classic review state when entering extra mode and unmounts extra DOM when leaving
        set_mode_src = _extract_js_function(scripts, "setMode")
        self.assertIn("endReview();", set_mode_src)
        self.assertIn('classList.remove("revealing")', set_mode_src)
        self.assertIn("extraInner.replaceChildren()", set_mode_src)

        # Mixed mode review history tracks earlier rounds so Back on Fact Check result never re-shows itself
        self.assertIn("mixedReviewHistory", scripts)
        self.assertIn("findMixedPreviousEntry", scripts)

        # History & round review templates also remove orange/amber partly verdict indicators
        history_html = (TEMPLATES / "game_history.html").read_text(encoding="utf-8")
        self.assertIn("#game-history .rv-verdict.partly { background: hsl(142, 26%, 47%); }", history_html)
        round_review_html = (TEMPLATES / "game_round_review.html").read_text(encoding="utf-8")
        self.assertNotIn("bg-amber-100", round_review_html)
        self.assertIn("window.selectVerdictColor = selectVerdictColor;", round_review_html)

    def test_fact_and_morph_css_include_two_column_split_and_mobile_overflow_guards(self):
        fg_css = (STATIC_CSS / "fact_game.css").read_text(encoding="utf-8")
        mg_css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")

        for token in (
            ".fg-source-stage",
            ".fg-side-body",
            ".fg-side-footer",
            ".fg-actions.fg-actions-bar",
            ".fg-actions.fg-actions-result",
            "grid-template-columns: max-content minmax(0, 1fr);",
            "clamp(24rem, 30vw, 30rem)",
            ".fg-option.is-selected",
            ".fg-previous-page",
            ".fg-previous-body",
            ".fg-previous-return",
            "overflow-x: hidden;",
            "overflow-wrap: anywhere;",
            "@media (max-width: 479px)",
        ):
            self.assertIn(token, fg_css)
        self.assertNotIn(".fg-previous-dialog", fg_css)

        for token in (
            "overflow-x: hidden;",
            "overflow-wrap: anywhere;",
            "@media (max-width: 479px)",
            ".mg-match-grid--9 .mg-tile-nv",
        ):
            self.assertIn(token, mg_css)

    def test_zero_prose_dashes_in_modified_templates_and_js(self):
        comment_re = re.compile(r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/|<!--.*?-->", re.DOTALL)
        for rel in (
            "fact_game.html",
            "includes/fact_game_question.html",
            "includes/fact_game_result.html",
        ):
            cleaned = comment_re.sub("", (TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                self.assertIsNone(PROSE_DASH_RE.search(cleaned))

        fg_js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")
        js_line_comment_re = re.compile(r"(^|[ \t])//[^\n]*", re.MULTILINE)
        js_string_re = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
        cleaned_js = js_line_comment_re.sub(r"\1", comment_re.sub("", fg_js))
        self.assertNotIn("\u2014", cleaned_js)
        self.assertNotIn("\u2013", cleaned_js)
        for literal in js_string_re.findall(cleaned_js):
            self.assertIsNone(PROSE_DASH_RE.search(literal), f"Found prohibited dash in fact_game.js: {literal}")


class SelectGradientAndFactCheckRuntimeTests(SimpleTestCase):
    """Node.js runtime tests for selectVerdictColor and FactGameCard select-then-submit behavior."""

    def test_select_verdict_color_gradient_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        for template_name in ("game_play.html", "game_round_review.html"):
            html = (TEMPLATES / template_name).read_text(encoding="utf-8")
            parsed = _parse_html(html)
            script_text = "\n".join(parsed.scripts)
            fn_src = _extract_js_function(script_text, "selectVerdictColor")

            harness = (
                fn_src
                + "\n"
                + r"""
const out = {
  perfect: selectVerdictColor({ mode: "select", verdict: "right", grid: { right: 3, members: 3, wrong: 0 } }),
  fully_wrong: selectVerdictColor({ mode: "select", verdict: "wrong", grid: { right: 0, members: 3, wrong: 2 } }),
  partly_1_of_3: selectVerdictColor({ mode: "select", verdict: "partly", grid: { right: 1, members: 3, wrong: 0 } }),
  partly_2_of_3: selectVerdictColor({ mode: "select", verdict: "partly", grid: { right: 2, members: 3, wrong: 0 } }),
  mixed_mostly_right: selectVerdictColor({ mode: "select", verdict: "wrong", grid: { right: 3, members: 4, wrong: 1 } }),
  mixed_balanced: selectVerdictColor({ mode: "select", verdict: "wrong", grid: { right: 1, members: 2, wrong: 1 } }),
  mixed_mostly_wrong: selectVerdictColor({ mode: "select", verdict: "wrong", grid: { right: 1, members: 4, wrong: 3 } }),
  mixed_very_wrong: selectVerdictColor({ mode: "select", verdict: "wrong", grid: { right: 1, members: 5, wrong: 6 } }),
  odd_multi_partly: selectVerdictColor({ mode: "odd", verdict: "partly", grid: { found: 1, count: 2, odds: [0, 3], wrong: 0 } }),
  round_review_select: selectVerdictColor({ mode: "select", verdict: "partly", truth_select: { right: 1, members: 2, wrong: 0 } }),
  unvalidated: selectVerdictColor({ mode: "select", verdict: null, grid: { right: 0, members: 0, wrong: 0 } }),
  skipped: selectVerdictColor({ mode: "select", skipped: true, verdict: null, grid: { right: 0, members: 3, wrong: 0 } }),
  classify_ignored: selectVerdictColor({ mode: "classify", verdict: "partly", grid: null }),
};
console.log(JSON.stringify(out));
"""
            )
            with self.subTest(template=template_name):
                proc = subprocess.run([node, "-e", harness], capture_output=True, text=True, check=True)
                res = json.loads(proc.stdout)

                # Perfect = vibrant green; fully wrong = vibrant red
                self.assertEqual(res["perfect"], "hsl(142, 71%, 45%)")
                self.assertEqual(res["fully_wrong"], "hsl(0, 84%, 60%)")

                # Partial with 0 wrong: green hue (142), strictly increasing saturation from 1/3 -> 2/3 -> 3/3
                p1 = _parse_hsl(res["partly_1_of_3"])
                p2 = _parse_hsl(res["partly_2_of_3"])
                p3 = _parse_hsl(res["perfect"])
                self.assertEqual((p1[0], p2[0], p3[0]), (142, 142, 142))
                self.assertLess(p1[1], p2[1])
                self.assertLess(p2[1], p3[1])

                # Mixed balanced (F1 = 0.5) is near-neutral grey (S <= 15%)
                bal = _parse_hsl(res["mixed_balanced"])
                self.assertLessEqual(bal[1], 15)

                # Mixed mostly right -> green-grey (hue 142), more saturated than balanced but less than perfect
                mr = _parse_hsl(res["mixed_mostly_right"])
                self.assertEqual(mr[0], 142)
                self.assertGreater(mr[1], bal[1])
                self.assertLess(mr[1], p3[1])

                # Mixed mostly wrong -> red-grey (hue 0), increasing saturation as errors grow toward vibrant red
                mw = _parse_hsl(res["mixed_mostly_wrong"])
                vw = _parse_hsl(res["mixed_very_wrong"])
                fw = _parse_hsl(res["fully_wrong"])
                self.assertEqual((mw[0], vw[0], fw[0]), (0, 0, 0))
                self.assertLess(mw[1], vw[1])
                self.assertLess(vw[1], fw[1])

                # Multi-target Odd One Out & round review truth_select both resolve to green-grey
                odd_c = _parse_hsl(res["odd_multi_partly"])
                self.assertEqual(odd_c[0], 142)
                rr_c = _parse_hsl(res["round_review_select"])
                self.assertEqual(rr_c[0], 142)

                # Never orange anywhere
                for k, v in res.items():
                    if v is not None:
                        h, _s, _l = _parse_hsl(v)
                        self.assertIn(h, (0, 142), f"Unexpected hue in {k}: {v}")

                # Non-scored / skipped / other modes return null
                self.assertIsNone(res["unvalidated"])
                self.assertIsNone(res["skipped"])
                self.assertIsNone(res["classify_ignored"])

    def test_fact_game_card_enforces_select_then_submit_source_gate_and_back_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        fg_js_path = str((STATIC_JS / "fact_game.js").resolve())
        harness = r"""
const fs = require("fs");
const vm = require("vm");

function makeEl(tag, attrs = {}, parent = null) {
  const listeners = {};
  const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
  const el = {
    tagName: tag.toUpperCase(),
    attrs: { ...attrs },
    children: [],
    parentNode: parent,
    parentElement: parent,
    type: attrs.type || "",
    name: attrs.name || "",
    value: attrs.value || "",
    checked: Boolean(attrs.checked),
    disabled: "disabled" in attrs,
    hidden: "hidden" in attrs,
    textContent: attrs.text || "",
    scrollTop: 0,
    style: {},
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      toggle(c, force) {
        if (force === undefined) { if (classes.has(c)) classes.delete(c); else classes.add(c); return classes.has(c); }
        if (force) classes.add(c); else classes.delete(c);
        return classes.has(c);
      },
      contains(c) { return classes.has(c); },
    },
    getAttribute(k) { return k in el.attrs ? String(el.attrs[k]) : null; },
    setAttribute(k, v) { el.attrs[k] = String(v); },
    removeAttribute(k) { delete el.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || el;
      let cur = el;
      while (cur) {
        (cur._listeners[ev.type] || []).forEach((fn) => fn(ev));
        if (!ev.bubbles) break;
        cur = cur.parentNode;
      }
      return !ev.defaultPrevented;
    },
    click() {
      const ev = { type: "click", bubbles: true, target: el, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      el.dispatchEvent(ev);
      return ev;
    },
    focus() {},
    getBoundingClientRect() { return { top: 0, bottom: 100 }; },
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((part) => {
        if (part.startsWith(".")) return classes.has(part.slice(1));
        if (part === "form[data-fg='answer']") return el.tagName === "FORM" && el.getAttribute("data-fg") === "answer";
        if (part === "form[data-fg='next']") return el.tagName === "FORM" && el.getAttribute("data-fg") === "next";
        if (part === "input[name='pick']") return el.tagName === "INPUT" && el.name === "pick";
        if (part === "input[name='pick']:checked") return el.tagName === "INPUT" && el.name === "pick" && el.checked;
        if (part === "input[name='source_opened'][data-fg-source-opened]") return el.tagName === "INPUT" && el.name === "source_opened" && el.getAttribute("data-fg-source-opened") !== null;
        if (part === "button[data-pick]") return el.tagName === "BUTTON" && el.getAttribute("data-pick") !== null;
        if (part === "[data-testid='fg-open']") return el.getAttribute("data-testid") === "fg-open";
        if (part === "[data-testid='fg-answer']") return el.getAttribute("data-testid") === "fg-answer";
        if (part === "[data-testid='fg-back']") return el.getAttribute("data-testid") === "fg-back";
        if (part === "[data-testid='fg-next']") return el.getAttribute("data-testid") === "fg-next";
        if (part === "[data-testid='fg-result']") return el.getAttribute("data-testid") === "fg-result";
        if (part === "[data-testid='fg-nothing-left']") return el.getAttribute("data-testid") === "fg-nothing-left";
        if (part === "[data-fg='back']") return el.getAttribute("data-fg") === "back";
        if (part === "[data-fg='source-reminder']") return el.getAttribute("data-fg") === "source-reminder";
        if (part === "[data-fg='else']") return el.getAttribute("data-fg") === "else";
        if (part === "[data-fg-open-label]") return el.getAttribute("data-fg-open-label") !== null;
        if (part === "[data-fg-spin]") return el.getAttribute("data-fg-spin") !== null;
        return false;
      });
    },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      (function walk(node) {
        node.children.forEach((child) => {
          if (child.matches(sel)) out.push(child);
          walk(child);
        });
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    appendChild(child) {
      child.parentNode = el;
      child.parentElement = el;
      el.children.push(child);
      return child;
    },
    remove() {
      if (el.parentNode) {
        el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
        el.parentNode = null;
      }
    },
    _listeners: listeners,
  };
  return el;
}

function buildQuestionDom(parent) {
  parent.children = [];
  const form = makeEl("form", { class: "fg-card", action: "/game/source/answer/", "data-fg": "answer", "data-fg-style": "mcq", "data-fg-needs-source": "1" }, parent);
  parent.appendChild(form);
  const srcInp = makeEl("input", { type: "hidden", name: "source_opened", value: "0", "data-fg-source-opened": "" }, form);
  form.appendChild(srcInp);
  const openLink = makeEl("a", { class: "fg-open-btn", "data-testid": "fg-open", href: "https://example.org/src" }, form);
  const openLbl = makeEl("span", { "data-fg-open-label": "", text: "Open the source" }, openLink);
  openLink.appendChild(openLbl);
  form.appendChild(openLink);

  const reminder = makeEl("p", { "data-fg": "source-reminder", hidden: "" }, form);
  form.appendChild(reminder);

  const fieldset = makeEl("fieldset", { class: "fg-options", "data-fg-source-locked": "1" }, form);
  form.appendChild(fieldset);

  const labels = [];
  const radios = [];
  ["opt:0", "opt:1", "none"].forEach((val) => {
    const lbl = makeEl("label", { class: "fg-option" }, fieldset);
    const rad = makeEl("input", { type: "radio", name: "pick", value: val }, lbl);
    rad.form = form;
    let _checked = false;
    Object.defineProperty(rad, "checked", {
      get() { return _checked; },
      set(v) {
        _checked = Boolean(v);
        if (_checked) {
          radios.forEach((other) => { if (other !== rad) other.checked = false; });
        }
      },
      configurable: true,
    });
    lbl.appendChild(rad);
    fieldset.appendChild(lbl);
    labels.push(lbl);
    radios.push(rad);
  });

  const elseBox = makeEl("div", { "data-fg": "else", hidden: "" }, fieldset);
  fieldset.appendChild(elseBox);
  const skipBtn = makeEl("button", { type: "button", "data-pick": "skip", "data-testid": "fg-skip" }, form);
  const backBtn = makeEl("button", { type: "button", "data-fg": "back", "data-testid": "fg-back", "aria-disabled": "true" }, form);
  const submitBtn = makeEl("button", { type: "submit", "data-testid": "fg-answer", disabled: "" }, form);
  form.appendChild(skipBtn);
  form.appendChild(backBtn);
  form.appendChild(submitBtn);
  return { form, srcInp, openLink, reminder, fieldset, labels, radios, elseBox, skipBtn, backBtn, submitBtn };
}

function buildResultDom(parent, rowId) {
  parent.children = [];
  const card = makeEl("div", { class: "fg-card", "data-testid": "fg-result", "data-fg-row-id": String(rowId) }, parent);
  parent.appendChild(card);
  const footer = makeEl("div", { class: "fg-side-footer" }, card);
  card.appendChild(footer);
  const nextForm = makeEl("form", { "data-fg": "next" }, footer);
  footer.appendChild(nextForm);
  const backBtn = makeEl("button", { type: "button", "data-fg": "back", "data-testid": "fg-back", "aria-disabled": "true" }, nextForm);
  const nextBtn = makeEl("button", { type: "submit", "data-testid": "fg-next" }, nextForm);
  nextForm.appendChild(backBtn);
  nextForm.appendChild(nextBtn);
  return { card, footer, nextForm, backBtn, nextBtn };
}

class FakeFormData {
  constructor(form) {
    this.map = new Map();
    if (form) {
      form.querySelectorAll("input[name='source_opened'][data-fg-source-opened]").forEach((i) => this.map.set(i.name, i.value));
      const checked = form.querySelector("input[name='pick']:checked");
      if (checked) this.map.set("pick", checked.value);
    }
  }
  set(k, v) { this.map.set(k, String(v)); }
  get(k) { return this.map.get(k); }
}

let nowMs = 10000;
const fetchCalls = [];
let nextResultRowId = 101;
const hostEl = makeEl("div", { id: "mixed-extra" });
const cardEl = makeEl("div", { id: "mixed-extra-inner" }, hostEl);
hostEl.appendChild(cardEl);
const prevDialog = makeEl("div", { id: "fg-previous-dialog", class: "fg-previous-page", hidden: true });
prevDialog.hidden = true;
const prevBody = makeEl("div", { id: "fg-previous-body" }, prevDialog);
prevDialog.appendChild(prevBody);
const prevFoot = makeEl("div", { "data-fg-previous-foot": "" }, prevDialog);
prevDialog.appendChild(prevFoot);

let lastDom = null;
Object.defineProperty(cardEl, "innerHTML", {
  set(html) {
    this._html = html;
    if (html === "__Q__") lastDom = buildQuestionDom(cardEl);
    else if (html && html.startsWith("__R:")) lastDom = buildResultDom(cardEl, html.slice(4));
    else cardEl.children = [];
  },
  get() { return this._html || ""; },
});

const sandbox = {
  console,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  setTimeout: () => 1,
  clearTimeout: () => {},
  FormData: FakeFormData,
  Event: class FakeEvent { constructor(type, opts) { this.type = type; this.bubbles = Boolean(opts && opts.bubbles); } },
  fetch(url, opts) {
    const fd = opts.body;
    fetchCalls.push({ url, pick: fd.get("pick"), source_opened: fd.get("source_opened") });
    const rid = nextResultRowId++;
    return Promise.resolve({
      ok: true,
      json: () => Promise.resolve({ ok: true, card: "__R:" + rid }),
    });
  },
  document: {
    createElement(tag) { return makeEl(tag); },
    getElementById(id) {
      if (id === "fg-previous-dialog") return prevDialog;
      if (id === "fg-previous-body") return prevBody;
      return null;
    },
    querySelector() { return null; },
  },
  window: null,
};
sandbox.window = sandbox;
sandbox.innerHeight = 800;

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const host = sandbox.window.FactGameCard.createHost({
  hostEl,
  cardEl,
  isActive: () => true,
});

(async () => {
  // Mount Question 1
  host.mountHtml("__Q__");
  nowMs += 1000;
  let q = lastDom;

  // 1. Clicking option BEFORE opening source must block, clear, keep Submit disabled, and fire 0 fetches
  const lockedClick = q.labels[0].click();
  const afterLockedClick = {
    prevented: lockedClick.defaultPrevented,
    submitDisabled: q.submitBtn.disabled,
    reminderHidden: q.reminder.hidden,
    reminderText: q.reminder.textContent,
    fetchCount: fetchCalls.length,
  };

  // 2. Digit 1 and Space before opening source must fire 0 fetches
  host.handleKeydown({ key: "1", target: hostEl, repeat: false, preventDefault() {} });
  host.handleKeydown({ key: " ", target: q.radios[0], repeat: false, preventDefault() {} });
  const afterLockedKeysFetches = fetchCalls.length;

  // 3. Click Open the source -> unlocks form
  q.openLink.click();
  const afterOpen = {
    sourceOpenedVal: q.srcInp.value,
    openDoneClass: q.openLink.classList.contains("fg-open-done"),
    submitStillDisabled: q.submitBtn.disabled,
  };

  // 4. Select option 0 via click + change -> ONLY selects, enables Submit, marks .is-selected, fires 0 fetches!
  q.radios[0].checked = true;
  q.radios[0].dispatchEvent({ type: "change", bubbles: true, target: q.radios[0] });
  const afterSelectOption = {
    option0Selected: q.labels[0].classList.contains("is-selected"),
    option1Selected: q.labels[1].classList.contains("is-selected"),
    submitDisabled: q.submitBtn.disabled,
    fetchCount: fetchCalls.length,
  };

  // 5. Pressing digit 2 selects option 1 without submitting
  host.handleKeydown({ key: "2", target: hostEl, repeat: false, preventDefault() {} });
  const afterDigit2 = {
    option0Selected: q.labels[0].classList.contains("is-selected"),
    option1Selected: q.labels[1].classList.contains("is-selected"),
    fetchCount: fetchCalls.length,
  };

  // 6. Pressing Space on radio during question phase MUST NOT submit!
  host.handleKeydown({ key: " ", target: q.radios[1], repeat: false, preventDefault() {} });
  const afterSpaceFetchCount = fetchCalls.length;

  // 7. Pressing Enter submits selected option (opt:1)
  host.handleKeydown({ key: "Enter", target: q.radios[1], repeat: false, preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  const afterEnterSubmit = {
    fetchCount: fetchCalls.length,
    firstFetch: fetchCalls[0],
    result1BackDisabled: lastDom.backBtn.getAttribute("aria-disabled"),
  };

  // 8. Mount Question 2 -> Back is enabled (can review Result 1)
  host.mountHtml("__Q__");
  nowMs += 1000;
  q = lastDom;
  const q2BackDisabled = q.backBtn.getAttribute("aria-disabled");

  // Unlock, select opt:0, submit Q2 via form submit -> Result 2 has Back enabled (opens Result 1)
  q.openLink.click();
  q.radios[0].checked = true;
  q.radios[0].dispatchEvent({ type: "change", bubbles: true, target: q.radios[0] });
  q.form.dispatchEvent({ type: "submit", bubbles: true, target: q.form, preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  const result2BackDisabled = lastDom.backBtn.getAttribute("aria-disabled");
  lastDom.backBtn.click();
  const prevDialogOpenedWithResult1 = !prevDialog.hidden && sandbox.window.FactGameCard.isPreviousOpen() && prevBody.innerHTML === "__R:101";

  console.log(JSON.stringify({
    afterLockedClick,
    afterLockedKeysFetches,
    afterOpen,
    afterSelectOption,
    afterDigit2,
    afterSpaceFetchCount,
    afterEnterSubmit,
    q2BackDisabled,
    result2BackDisabled,
    prevDialogOpenedWithResult1,
  }));
})();
"""
        proc = subprocess.run(
            [node, "-e", harness, fg_js_path],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)

        # Source-open gate holds before clicking Open the source
        self.assertTrue(res["afterLockedClick"]["prevented"])
        self.assertTrue(res["afterLockedClick"]["submitDisabled"])
        self.assertFalse(res["afterLockedClick"]["reminderHidden"])
        self.assertEqual(res["afterLockedClick"]["reminderText"], "Open the source first before choosing an answer.")
        self.assertEqual(res["afterLockedClick"]["fetchCount"], 0)
        self.assertEqual(res["afterLockedKeysFetches"], 0)

        # Open source unlocks form, keeps Submit disabled until an option is chosen
        self.assertEqual(res["afterOpen"]["sourceOpenedVal"], "1")
        self.assertTrue(res["afterOpen"]["openDoneClass"])
        self.assertTrue(res["afterOpen"]["submitStillDisabled"])

        # Selecting an option highlights .is-selected, enables Submit, and NEVER auto-submits
        self.assertTrue(res["afterSelectOption"]["option0Selected"])
        self.assertFalse(res["afterSelectOption"]["option1Selected"])
        self.assertFalse(res["afterSelectOption"]["submitDisabled"])
        self.assertEqual(res["afterSelectOption"]["fetchCount"], 0)

        # Digit 2 switches selection without submitting
        self.assertFalse(res["afterDigit2"]["option0Selected"])
        self.assertTrue(res["afterDigit2"]["option1Selected"])
        self.assertEqual(res["afterDigit2"]["fetchCount"], 0)

        # Space key during question phase NEVER auto-submits
        self.assertEqual(res["afterSpaceFetchCount"], 0)

        # Enter submits the chosen option and Result #1 disables Back (no earlier round)
        self.assertEqual(res["afterEnterSubmit"]["fetchCount"], 1)
        self.assertEqual(res["afterEnterSubmit"]["firstFetch"]["pick"], "opt:1")
        self.assertEqual(res["afterEnterSubmit"]["firstFetch"]["source_opened"], "1")
        self.assertEqual(res["afterEnterSubmit"]["result1BackDisabled"], "true")

        # Question #2 enables Back; Result #2 enables Back and opens Result #1 (not Result #2)
        self.assertEqual(res["q2BackDisabled"], "false")
        self.assertEqual(res["result2BackDisabled"], "false")
        self.assertTrue(res["prevDialogOpenedWithResult1"])
