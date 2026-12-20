"""
Regression tests for Stream D: Fact Check Shell & History Session Review UI standardization.
Covers audit items: B4, B7, B8, B9-fact, #1, #3, #5, #7, #12, #14, #15, #16, #19, #22-fact, #25, #26, #27, #28.
"""
from datetime import timedelta
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    fact_game,
    game_rewards,
    game_session_review,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import (
    GamePreference,
    MorphGameAnswer,
    MorphPartConsensus,
)
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, ReadingCase
from beetlesgallery.beetles_app.test_game import GameCase
from beetlesgallery.beetles_app.testing import make_beetle, make_image

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
STATIC_CSS = BASE / "static" / "css"
STATIC_JS = BASE / "static" / "js"

PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")
COMMENT_RE = re.compile(
    r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/|<!--.*?-->",
    re.DOTALL,
)


class FactCheckShellStandardizationTests(SimpleTestCase):
    """Static & asset guards for Fact Check shell items B4, B9-fact, #1, #3, #5, #7, #12, #14, #15, #16, #19, #22-fact."""

    def test_duplicate_toolbar_back_removed_and_previous_dialog_extracted(self):
        tpl = (TEMPLATES / "fact_game.html").read_text(encoding="utf-8")
        prev_inc = TEMPLATES / "includes" / "fact_game_previous.html"
        css = (STATIC_CSS / "fact_game.css").read_text(encoding="utf-8")

        # B4: no duplicate #fg-back-btn in .fg-toolbar; dead .fg-modes and .fg-focus-line CSS removed
        self.assertNotIn('id="fg-back-btn"', tpl)
        self.assertNotIn(".fg-modes", css)
        self.assertNotIn(".fg-focus-line", css)
        self.assertNotIn(".fg-toolbar .fg-back-btn", css)

        # #22-fact: #fg-previous-dialog extracted to shared include
        self.assertTrue(prev_inc.is_file())
        prev_src = prev_inc.read_text(encoding="utf-8")
        self.assertIn('id="fg-previous-dialog"', prev_src)
        self.assertIn('id="fg-previous-body"', prev_src)
        self.assertIn('{% include "beetles/includes/fact_game_previous.html" %}', tpl)

    def test_consent_height_header_chip_info_footer_focus_and_empty_state_css_and_js(self):
        tpl = (TEMPLATES / "fact_game.html").read_text(encoding="utf-8")
        q_tpl = (TEMPLATES / "includes" / "fact_game_question.html").read_text(encoding="utf-8")
        r_tpl = (TEMPLATES / "includes" / "fact_game_result.html").read_text(encoding="utf-8")
        css = (STATIC_CSS / "fact_game.css").read_text(encoding="utf-8")
        js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")

        # B9-fact: consent banner height fix
        self.assertIn("body.consent-showing #fact-game.fg-page { bottom: var(--consent-h, 0px); height: auto; }", css)

        # #1: pop scale(1.18), reduced-motion guard, inner span ellipsis, tooltip without "beetles", mobile right gap
        self.assertIn("transform: scale(1.18)", css)
        self.assertIn(".fg-goal-chip.pop { animation: none; }", css)
        self.assertIn(".fg-goal-chip > span", css)
        self.assertIn(".fg-header-right { gap: 0.25rem; }", css)
        self.assertNotIn("beetles today", tpl)
        self.assertNotIn("beetles today", js)
        self.assertIn("of {{ today_goal }} today.", tpl)

        # #3: Info dialog Cookie settings + Take walkthrough; Focus dialog color, grid, placeholder
        self.assertIn("data-fg-tour", tpl)
        self.assertIn("Take walkthrough", tpl)
        self.assertIn("data-open-consent", tpl)
        self.assertIn("Cookie settings", tpl)
        self.assertIn("window.gameTour.open()", js)
        self.assertIn("grid-template-columns: repeat(auto-fit, minmax(8.25rem, 1fr))", css)
        self.assertIn(".fg-rank-btn.fg-rank-active { background: #6b7280; border-color: #6b7280;", css)
        self.assertIn('"All taxa (no taxon filter)"', js)

        # #5: Unified hero empty state + "Show everything" + Exit via data-game-exit + boxed .fg-error
        self.assertIn("Show everything", q_tpl)
        self.assertNotIn("Clear focus", q_tpl)
        self.assertIn("fg-empty-icon", q_tpl)
        self.assertIn("data-game-exit", q_tpl)
        self.assertIn("fg-empty-back", q_tpl)
        self.assertIn("background: #fef2f2;", css)
        self.assertIn("border: 1px solid #fecaca;", css)
        self.assertIn("color: #991b1b;", css)

        # #7 & #12: Prompt sizes & no <kbd>1..5</kbd> inside any .fg-option label
        self.assertIn("font-size: 1rem;", css)
        self.assertIn("font-size: 1.0625rem;", css)
        opt_labels = re.findall(r'<label class="fg-option[^"]*"[^>]*>.*?</label>', q_tpl, re.DOTALL)
        self.assertGreaterEqual(len(opt_labels), 6)
        for lbl in opt_labels:
            self.assertNotIn("<kbd", lbl)

        # #14: Spinner on LEFT of Submit and Next; disabled Previous & Submit borders; sticky footer padding
        self.assertRegex(q_tpl, r'data-testid="fg-answer"[^>]*><span[^>]*data-fg-spin[^>]*></span><span>Submit</span>')
        self.assertRegex(r_tpl, r'data-testid="fg-next"[^>]*><span[^>]*data-fg-spin[^>]*></span><span>Next</span>')
        self.assertIn("border-color: #e5e7eb;", css)
        self.assertIn("cursor: default;", css)

        # #15 & #19: Borderless inline verdict + detail + Your pick + curators
        self.assertIn("border: 0;", css)
        self.assertIn(".fg-verdict-detail", css)
        self.assertIn('data-testid="fg-verdict-detail"', r_tpl)
        self.assertNotIn("Your answer", r_tpl)
        self.assertNotIn("editors", r_tpl)
        self.assertNotIn("an editor", r_tpl)

    def test_embedded_host_renders_retry_button_on_server_and_network_errors_in_node(self):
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
    className: attrs.class || "",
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
        if (part.startsWith(".")) return classes.has(part.slice(1)) || el.className.split(/\s+/).includes(part.slice(1));
        if (part === "form[data-fg='answer']") return el.tagName === "FORM" && el.getAttribute("data-fg") === "answer";
        if (part === "input[name='pick']") return el.tagName === "INPUT" && el.name === "pick";
        if (part === "input[name='pick']:checked") return el.tagName === "INPUT" && el.name === "pick" && el.checked;
        if (part === "input[name='source_opened'][data-fg-source-opened]") return el.tagName === "INPUT" && el.name === "source_opened" && el.getAttribute("data-fg-source-opened") !== null;
        if (part === "[data-testid='fg-answer']") return el.getAttribute("data-testid") === "fg-answer";
        if (part === "[data-testid='fg-retry']") return el.getAttribute("data-testid") === "fg-retry";
        if (part === "[data-testid='fg-result']") return el.getAttribute("data-testid") === "fg-result";
        if (part === "[data-testid='fg-nothing-left']") return el.getAttribute("data-testid") === "fg-nothing-left";
        if (part === "[data-testid='fg-back']") return el.getAttribute("data-testid") === "fg-back";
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
    removeChild(child) {
      el.children = el.children.filter((c) => c !== child);
      child.parentNode = null;
      return child;
    },
    _listeners: listeners,
  };
  Object.defineProperty(el, "textContent", {
    get() { return this._text || ""; },
    set(v) { this._text = String(v); this.children = []; },
  });
  if (attrs.text) el._text = attrs.text;
  return el;
}

let nowMs = 10000;
let mode = "500";
let fetchCount = 0;
const hostEl = makeEl("div", { id: "mixed-extra" });
const cardEl = makeEl("div", { id: "mixed-extra-inner" }, hostEl);
hostEl.appendChild(cardEl);

const form = makeEl("form", { class: "fg-card", action: "/game/source/answer/", "data-fg": "answer" }, cardEl);
cardEl.appendChild(form);
const srcInp = makeEl("input", { type: "hidden", name: "source_opened", value: "1", "data-fg-source-opened": "" }, form);
const rad = makeEl("input", { type: "radio", name: "pick", value: "opt:0", checked: true }, form);
rad.form = form;
const errBox = makeEl("p", { class: "fg-error", hidden: "" }, form);
const submitBtn = makeEl("button", { type: "submit", "data-testid": "fg-answer" }, form);
form.appendChild(srcInp);
form.appendChild(rad);
form.appendChild(errBox);
form.appendChild(submitBtn);

class FakeFormData {
  constructor() { this.m = new Map([["pick", "opt:0"], ["source_opened", "1"]]); }
  set(k, v) { this.m.set(k, String(v)); }
  get(k) { return this.m.get(k); }
}

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object,
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  setTimeout: () => 1,
  clearTimeout: () => {},
  FormData: FakeFormData,
  Event: class { constructor(t) { this.type = t; } },
  fetch() {
    fetchCount += 1;
    if (mode === "500") {
      mode = "net";
      return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({ error: "Server error" }) });
    }
    if (mode === "net") {
      mode = "ok";
      return Promise.reject(new Error("offline"));
    }
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, card: "" }) });
  },
  document: {
    createElement(tag) { return makeEl(tag); },
    getElementById() { return null; },
    querySelector() { return null; },
  },
  window: null,
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const host = sandbox.window.FactGameCard.createHost({ hostEl, cardEl, isActive: () => true });

(async () => {
  nowMs += 1000;
  form.dispatchEvent({ type: "submit", bubbles: true, target: form, preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  const retryAfter500 = errBox.querySelector("[data-testid='fg-retry']");
  const hasRetry500 = Boolean(retryAfter500 && !errBox.hidden);

  // Clicking Retry triggers network error, which ALSO shows Retry button
  nowMs += 1000;
  retryAfter500.click();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  const retryAfterNet = errBox.querySelector("[data-testid='fg-retry']");
  const hasRetryNet = Boolean(retryAfterNet && !errBox.hidden);

  // Clicking Retry again succeeds
  nowMs += 1000;
  retryAfterNet.click();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  console.log(JSON.stringify({ hasRetry500, hasRetryNet, fetchCount }));
})();
"""
        proc = subprocess.run([node, "-e", harness, fg_js_path], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)
        self.assertTrue(res["hasRetry500"])
        self.assertTrue(res["hasRetryNet"])
        self.assertEqual(res["fetchCount"], 3)

    def test_unavailable_page_wires_walkthrough_consent_exit_and_previous_closes_popover_in_node(self):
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
    hidden: "hidden" in attrs,
    open: "open" in attrs,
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
    setAttribute(k, v) { el.attrs[k] = String(v); if (k === "open") el.open = true; },
    removeAttribute(k) { delete el.attrs[k]; if (k === "open") el.open = false; },
    showModal() { el.open = true; el.attrs.open = ""; },
    close() { el.open = false; delete el.attrs.open; },
    focus() {},
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || el;
      ev.defaultPrevented = Boolean(ev.defaultPrevented);
      ev.preventDefault = ev.preventDefault || function () { ev.defaultPrevented = true; };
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
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((part) => {
        if (part.startsWith("#")) return el.getAttribute("id") === part.slice(1);
        if (part.startsWith(".")) return classes.has(part.slice(1));
        const m = part.match(/^([a-z]+)?\[([^\]=]+)(?:=['"]?([^'"\]]+)['"]?)?\]$/i);
        if (m) {
          if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
          const got = el.getAttribute(m[2]);
          return m[3] === undefined ? got !== null : got === m[3];
        }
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
    _listeners: listeners,
  };
  if (parent) parent.appendChild(el);
  return el;
}

const docRoot = makeEl("html");
const root = makeEl("div", { id: "fact-game", "data-home-url": "/game/" }, docRoot);
// Intentionally omit #fg-card and #fg-stage to match available=False unavailable page
const infoDlg = makeEl("dialog", { id: "fg-info-dialog" }, root);
const tourBtn = makeEl("button", { type: "button", id: "fg-tour-btn", "data-fg-tour": "" }, infoDlg);
const consentBtn = makeEl("button", { type: "button", "data-open-consent": "" }, infoDlg);
const exitBtn = makeEl("a", { href: "/game/", "data-game-exit": "" }, root);
const prevDlg = makeEl("div", { id: "fg-previous-dialog", hidden: "" }, root);
const prevBody = makeEl("div", { id: "fg-previous-body" }, prevDlg);
Object.defineProperty(prevBody, "innerHTML", { set() {}, get() { return ""; } });

let tourOpened = 0;
let consentOpened = 0;
let exitOpened = 0;
let popoverOpen = true;
let popoverClosed = 0;
consentBtn.addEventListener("click", () => { consentOpened += 1; });

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, URL,
  Date, performance: { now: () => 1000 },
  matchMedia: () => ({ matches: true }),
  gameTour: { open() { tourOpened += 1; } },
  GameExitModal: { open() { exitOpened += 1; } },
  GameProgressPopover: {
    isOpen() { return popoverOpen; },
    close() { popoverOpen = false; popoverClosed += 1; },
  },
  document: {
    createElement(tag) { return makeEl(tag); },
    getElementById(id) { return docRoot.querySelector("#" + id); },
    querySelector(sel) { return docRoot.querySelector(sel); },
    addEventListener() {},
  },
  window: null,
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

infoDlg.showModal();
tourBtn.click();
const tourClosedInfo = !infoDlg.open;

infoDlg.showModal();
const consentEv = consentBtn.click();
const consentClosedInfo = !infoDlg.open && !consentEv.defaultPrevented;

exitBtn.click();

sandbox.window.FactGameCard.openPrevious("<div>prev</div>");

console.log(JSON.stringify({
  tourOpened,
  tourClosedInfo,
  consentOpened,
  consentClosedInfo,
  exitOpened,
  popoverOpen,
  popoverClosed,
}));
"""
        proc = subprocess.run([node, "-e", harness, fg_js_path], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)
        self.assertEqual(res["tourOpened"], 1)
        self.assertTrue(res["tourClosedInfo"])
        self.assertEqual(res["consentOpened"], 1)
        self.assertTrue(res["consentClosedInfo"])
        self.assertEqual(res["exitOpened"], 1)
        self.assertFalse(res["popoverOpen"])
        self.assertEqual(res["popoverClosed"], 1)


class FactCheckBackendFixesTests(ReadingCase):
    """Backend tests for B8 (during_play badge filter), #15 (verdict=='other' grey dot), #16 (0 pts hidden), #3 (GA cookie btn)."""

    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def test_b8_fact_answer_filters_gained_badges_by_during_play(self):
        # First memory recall right grants "recall1" (during_play=False) in _fact_badges()!
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        rec = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(rec)
        resp = self.client.post(reverse("fact_game_answer"), {"id": rec.pk, "pick": "yes"}).json()
        badge_titles = [e["title"] for e in resp["events"] if e.get("kind") == "badge"]
        # recall1 ("Good memory") has during_play=False and MUST NOT fire live during play
        self.assertFalse(game_rewards.BADGES["recall1"][3])
        self.assertNotIn("Good memory", badge_titles)
        # Meanwhile, every emitted badge MUST have during_play=True
        live_names = {name for _k, (name, _how, _ic, during_play) in game_rewards.BADGES.items() if during_play}
        for title in badge_titles:
            self.assertIn(title, live_names)

    def test_verdict_other_uses_neutral_grey_dot_and_hides_zero_pts_pill(self):
        # An editor settled h2 as True; Anna answers "no" on an open row -> verdict == "other" with neutral grey dot
        self.settle()
        row = self.hand(self.anna, fact_id="h2", source=SCHEDL, kind="real")
        resp = self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": "no"}).json()
        row.refresh_from_db()
        looked = fact_game.look(row)
        self.assertEqual(looked["verdict"], "other")
        self.assertEqual(looked["verdict_color"], "")
        card = resp["card"]
        self.assertIn("Recorded", card)
        self.assertNotIn("background: hsl(0,", card)
        # Paid reading earns +45 pts; when row.points == 0 on verdict == "other", the 0 pts pill is hidden
        FactGameAnswer.objects.filter(pk=row.pk).update(points=0.0)
        row.refresh_from_db()
        from django.template.loader import render_to_string
        from django.test import RequestFactory
        req = RequestFactory().get("/game/source/")
        req.user = self.anna
        zero_other_html = render_to_string(
            "beetles/includes/fact_game_result.html",
            {**fact_game.look(row), "areas": {"game_flag": True}},
            request=req,
        )
        self.assertNotIn('data-testid="fg-points"', zero_other_html)
        self.assertNotIn("0 pts", zero_other_html)

    def test_fact_other_verdict_is_neutral_recorded_in_history_session_review(self):
        # Settled-differently open answer (verdict == "other") stays neutral "Recorded" with scored=False in History
        self.settle()
        row = self.hand(self.anna, fact_id="h2", source=SCHEDL, kind="real")
        self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": "no"})
        row.refresh_from_db()
        looked = fact_game.look(row)
        self.assertEqual(looked["verdict"], "other")

        item = game_session_review._fact_item(row)
        self.assertEqual(item["fact_verdict"], "other")
        self.assertIsNone(item["verdict"])
        self.assertFalse(item["scored"])
        self.assertEqual(item["status_label"], "Recorded")
        self.assertEqual(item["verdict_color"], "")

        fb = game_session_review.sitting_session_feedback(self.anna, "source", row.pk)
        self.assertIsNotNone(fb)
        self.assertEqual(fb["scored"], 0)
        self.assertEqual(fb["right"], 0)
        self.assertEqual(fb["losses"]["answers"], 0)
        self.assertEqual(fb["losses"]["wrong"], 0)
        self.assertEqual(fb["losses"]["lost"], 0)

    @override_settings(GA_MEASUREMENT_ID="G-TEST12345")
    def test_info_dialog_shows_cookie_settings_when_ga_enabled(self):
        html = self.client.get(reverse("fact_game")).content.decode("utf-8")
        self.assertIn('data-testid="fg-cookie-settings"', html)
        self.assertIn("Cookie settings", html)
        self.assertIn('data-testid="fg-tour-btn"', html)
        self.assertIn("Take walkthrough", html)

    @override_settings(GA_MEASUREMENT_ID="G-TEST12345")
    def test_unavailable_fact_game_page_loads_fact_game_js_and_info_actions(self):
        with mock.patch.object(fact_game, "_Index", return_value=[]):
            html = self.client.get(reverse("fact_game")).content.decode("utf-8")
        self.assertIn('data-testid="fg-nothing"', html)
        self.assertNotIn('id="fg-card"', html)
        self.assertIn("js/fact_game.js", html)
        self.assertIn('data-testid="fg-tour-btn"', html)
        self.assertIn('data-testid="fg-cookie-settings"', html)


class HistorySessionReviewStandardizationTests(GameCase):
    """Backend & template tests for B7, #25, #26, #27, #28."""

    def setUp(self):
        super().setUp()
        self.img1 = make_image(image_file="tests/std_h1.jpg", image_width=800, image_height=600, is_validated=True)
        self.roi1 = make_beetle(image=self.img1, taxon=self.t_affinis, bbox="validated", aspect="dorsal")
        self.client.force_login(self.user)

    def test_b7_morph_locate_two_pick_partial_pin_review_stays_partly_not_right(self):
        MorphPartConsensus.objects.create(
            beetle_id=str(self.roi1.id),
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            x=0.50,
            y=0.40,
            settled=True,
            curator_verified=True,
            n_pins=3,
        )
        # 2-pick pin_review where slot 0 hits consensus target and slot 1 misses -> pin_hit=True, raw_verdict="partly"
        row = MorphGameAnswer.objects.create(
            player=self.user,
            question="b7-partial-1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            beetle_id=str(self.roi1.id),
            shown={
                "mode": "pin_review",
                "body_part_display": "pronotum",
                "species_name": "Xyleborus affinis",
                "chosen_slots": [0, 1],
                "review_pins": [
                    {"slot": 0, "label": "1", "x": 0.50, "y": 0.40},
                    {"slot": 1, "label": "2", "x": 0.90, "y": 0.90},
                ],
            },
            choice=MorphGameAnswer.Choice.MATCH,
            picked="0,1",
            pin_x=0.50,
            pin_y=0.40,
            pin_hit=True,
            pin_check=True,
            right=True,
            points=2.5,
            answered_at=timezone.now(),
        )
        item = game_session_review._morph_locate_item(
            row, {}, {str(self.roi1.id): self.roi1}, self.user
        )
        self.assertEqual(item["verdict"], "partly")
        self.assertTrue(item["scored"])
        self.assertEqual(item["morph_locate"]["chosen_slots"], [0, 1])

    def test_fact_item_deduplicates_skipped_and_exposes_flag_metadata(self):
        skipped_row = FactGameAnswer.objects.create(
            player=self.user,
            question="fc-skip-dedup",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.REAL,
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            source_id="src:skip-1",
            shown={
                "name": "Xyleborus affinis",
                "citation": "Doe (2025)",
                "link": "https://example.org/skip",
                "statement": {"text": "Pinus"},
            },
            choice=FactGameAnswer.Choice.SKIP,
            points=0.0,
            answered_at=timezone.now(),
        )
        item = game_session_review._fact_item(skipped_row)
        self.assertTrue(item["skipped"])
        self.assertEqual(item["fact"]["your_answer"], "")
        self.assertEqual(item["fact"]["verdict_text"], "")
        self.assertFalse(item["fact"]["can_flag"])

    def test_flagged_morph_picker_target_tile_is_not_missed_and_keeps_right_verdict(self):
        img2 = make_image(image_file="tests/std_h2.jpg", image_width=800, image_height=600, is_validated=True)
        roi2 = make_beetle(image=img2, taxon=self.t_affinis, bbox="validated", aspect="dorsal")
        img3 = make_image(image_file="tests/std_h3.jpg", image_width=800, image_height=600, is_validated=True)
        roi3 = make_beetle(image=img3, taxon=self.t_ferr, bbox="validated", aspect="dorsal")
        img4 = make_image(image_file="tests/std_h4.jpg", image_width=800, image_height=600, is_validated=True)
        roi4 = make_beetle(image=img4, taxon=self.t_ferr, bbox="validated", aspect="dorsal")

        row = MorphGameAnswer.objects.create(
            player=self.user,
            question="mp-flagged-target-1",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.REAL,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            beetle_id=str(self.roi1.id),
            shown={
                "format": MorphGameAnswer.Format.MATCH_BEETLE,
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "trait_title": "Pronotum: smooth",
                "target_slots": [0, 1],
                "flagged_slots": [0],
                "slots": [
                    {"slot": 0, "beetle_id": str(self.roi1.id), "species_id": self.t_affinis.valid_species_id, "species_name": "Xyleborus affinis", "state": "smooth"},
                    {"slot": 1, "beetle_id": str(roi2.id), "species_id": self.t_affinis.valid_species_id, "species_name": "Xyleborus affinis", "state": "smooth"},
                    {"slot": 2, "beetle_id": str(roi3.id), "species_id": self.t_ferr.valid_species_id, "species_name": "Xyleborus ferrugineus", "state": "rough"},
                    {"slot": 3, "beetle_id": str(roi4.id), "species_id": self.t_ferr.valid_species_id, "species_name": "Xyleborus ferrugineus", "state": "rough"},
                ],
            },
            choice=MorphGameAnswer.Choice.MATCH,
            picked="1",
            right=True,
            points=5.0,
            answered_at=timezone.now(),
        )
        beetles_map = {str(r.id): r for r in (self.roi1, roi2, roi3, roi4)}
        item = game_session_review._morph_pair_item(row, {}, beetles_map, self.user)
        self.assertEqual(item["verdict"], "right")
        self.assertTrue(item["scored"])
        tiles_by_slot = {t["slot"]: t for t in item["morph_pair"]["tiles"]}
        self.assertTrue(tiles_by_slot[0]["is_flagged"])
        self.assertFalse(tiles_by_slot[0]["is_missed"])
        self.assertFalse(tiles_by_slot[1]["is_flagged"])
        self.assertTrue(tiles_by_slot[1]["is_mine"])

    def test_round_review_inline_script_flagged_tile_fact_other_and_skipped_morph_flag_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        raw_tpl = (TEMPLATES / "game_round_review.html").read_text(encoding="utf-8")

        class _ScriptExtractor(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=False)
                self._in_script = False
                self._buf = []
                self.scripts = []

            def handle_starttag(self, tag, attrs):
                if tag.lower() == "script" and not dict(attrs).get("src"):
                    self._in_script = True
                    self._buf = []

            def handle_endtag(self, tag):
                if tag.lower() == "script" and self._in_script:
                    self._in_script = False
                    self.scripts.append("".join(self._buf))

            def handle_data(self, data):
                if self._in_script:
                    self._buf.append(data)

        extractor = _ScriptExtractor()
        extractor.feed(raw_tpl)
        inline_js = max(extractor.scripts, key=len)
        inline_js = inline_js.replace("{{ is_self|yesno:\"true,false\" }}", "true")
        inline_js = inline_js.replace("{% if areas.game_flag %}true{% else %}false{% endif %}", "true")
        inline_js = inline_js.replace("{{ show_mode_pills|yesno:\"true,false\" }}", "true")

        harness = r"""
const fs = require("fs");
const vm = require("vm");

function makeEl(tag, attrs = {}, parent = null) {
  const listeners = {};
  const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
  const el = {
    tagName: tag.toUpperCase(),
    attrs: { ...attrs },
    dataset: {},
    children: [],
    parentNode: parent,
    parentElement: parent,
    hidden: "hidden" in attrs,
    open: "open" in attrs,
    value: attrs.value || "",
    textContent: attrs.text || "",
    _innerHTML: "",
    style: { setProperty() {}, removeProperty() {} },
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
    get className() { return [...classes].join(" "); },
    set className(v) { classes.clear(); String(v || "").split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); },
    get innerHTML() { return el._innerHTML; },
    set innerHTML(v) {
      el._innerHTML = String(v);
      el.children.length = 0;
      if (el._innerHTML.includes("data-mp-grid")) {
        makeEl("div", { "data-mp-grid": "" }, el);
      }
      if (el._innerHTML.includes("data-images")) {
        makeEl("div", { "data-images": "" }, el);
      }
      const morphBtnRe = /data-report-morph="(\d+)"\s+data-slot="(\d+)"/g;
      let m;
      while ((m = morphBtnRe.exec(el._innerHTML)) !== null) {
        const b = makeEl("button", { "data-report-morph": m[1], "data-slot": m[2] }, el);
        b.dataset.reportMorph = m[1];
        b.dataset.slot = m[2];
      }
    },
    getAttribute(k) { return k in el.attrs ? String(el.attrs[k]) : null; },
    setAttribute(k, v) { el.attrs[k] = String(v); },
    removeAttribute(k) { delete el.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ target: el, preventDefault() {}, stopPropagation() {} })); },
    replaceChildren(...nodes) { el.children = []; nodes.forEach((n) => el.appendChild(n)); },
    appendChild(child) { child.parentNode = el; child.parentElement = el; el.children.push(child); return child; },
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((part) => {
        if (part.startsWith("#")) return el.getAttribute("id") === part.slice(1);
        if (part.startsWith(".")) return classes.has(part.slice(1));
        const m = part.match(/^([a-z]+)?\[([^\]=]+)(?:=['"]?([^'"\]]+)['"]?)?\]$/i);
        if (m) {
          if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
          const got = el.getAttribute(m[2]);
          return m[3] === undefined ? got !== null : got === m[3];
        }
        return false;
      });
    },
    querySelectorAll(sel) {
      const out = [];
      (function walk(node) {
        for (const ch of node.children) {
          if (ch.matches && ch.matches(sel)) out.push(ch);
          walk(ch);
        }
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 200, height: 200 }; },
  };
  if (parent) parent.appendChild(el);
  return el;
}

const docRoot = makeEl("html");
const review = makeEl("div", { id: "review" }, docRoot);
review.dataset = {
  reportUrl: "/game/report/",
  orientReportUrl: "/game/orient/report/",
  morphReportUrl: "/game/morphology/report-image/",
  factFlagUrl: "/game/source/flag/",
  round: "",
};

const sampleItems = [
  {
    id: "morph-pair-101",
    row_id: 101,
    mode: "morph_pair",
    mode_label: "Morphology Picker",
    skipped: false,
    scored: true,
    held: false,
    verdict: "right",
    verdict_color: "hsl(142, 71%, 45%)",
    status_label: "",
    points: 5,
    losses: { kind: "morph_pair", earned: 5, lost: 0 },
    sides: [],
    morph_pair: {
      row_id: 101,
      trait_title: "Pronotum: smooth",
      body_part: "Pronotum",
      picked_label: "Xyleborus affinis",
      verdict_text: "Correct",
      tiles: [
        { slot: 0, species_name: "Xyleborus affinis", state_display: "smooth", crop_small: "/c0.jpg", crop_large: "/c0l.jpg", is_target: true, is_mine: false, is_flagged: true, is_missed: false, is_not_visible: false, roi_id: "r0", report: null },
        { slot: 1, species_name: "Xyleborus affinis", state_display: "smooth", crop_small: "/c1.jpg", crop_large: "/c1l.jpg", is_target: true, is_mine: true, is_flagged: false, is_missed: false, is_not_visible: false, roi_id: "r1", report: null },
      ],
    },
  },
  {
    id: "morph-locate-102",
    row_id: 102,
    mode: "morph_locate",
    mode_label: "Morphology Map",
    skipped: true,
    scored: false,
    held: false,
    verdict: null,
    verdict_color: "",
    status_label: "",
    points: 0,
    losses: null,
    sides: [],
    morph_locate: {
      row_id: 102,
      body_part: "Pronotum",
      crop_small: "/m0.jpg",
      crop_large: "/m0l.jpg",
      roi_id: "r102",
      report: null,
    },
  },
  {
    id: "source-103",
    row_id: 103,
    mode: "source",
    mode_label: "Fact Check",
    skipped: false,
    scored: false,
    held: false,
    paid: true,
    fact_verdict: "other",
    verdict: null,
    verdict_color: "",
    status_label: "Recorded",
    points: 45,
    losses: { kind: "source", earned: 45, lost: 0 },
    sides: [],
    fact: {
      row_id: 103,
      section_label: "Host plant",
      species_name: "Xyleborus affinis",
      citation: "Schedl (1962)",
      statement_what: "Host plant",
      statement_value: "Pinus",
      your_answer: "No",
      verdict_text: "Validated differently by reviewers. Costs nothing.",
      can_flag: false,
      sent: false,
    },
  },
];

makeEl("script", { id: "feedback-data", text: JSON.stringify(sampleItems) }, docRoot);
const itemsList = makeEl("ul", { id: "items" }, docRoot);
const correctGroup = makeEl("details", { id: "correct-group" }, docRoot);
makeEl("span", { id: "correct-count" }, correctGroup);
const correctList = makeEl("ul", { id: "items-correct" }, correctGroup);
makeEl("p", { id: "review-summary" }, docRoot);
makeEl("div", { id: "review-nav" }, docRoot);
makeEl("nav", { id: "review-chips" }, docRoot);
makeEl("select", { id: "review-jump" }, docRoot);
makeEl("dialog", { id: "rv-select-taxonomy-dialog" }, docRoot);
makeEl("dl", { id: "rv-select-taxonomy-list" }, docRoot);
makeEl("button", { id: "rv-select-taxonomy-close" }, docRoot);
makeEl("button", { id: "rv-select-taxonomy-close-btn" }, docRoot);
const lb = makeEl("div", { id: "lightbox", class: "hidden" }, docRoot);
makeEl("div", { id: "lightbox-frame" }, lb);
makeEl("div", { id: "lightbox-canvas" }, lb);
makeEl("img", { id: "lightbox-img" }, lb);
makeEl("div", { id: "lightbox-box" }, lb);
makeEl("div", { id: "lightbox-pins" }, lb);
makeEl("div", { id: "lightbox-taxonomy" }, lb);
makeEl("button", { id: "lightbox-close" }, lb);
makeEl("button", { id: "lightbox-reset-zoom" }, lb);
makeEl("button", { id: "lightbox-flag" }, lb);
makeEl("button", { id: "lightbox-light-toggle" }, lb);
makeEl("div", { id: "lightbox-light-panel" }, lb);
makeEl("input", { id: "lightbox-brightness", value: "100" }, lb);
makeEl("input", { id: "lightbox-contrast", value: "100" }, lb);
makeEl("button", { id: "lightbox-light-reset" }, lb);

const flagCalls = [];
const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, JSON, URL, Map, Set, WeakMap,
  Image: function () { this.src = ""; },
  document: {
    createElement(tag) { return makeEl(tag); },
    getElementById(id) { return docRoot.querySelector("#" + id); },
    querySelector(sel) { return docRoot.querySelector(sel); },
    querySelectorAll(sel) { return docRoot.querySelectorAll(sel); },
    addEventListener() {},
  },
  window: null,
  location: { origin: "https://example.test", href: "https://example.test/game/history/" },
  addEventListener() {},
  onLongPress() {},
  FlagRoiModal: {
    open(cfg) { flagCalls.push({ payload: cfg.payload, includeWrongName: cfg.includeWrongName }); },
  },
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(0, "utf8"), sandbox);

// Bug 2: Flagged Picker tile in Fully correct section has .is-flagged and "Flagged" badge, no "Missed"
const pickerCorrectCard = correctList.children.find((li) => li.dataset.mode === "morph_pair");
const slot0Tile = pickerCorrectCard && pickerCorrectCard.querySelectorAll(".rv-mp-tile")[0];
const slot0IsFlagged = Boolean(slot0Tile && slot0Tile.classList.contains("is-flagged"));
const slot0MetaHtml = slot0Tile && slot0Tile.children[slot0Tile.children.length - 1].innerHTML || "";
const slot0HasFlaggedBadge = slot0MetaHtml.includes("rv-mp-badge--flagged") && slot0MetaHtml.includes("Flagged");
const slot0HasMissedBadge = slot0MetaHtml.includes("Missed");

// Bug 3: Fact Check verdict == "other" renders neutral grey dot + "Recorded", NOT "Not quite"
const factCard = itemsList.children.find((li) => li.dataset.mode === "source");
const factHtml = factCard ? factCard.innerHTML : "";
const factHasRecorded = factHtml.includes("rv-verdict none") && factHtml.includes("Recorded");
const factHasNotQuite = factHtml.includes("Not quite");

// Bug 4: Clicking flag on skipped Morphology Map item passes includeWrongName=false;
// clicking flag on answered Morphology Picker tile passes includeWrongName=true
const skippedFlagBtn = itemsList.querySelector("[data-report-morph='102']");
const answeredFlagBtn = correctList.querySelector("[data-report-morph='101']");
if (skippedFlagBtn) skippedFlagBtn.click();
if (answeredFlagBtn) answeredFlagBtn.click();

console.log(JSON.stringify({
  inCorrectGroup: Boolean(pickerCorrectCard),
  slot0IsFlagged,
  slot0HasFlaggedBadge,
  slot0HasMissedBadge,
  factHasRecorded,
  factHasNotQuite,
  flagCalls,
}));
"""
        proc = subprocess.run([node, "-e", harness], input=inline_js, capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)
        self.assertTrue(res["inCorrectGroup"])
        self.assertTrue(res["slot0IsFlagged"])
        self.assertTrue(res["slot0HasFlaggedBadge"])
        self.assertFalse(res["slot0HasMissedBadge"])
        self.assertTrue(res["factHasRecorded"])
        self.assertFalse(res["factHasNotQuite"])
        self.assertEqual(
            res["flagCalls"],
            [
                {"payload": {"id": 102, "slot": 0}, "includeWrongName": False},
                {"payload": {"id": 101, "slot": 0}, "includeWrongName": True},
            ],
        )

    def test_round_review_history_checked_and_losses_templates_standardization(self):
        rr = (TEMPLATES / "game_round_review.html").read_text(encoding="utf-8")
        his = (TEMPLATES / "game_history.html").read_text(encoding="utf-8")
        chk = (TEMPLATES / "includes" / "game_checked_list.html").read_text(encoding="utf-8")
        los = (TEMPLATES / "includes" / "game_losses.html").read_text(encoding="utf-8")

        # #25: Legend, copy, rings, and Naming inline comparison table preserved & enhanced
        self.assertNotIn("Your choice", rr)
        self.assertNotIn("Your pin", rr)
        self.assertIn("Curator gold target", rr)
        self.assertIn('data-testid="rv-legend-community"', rr)
        self.assertNotIn("Green: tapped and in it.", rr)
        self.assertNotIn("(dark ring)", rr)
        self.assertIn("rv-tile--right", rr)
        self.assertIn("rv-tile--wrong", rr)
        self.assertIn("rv-tile--missed", rr)
        self.assertIn("rv-tile--avoided", rr)
        self.assertIn("rv-tile--open-ai", rr)
        self.assertIn("rv-tile--open-players", rr)
        self.assertIn("classifyDbCellHtml", rr)
        self.assertIn("function classifyBody(", rr)
        self.assertIn("function pairBody(", rr)
        self.assertIn("function factBody(", rr)
        self.assertNotIn('"In review"', rr)

        # #26: Upgraded dark lightbox + removed redundant inline taxonomy dumps + drawCrop pad=0.25
        for token in (
            'id="lightbox-close"',
            'id="lightbox-frame"',
            'id="lightbox-reset-zoom"',
            'id="lightbox-flag"',
            'id="lightbox-taxonomy"',
            'class="grv-lb-taxonomy"',
            'id="lightbox-light-toggle"',
            'id="lightbox-light-panel"',
            'id="lightbox-contrast" min="50" max="250"',
            "zoomAt(2.5,",
            "const pad = MORPH_CROP_PAD;",
        ):
            self.assertIn(token, rr)
        self.assertNotIn("rv-orient-taxonomy", rr)
        self.assertNotIn("rv-morph-taxonomy", rr)
        self.assertNotIn("rv-mp-taxonomy", rr)
        self.assertNotIn("const pad = 0.08;", rr)

        # #27: Borderless verdict dot + rounded tinted points pill + flag_fact_modal wired
        self.assertIn("rv-verdict-head", rr)
        self.assertIn("rv-points", rr)
        self.assertIn('include "beetles/includes/flag_fact_modal.html"', rr)
        self.assertIn("flag_fact_modal.js", rr)
        self.assertIn("flag_fact_modal.css", rr)
        self.assertIn("data-fact-flag-url", rr)
        self.assertIn('data-testid="rv-fact-flag"', rr)
        self.assertIn("flagfact:submitted", rr)

        # #28: Unified rounded-xl corners & flattened nested filter/card borders + target="_blank" kept
        self.assertIn("rounded-xl bg-white", rr)
        self.assertNotIn("p-3 rounded-lg bg-gray-50 border border-gray-200", rr)
        self.assertIn("rounded-xl", chk)
        self.assertNotIn("rounded-2xl", chk)
        self.assertIn("rounded-xl", los)
        self.assertNotIn("rounded-2xl", los)
        self.assertNotIn("bg-gray-100 rounded-lg", his)
        self.assertIn('target="_blank" rel="noopener"', his)

    def test_zero_prose_dashes_or_forbidden_patterns_in_all_stream_d_owned_files(self):
        html_files = (
            TEMPLATES / "fact_game.html",
            TEMPLATES / "includes" / "fact_game_question.html",
            TEMPLATES / "includes" / "fact_game_result.html",
            TEMPLATES / "includes" / "fact_game_previous.html",
            TEMPLATES / "game_round_review.html",
            TEMPLATES / "game_history.html",
            TEMPLATES / "includes" / "game_checked_list.html",
            TEMPLATES / "includes" / "game_losses.html",
        )
        from beetlesgallery.beetles_app.test_auth_and_theme_rules import _find_prose_dash_lines

        class _HtmlSectionSplitter(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=False)
                self._in_style = 0
                self._in_script = 0
                self.visible_parts = []
                self.script_parts = []
                self._cur_script = []

            def handle_starttag(self, tag, attrs):
                low = tag.lower()
                if low == "style":
                    self._in_style += 1
                elif low == "script":
                    self._in_script += 1
                    self._cur_script = []

            def handle_endtag(self, tag):
                low = tag.lower()
                if low == "style" and self._in_style > 0:
                    self._in_style -= 1
                elif low == "script" and self._in_script > 0:
                    self._in_script -= 1
                    if self._in_script == 0:
                        self.script_parts.append("".join(self._cur_script))
                        self._cur_script = []

            def handle_data(self, data):
                if self._in_script > 0:
                    self._cur_script.append(data)
                elif self._in_style == 0:
                    self.visible_parts.append(data)

        js_line_comment_re = re.compile(r"(^|[ \t])//[^\n]*", re.MULTILINE)
        js_string_re = re.compile(r'"(?:\\.|[^"\\\r\n])*"|\'(?:\\.|[^\'\\\r\n])*\'')
        for path in html_files:
            raw = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertIsNone(re.search(r"<button[^>]*text-gray-400", raw))
                self.assertIsNone(re.search(r'<i\s+class="[^"]*\bm[trblxy]?-\d', raw))
                self.assertEqual(_find_prose_dash_lines(raw), [], f"Prose em/en-dash in {path.name}")
                splitter = _HtmlSectionSplitter()
                splitter.feed(COMMENT_RE.sub("", raw))
                visible_text = "".join(
                    "" if chunk.strip() == "\u2014" else chunk
                    for chunk in splitter.visible_parts
                )
                self.assertIsNone(PROSE_DASH_RE.search(visible_text), f"Prose dash found in {path.name}")
                for script_body in splitter.script_parts:
                    cleaned_sc = js_line_comment_re.sub(r"\1", COMMENT_RE.sub("", script_body))
                    for literal in js_string_re.findall(cleaned_sc):
                        if literal in ('"\u2014"', "'\u2014'"):
                            continue
                        self.assertIsNone(
                            PROSE_DASH_RE.search(re.sub(r">\s*\u2014\s*<", "><", literal)),
                            f"Prose dash in inline script of {path.name}: {literal}",
                        )

        fg_js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")
        cleaned_js = js_line_comment_re.sub(r"\1", COMMENT_RE.sub("", fg_js))
        self.assertNotIn("\u2014", cleaned_js)
        self.assertNotIn("\u2013", cleaned_js)
        for literal in js_string_re.findall(cleaned_js):
            self.assertIsNone(PROSE_DASH_RE.search(literal), f"Prose dash in fact_game.js: {literal}")
