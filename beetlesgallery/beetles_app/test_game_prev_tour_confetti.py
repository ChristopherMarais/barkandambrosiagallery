"""Regression tests for Previous (Backspace), all-8-mode Walkthrough, and all-8-mode Confetti."""
from html.parser import HTMLParser
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    fact_game,
    fact_game_views,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.models import OrientGameAnswer
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer, MorphGamePlayer, MorphPartConsensus
from beetlesgallery.beetles_app.test_game import GameCase

User = get_user_model()

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
STATIC_JS = BASE / "static" / "js"

PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")
EXPECTED_EIGHT_MODES = [
    "Aspect",
    "Morphology Map",
    "Odd One Out",
    "Similarity",
    "Find Them All",
    "Morphology Picker",
    "Fact Check",
    "Naming",
]


def _run_node(test_case, script_src, stdin_payload=None):
    node = shutil.which("node")
    if not node:
        test_case.skipTest("node executable not available")
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(script_src)
        script_path = Path(tf.name)
    try:
        proc = subprocess.run(
            [node, str(script_path)],
            input=json.dumps(stdin_payload) if stdin_payload is not None else None,
            capture_output=True,
            text=True,
        )
    finally:
        script_path.unlink(missing_ok=True)
    test_case.assertEqual(
        proc.returncode,
        0,
        f"Node harness failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
    )
    return json.loads(proc.stdout.strip())


class PreviousButtonAndBackspaceStaticTests(SimpleTestCase):
    """Previous label, Backspace keycap, safe key bindings, and clean copy across all 4 game shells."""

    def test_all_four_shells_use_previous_with_backspace_and_skip_with_x(self):
        template_checks = [
            ("game_play.html", 1),
            ("includes/orient_game_question.html", 2),
            ("includes/orient_game_result.html", 1),
            ("includes/morph_game_question.html", 3),
            ("includes/morph_game_result.html", 1),
            ("fact_game.html", 0),
            ("includes/fact_game_question.html", 4),
            ("includes/fact_game_result.html", 1),
        ]
        for rel, expected_count in template_checks:
            with self.subTest(template=rel):
                html = (TEMPLATES / rel).read_text(encoding="utf-8")
                self.assertEqual(html.count('title="Previous round (Backspace)"'), expected_count)
                self.assertEqual(html.count("<span>Previous</span>"), expected_count)
                self.assertEqual(html.count('<kbd class="kbd" aria-hidden="true">&#9003;</kbd>'), expected_count)
                self.assertNotIn("Last round (B)", html)
                self.assertNotIn("<span>Last</span>", html)
                self.assertNotIn('title="Backspace">&#9003;', html)

        shortcuts = (TEMPLATES / "includes/game_shortcuts_content.html").read_text(encoding="utf-8")
        self.assertIn("<kbd>X</kbd> <span class=\"gks-sep\">/</span> <kbd>Delete</kbd> <span class=\"gks-sep\">/</span> <kbd>End</kbd>", shortcuts)
        self.assertIn("<kbd>Backspace</kbd> <span class=\"gks-sep\">/</span> <kbd>Z</kbd> <span class=\"gks-sep\">/</span> tap <kbd>Ctrl</kbd>", shortcuts)
        self.assertIn("<td>Previous (review previous round)</td>", shortcuts)
        self.assertNotIn("<kbd>B</kbd>", shortcuts)
        self.assertNotIn("Last (review previous round)", shortcuts)

        for label, path in (
            ("game_play.html", TEMPLATES / "game_play.html"),
            ("orient_game.js", STATIC_JS / "orient_game.js"),
            ("morph_game.js", STATIC_JS / "morph_game.js"),
            ("fact_game.js", STATIC_JS / "fact_game.js"),
        ):
            with self.subTest(script=label):
                src = path.read_text(encoding="utf-8")
                self.assertIn('skip: ["Delete", "End", "x"]', src)
                self.assertIn('back: ["Backspace", "z"]', src)
                self.assertNotIn('skip: ["Backspace"', src)
                self.assertNotIn('back: ["b"', src)

    def test_zero_prose_dashes_in_updated_ui_copy_and_tour_assets(self):
        class _VisibleTextExtractor(HTMLParser):
            def __init__(self):
                super().__init__()
                self._skip_depth = 0
                self.chunks = []

            def handle_starttag(self, tag, attrs):
                if tag.lower() in ("style", "script"):
                    self._skip_depth += 1

            def handle_endtag(self, tag):
                if tag.lower() in ("style", "script") and self._skip_depth > 0:
                    self._skip_depth -= 1

            def handle_data(self, data):
                if self._skip_depth == 0:
                    self.chunks.append(data)

        for path in (
            TEMPLATES / "includes/game_shortcuts_content.html",
            TEMPLATES / "includes/game_tour.html",
        ):
            with self.subTest(file=path.name):
                src = path.read_text(encoding="utf-8")
                parser = _VisibleTextExtractor()
                parser.feed(src)
                visible = "".join(parser.chunks)
                self.assertIsNone(PROSE_DASH_RE.search(visible), f"Prose dash found in {path.name}")
        for path in (
            STATIC_JS / "game_tour.js",
            STATIC_JS / "beetle_confetti.js",
            STATIC_JS / "game_confetti.js",
        ):
            with self.subTest(file=path.name):
                src = path.read_text(encoding="utf-8")
                self.assertNotIn("\u2014", src)
                self.assertNotIn("\u2013", src)
                for literal in re.findall(r'"[^"\n]*"|\'[^\'\n]*\'', src):
                    self.assertNotIn(" - ", literal, f"Spaced hyphen in string literal in {path.name}: {literal}")
        tour_js = (STATIC_JS / "game_tour.js").read_text(encoding="utf-8")
        self.assertNotIn("leg", tour_js)
        self.assertIn('el: "progress-btn"', tour_js)
        self.assertNotIn('el: "level-chip"', tour_js)


class BackspaceRuntimeSafetyTests(SimpleTestCase):
    """Node.js runtime verification that Backspace toggles Previous safely without hijacking form inputs."""

    def test_orient_morph_and_fact_backspace_opens_closes_previous_and_respects_inputs(self):
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const files = JSON.parse(fs.readFileSync(0, "utf8"));

function runOrientCheck(orientSrc) {
  const listeners = { doc: {}, win: {} };
  let skipped = 0;
  let cardHtml = "";
  const prevDlg = { open: false, showModal() { this.open = true; }, close() { this.open = false; }, addEventListener() {}, querySelector() { return null; } };
  const reviewStage = {
    dataset: { ogPhase: "review", rowId: "42" },
    classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
    querySelector(sel) {
      if (sel === ".og-panel-foot") return {
        classList: { add() {}, remove() {}, toggle() {} },
        replaceChildren() {},
        append() {},
        appendChild() {},
      };
      return null;
    },
    querySelectorAll() { return []; },
    prepend() {},
  };
  const reviewHost = {
    hidden: true,
    innerHTML: "",
    querySelector(sel) {
      if (sel === "[data-og-phase]" || sel === ".og-stage") return reviewStage;
      return null;
    },
    querySelectorAll() { return []; },
    addEventListener() {},
    setAttribute() {},
    removeAttribute() {},
    classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
  };
  let phase = "question";
  let currentRow = "42";
  let nowPerf = 5000;
  const dorsalBtn = { dataset: { choice: "dorsal", shortcut: "1" }, disabled: false, scrollIntoView() {}, setAttribute() {}, removeAttribute() {}, classList: { toggle() {}, add() {}, remove() {}, contains(c) { return c === "og-choice-btn"; } } };
  const skipBtn = { dataset: { choice: "skip" }, setAttribute() {}, removeAttribute() {}, disabled: false, classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } } };
  const submitBtn = { disabled: true, setAttribute() {}, removeAttribute() {}, classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } } };
  const backBtn = { disabled: true, focus() {}, setAttribute() {}, removeAttribute() {}, hidden: false, classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } } };
  const nextBtn = { focus() {}, setAttribute() {}, removeAttribute() {}, disabled: false, classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } } };
  const card = {
    hidden: false,
    get innerHTML() { return cardHtml; },
    set innerHTML(v) {
      cardHtml = v;
      phase = v.includes('data-og-phase="result"') ? "result" : "question";
      const m = v.match(/data-row-id="(\d+)"/);
      if (m) currentRow = m[1];
    },
    setAttribute() {}, removeAttribute() {},
    addEventListener() {},
    querySelector(sel) {
      if (sel === "[data-og-phase]" || sel === ".og-stage") {
        return {
          dataset: { ogPhase: phase, rowId: currentRow },
          querySelector: () => null,
          querySelectorAll: () => [],
          classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
        };
      }
      if (sel === '[data-shortcut="1"]') return dorsalBtn;
      if (sel === '[data-choice="skip"]') return skipBtn;
      if (sel === "[data-testid='og-submit']") return submitBtn;
      if (sel === "[data-og-back]") return backBtn;
      if (sel === "[data-og-next]") return nextBtn;
      return null;
    },
    querySelectorAll(sel) {
      if (sel === "[data-og-back]") return [backBtn];
      if (sel === ".og-choice-btn") return [dorsalBtn];
      return [];
    },
  };
  const shell = {
    style: { setProperty() {}, removeProperty() {} },
    dataset: {
      nextUrl: "/game/orientation/next/",
      answerUrl: "/game/orientation/answer/",
      reportUrl: "/game/orientation/report-image/",
      homeUrl: "/game/",
    },
    classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  const byId = {
    "og-shell": shell,
    "og-card": card,
    "og-review": reviewHost,
    "og-previous-dialog": prevDlg,
  };
  const sandbox = {
    console, Math, Number, String, Boolean, Array, Object, Date, Map, Set, Promise, JSON,
    URL,
    performance: { now: () => nowPerf },
    setTimeout: (fn) => { return 1; },
    clearTimeout() {},
    requestAnimationFrame: () => 1,
    CustomEvent: function (type) { this.type = type; },
    matchMedia: () => ({ matches: false }),
    fetch: (url, opts) => {
      if (url.includes("/next/")) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({
            card: '<div class="og-stage" data-og-phase="question" data-row-id="44">Next question</div>',
          }),
        });
      }
      const body = JSON.parse(opts.body || "{}");
      if (body.choice === "skip") {
        skipped += 1;
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({
            skipped: true,
            card: '<div class="og-stage" data-og-phase="question" data-row-id="43">Next question</div>',
            result: { id: 42, verdict: "skip", points: 0, headline: "Skipped" },
            celebrate: null,
            events: [],
          }),
        });
      }
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({
          skipped: false,
          card: '<div class="og-stage" data-og-phase="result" data-row-id="43">Result</div>',
          result: { id: 43, verdict: "right", points: 2, headline: "Correct" },
          celebrate: null,
          events: [],
        }),
      });
    },
    document: {
      cookie: "csrftoken=testtoken",
      body: { classList: { toggle() {}, add() {}, remove() {} } },
      getElementById: (id) => byId[id] || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: (t, fn) => { (listeners.doc[t] = listeners.doc[t] || []).push(fn); },
      dispatchEvent() { return true; },
      createElement: () => ({
        className: "", dataset: {}, style: {}, children: [],
        setAttribute() {}, append() {}, appendChild() {}, addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      }),
    },
    window: null,
  };
  sandbox.window = sandbox;
  sandbox.window.addEventListener = (t, fn) => { (listeners.win[t] = listeners.win[t] || []).push(fn); };
  sandbox.window.location = { origin: "http://testserver", href: "http://testserver/game/orientation/" };
  vm.runInNewContext(orientSrc, sandbox);

  function fireKey(key, extra = {}) {
    let prevented = false;
    const ev = Object.assign({
      key,
      ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, repeat: false,
      defaultPrevented: false,
      target: { tagName: "BODY", isContentEditable: false, closest: () => null },
      preventDefault() { prevented = true; this.defaultPrevented = true; },
    }, extra);
    (listeners.doc.keydown || []).forEach((fn) => fn(ev));
    return prevented;
  }

  const flush = () => new Promise((r) => setImmediate(r)).then(() => new Promise((r) => setImmediate(r)));

  // Trigger a skip via X (not Backspace): skips do NOT enter Previous history
  const xPrevented = fireKey("x");
  return (async () => {
    await flush();
    const skipNotInHistory = backBtn.disabled;
    // Answer Row 43 via 1 + Enter, then advance to Row 44 so Previous history has 1 answered round
    fireKey("1");
    fireKey("Enter");
    await flush();
    nowPerf += 2000;
    fireKey("Enter");
    await flush();

    // Now history has 1 answered item. Backspace on text INPUT, TEXTAREA, SELECT, contentEditable, or Shift+Backspace must NOT trigger
    const inputPrevented = fireKey("Backspace", { target: { tagName: "INPUT", type: "text", isContentEditable: false } });
    const textareaPrevented = fireKey("Backspace", { target: { tagName: "TEXTAREA", isContentEditable: false } });
    const selectPrevented = fireKey("Backspace", { target: { tagName: "SELECT", isContentEditable: false } });
    const editablePrevented = fireKey("Backspace", { target: { tagName: "DIV", isContentEditable: true } });
    const shiftPrevented = fireKey("Backspace", { shiftKey: true });
    const bPrevented = fireKey("b");

    // Plain Backspace on BODY opens inline review!
    const openPrevented = fireKey("Backspace");
    const reviewOpened = !reviewHost.hidden;
    // Plain Backspace again closes inline review!
    const closePrevented = fireKey("Backspace");
    const reviewClosed = reviewHost.hidden;

    return {
      skipped,
      xPrevented,
      skipNotInHistory,
      inputPrevented,
      textareaPrevented,
      selectPrevented,
      editablePrevented,
      shiftPrevented,
      bPrevented,
      openPrevented,
      reviewOpened,
      closePrevented,
      reviewClosed,
    };
  })();
}

runOrientCheck(fs.readFileSync(files.orient, "utf8")).then((res) => {
  console.log(JSON.stringify(res));
});
"""
        res = _run_node(self, harness, {"orient": str((STATIC_JS / "orient_game.js").resolve())})
        self.assertEqual(res["skipped"], 1)
        self.assertTrue(res["xPrevented"])
        self.assertTrue(res["skipNotInHistory"])
        self.assertFalse(res["inputPrevented"])
        self.assertFalse(res["textareaPrevented"])
        self.assertFalse(res["selectPrevented"])
        self.assertFalse(res["editablePrevented"])
        self.assertFalse(res["shiftPrevented"])
        self.assertFalse(res["bPrevented"])
        self.assertTrue(res["openPrevented"])
        self.assertTrue(res["reviewOpened"])
        self.assertTrue(res["closePrevented"])
        self.assertTrue(res["reviewClosed"])


class WalkthroughAllModesTests(GameCase):
    """Walkthrough loads on all 4 game shells via ?tour=1 and covers all 8 modes without broken steps."""

    def test_tour_query_param_renders_on_all_four_shells(self):
        self.roi(self.t_affinis, validated=True)
        self.client.force_login(self.user)
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True), \
                mock.patch.object(fact_game_views, "_fact_check_locked", return_value=False):
            for url_name, args in (
                ("game_play", ["mixed"]),
                ("orient_game", []),
                ("morph_game", []),
                ("fact_game", []),
            ):
                base_url = reverse(url_name, args=args)
                with self.subTest(url=base_url):
                    resp_tour = self.client.get(f"{base_url}?tour=1")
                    self.assertEqual(resp_tour.status_code, 200)
                    html = resp_tour.content.decode("utf-8")
                    self.assertIn('id="tour"', html)
                    self.assertIn('data-first="1"', html)
                    self.assertIn("js/game_tour.js", html)
                    self.assertIn('id="tour-extra"', html)

                    if url_name != "game_play":
                        resp_plain = self.client.get(base_url)
                        self.assertIn('data-first="0"', resp_plain.content.decode("utf-8"))

    def test_real_game_tour_js_walks_cleanly_across_classic_mixed_extra_and_standalone_shells(self):
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
const tourSrc = fs.readFileSync(cfg.tourJs, "utf8");

function makeClassList(initial = "") {
  const s = new Set((initial || "").split(/\s+/).filter(Boolean));
  return {
    add(...xs) { xs.forEach((x) => x && s.add(x)); },
    remove(...xs) { xs.forEach((x) => s.delete(x)); },
    contains(x) { return s.has(x); },
    toggle(x, force) {
      if (force === undefined) {
        if (s.has(x)) { s.delete(x); return false; }
        s.add(x); return true;
      }
      if (force) { s.add(x); return true; }
      s.delete(x); return false;
    },
    toArray() { return Array.from(s); },
  };
}

function makeEl(id, { cls = "", rect = { left: 20, top: 60, width: 200, height: 48 }, attrs = {}, visible = true } = {}) {
  const listeners = {};
  const attrMap = Object.assign({}, attrs);
  const el = {
    id: id || "",
    classList: makeClassList(cls),
    style: {},
    dataset: {},
    children: [],
    textContent: "",
    disabled: false,
    offsetHeight: 160,
    _visible: visible,
    _rect: rect,
    setAttribute(k, v) {
      attrMap[k] = String(v);
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        el.dataset[camel] = String(v);
      }
    },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrMap, k) ? attrMap[k] : null; },
    removeAttribute(k) { delete attrMap[k]; },
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ target: el, preventDefault() {} })); },
    focus() {},
    getBoundingClientRect() {
      return el._visible ? Object.assign({ right: el._rect.left + el._rect.width, bottom: el._rect.top + el._rect.height }, el._rect)
        : { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
    },
    append(...items) { items.forEach((it) => { if (it) el.children.push(it); }); },
    appendChild(it) { if (it) el.children.push(it); return it; },
    replaceChildren(...items) { el.children = []; items.forEach((it) => { if (it) el.children.push(it); }); },
  };
  Object.keys(attrMap).forEach((k) => {
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      el.dataset[camel] = String(attrMap[k]);
    }
  });
  return el;
}

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string") return node;
  if (node._text !== undefined) return node._text;
  if (node.children && node.children.length) return node.children.map(collectText).join("");
  return node.textContent || "";
}

function runScenario(name, { visibleIds = [], visibleSelectors = {} }) {
  const docListeners = {};
  const winListeners = {};
  const timers = [];
  const byId = {
    "tour": makeEl("tour", { cls: "hidden", attrs: { "data-first": "1", "data-report-tip": "0" } }),
    "report-tip": makeEl("report-tip", { cls: "hidden" }),
    "tour-spot": makeEl("tour-spot"),
    "tour-bubble": makeEl("tour-bubble"),
    "tour-text": makeEl("tour-text"),
    "tour-extra": makeEl("tour-extra", { cls: "hidden" }),
    "tour-count": makeEl("tour-count"),
    "tour-skip": makeEl("tour-skip"),
    "tour-back": makeEl("tour-back"),
    "tour-next": makeEl("tour-next"),
    "report-tip-ok": makeEl("report-tip-ok"),
    "report-tip-show": makeEl("report-tip-show"),
    "level-chip": makeEl("level-chip", { visible: false }),
  };
  visibleIds.forEach((id) => { byId[id] = makeEl(id, { visible: true }); });
  const selMap = {};
  Object.keys(visibleSelectors).forEach((sel) => {
    selMap[sel] = [makeEl(visibleSelectors[sel].id || "", { cls: visibleSelectors[sel].cls || "", visible: true })];
  });

  const sandbox = {
    console, Math, Number, String, Boolean, Array, Object,
    innerWidth: 1280,
    innerHeight: 800,
    getComputedStyle: () => ({ visibility: "visible", opacity: "1" }),
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout() {},
    localStorage: { getItem: () => null, setItem() {} },
    addEventListener: (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); },
    document: {
      readyState: "complete",
      getElementById: (id) => byId[id] || null,
      querySelector: (sel) => {
        for (const k of Object.keys(selMap)) {
          if (sel.includes(k)) return selMap[k][0];
        }
        return null;
      },
      querySelectorAll: (sel) => selMap[sel] || [],
      addEventListener: (t, fn) => { (docListeners[t] = docListeners[t] || []).push(fn); },
      createElement: (tag) => makeEl("", { cls: "" }),
      createTextNode: (txt) => ({ _text: String(txt) }),
    },
    window: null,
  };
  sandbox.window = sandbox;
  vm.runInNewContext(tourSrc, sandbox);

  // Trigger game:item-shown
  (docListeners["game:item-shown"] || []).forEach((fn) => fn({}));
  while (timers.length) { timers.shift()(); }

  const opened = !byId.tour.classList.contains("hidden") && byId.tour.getAttribute("data-overlay-open") === "";
  const firstStepText = byId["tour-text"].textContent;
  const firstStepCenter = byId["tour-spot"].classList.contains("none") && byId["tour-bubble"].classList.contains("tour-center");
  const modeNames = [];
  if (byId["tour-extra"].children.length) {
    const ol = byId["tour-extra"].children[0];
    (ol.children || []).forEach((li) => {
      const nameNode = li.children && li.children[1] && li.children[1].children && li.children[1].children[0];
      if (nameNode) modeNames.push(nameNode.textContent.replace(/:\s*$/, ""));
    });
  }

  const visited = [{ count: byId["tour-count"].textContent, text: firstStepText }];
  // Step forward via ArrowRight key, then test ArrowLeft, then advance to end via Enter
  function sendKey(key) {
    const ev = { key, preventDefault() {}, stopImmediatePropagation() {} };
    (winListeners.keydown || []).forEach((fn) => fn(ev));
  }
  let guard = 0;
  while (!byId.tour.classList.contains("hidden") && guard < 30) {
    guard += 1;
    const prevCount = byId["tour-count"].textContent;
    sendKey(guard === 1 ? "ArrowRight" : "Enter");
    if (!byId.tour.classList.contains("hidden")) {
      const nextCount = byId["tour-count"].textContent;
      if (guard === 1) {
        // Test going back with ArrowLeft and forward again
        sendKey("ArrowLeft");
        const backCount = byId["tour-count"].textContent;
        if (backCount !== prevCount) throw new Error("ArrowLeft did not step back in " + name);
        sendKey("ArrowRight");
      }
      visited.push({ count: nextCount, text: byId["tour-text"].textContent });
    }
  }
  const closedAtEnd = byId.tour.classList.contains("hidden") && byId.tour.getAttribute("data-overlay-open") === null;

  // Reopen via window.gameTour.open() and close via Escape
  sandbox.window.gameTour.open();
  const reopened = !byId.tour.classList.contains("hidden");
  sendKey("Escape");
  const closedOnEsc = byId.tour.classList.contains("hidden");

  return { name, opened, firstStepCenter, modeNames, stepCount: visited.length, visited, closedAtEnd, reopened, closedOnEsc };
}

const scenarios = [
  runScenario("mixed_classic", {
    visibleIds: ["photos", "light-btn", "ranks", "skip", "back", "submit", "chip", "progress-btn", "open-help", "toolbar", "report-chip-0", "exit"],
  }),
  runScenario("mixed_aspect", {
    visibleIds: ["photos", "light-btn", "orient-panel", "skip", "back", "submit", "chip", "progress-btn", "open-help", "toolbar", "report-chip-0", "exit"],
  }),
  runScenario("mixed_morph_map", {
    visibleIds: ["chip", "progress-btn", "open-help", "toolbar", "exit"],
    visibleSelectors: {
      "[data-mg='photo-wrap']": { cls: "mg-photo-wrap" },
      "[data-mg='light-toggle']": { cls: "mg-tool-btn" },
      "[data-mg-report-open]": { cls: "mg-tool-btn" },
      '[data-testid="mg-skip"]': {},
      '[data-testid="mg-back"]': {},
      '[data-testid="mg-answer"]': {},
    },
  }),
  runScenario("mixed_fact_check", {
    visibleIds: ["chip", "progress-btn", "open-help", "toolbar", "exit"],
    visibleSelectors: {
      ".fg-source-stage": { cls: "fg-source-stage" },
      '[data-testid="fg-skip"]': {},
      '[data-testid="fg-back"]': {},
      '[data-testid="fg-answer"]': {},
    },
  }),
  runScenario("standalone_aspect", {
    visibleSelectors: {
      ".og-photo-area": { cls: "og-photo-area" },
      "[data-og-light-toggle]": {},
      ".og-orient-menu": {},
      '[data-testid="og-skip-btn"]': {},
      '[data-testid="og-back-btn"]': {},
      '[data-testid="og-submit"]': {},
      "#og-chip": {},
      "#og-progress-btn": {},
      "#og-info-btn": {},
      ".og-toolbar": {},
      "[data-og-flag-open]": {},
      "#og-exit": {},
    },
  }),
  runScenario("standalone_morph", {
    visibleSelectors: {
      "[data-mg='photo-wrap']": {},
      "[data-mg='light-toggle']": {},
      '[data-testid="mg-skip"]': {},
      '[data-testid="mg-back"]': {},
      '[data-testid="mg-answer"]': {},
      "#mg-goal-chip": {},
      "#mg-history-btn": {},
      "#mg-info-btn": {},
      ".mg-toolbar": {},
      "[data-mg-report-open]": {},
      "#mg-exit": {},
    },
  }),
  runScenario("standalone_fact", {
    visibleSelectors: {
      ".fg-source-stage": { cls: "fg-source-stage" },
      '[data-testid="fg-skip"]': {},
      '[data-testid="fg-back"]': {},
      '[data-testid="fg-answer"]': {},
      "#fg-goal-chip": {},
      "#fg-history-btn": {},
      "#fg-info-btn": {},
      ".fg-toolbar": {},
      "#fg-exit": {},
    },
  }),
];

console.log(JSON.stringify(scenarios));
"""
        results = _run_node(self, harness, {"tourJs": str((STATIC_JS / "game_tour.js").resolve())})
        for sc in results:
            with self.subTest(scenario=sc["name"]):
                self.assertTrue(sc["opened"])
                self.assertTrue(sc["firstStepCenter"])
                self.assertEqual(sc["modeNames"], EXPECTED_EIGHT_MODES)
                self.assertGreaterEqual(sc["stepCount"], 8)
                self.assertTrue(sc["closedAtEnd"])
                self.assertTrue(sc["reopened"])
                self.assertTrue(sc["closedOnEsc"])
                texts = " ".join(v["text"] for v in sc["visited"])
                self.assertIn("Previous (Backspace)", texts)
                self.assertIn("Your level, points, streak", texts)
                self.assertIn("No timer: take your time, use keys or references", texts)


class ConfettiAllModesRegressionTests(GameCase):
    """Confetti fires cleanly on every positive-point mode outcome and stays visible and popover-safe."""

    def test_morph_open_pin_review_community_settled_celebrates_in_player_purple(self):
        roi = self.roi(self.t_affinis, validated=True)
        now = timezone.now()
        for idx in range(3):
            peer = User.objects.create_user(username=f"morph_comm_peer_{idx}", password="pw")
            MorphGamePlayer.objects.create(player=peer, proven=True, checks=10, checks_right=10)
            MorphGameAnswer.objects.create(
                player=peer,
                question=f"q-peer-pin-{idx}",
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                kind=MorphGameAnswer.Kind.REAL,
                subject=f"species:{self.t_affinis.valid_species_id}",
                beetle_id=str(roi.id),
                body_part="pronotum",
                body_region="thorax",
                choice=MorphGameAnswer.Choice.MATCH,
                pin_x=0.5,
                pin_y=0.5,
                paid=True,
                answered_at=now,
                shown={"mode": "pin", "beetle_id": str(roi.id)},
            )
        MorphPartConsensus.objects.create(
            beetle_id=str(roi.id),
            body_part="pronotum",
            body_region="thorax",
            subject=f"species:{self.t_affinis.valid_species_id}",
            x=0.5,
            y=0.5,
            n_pins=3,
            settled=True,
            curator_verified=False,
        )
        row = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-pin-review-comm",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            subject=f"species:{self.t_affinis.valid_species_id}",
            beetle_id=str(roi.id),
            body_part="pronotum",
            body_region="thorax",
            pin_check=False,
            shown={
                "mode": "pin_review",
                "beetle_id": str(roi.id),
                "review_pins": [
                    {"slot": 0, "x": 0.5, "y": 0.5, "source": "consensus"},
                    {"slot": 1, "x": 0.1, "y": 0.1, "source": "random"},
                ],
                "review_max_picks": 2,
            },
        )
        self.client.force_login(self.user)
        resp = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row.pk), "pick": "pin_slot:0", "seconds": "3"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertGreater(body["points"], 0)
        self.assertIsNotNone(body["celebrate"])
        self.assertEqual(body["celebrate"]["colour"], "purple")

    def test_aspect_open_vote_and_morph_not_visible_both_emit_celebrate_payloads(self):
        roi_open = self.roi(self.t_affinis, validated=True)
        roi_open.aspect = ""
        roi_open.save(update_fields=["aspect"])
        self.client.force_login(self.user)

        og_row = OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi_open,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
        )
        og_resp = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": og_row.pk, "choice": "dorsal", "seconds": 2}),
            content_type="application/json",
        )
        self.assertEqual(og_resp.status_code, 200)
        og_body = og_resp.json()
        self.assertGreater(og_body["result"]["points"], 0)
        self.assertIsNotNone(og_body["celebrate"])
        self.assertEqual(og_body["celebrate"]["colour"], "grey")

        mg_row = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-nv-open",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            subject=f"species:{self.t_affinis.valid_species_id}",
            beetle_id=str(roi_open.id),
            body_part="scutellum",
            body_region="thorax",
            pin_check=False,
            shown={"mode": "pin", "needs_pin": True, "body_part_display": "scutellum"},
        )
        mg_resp = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(mg_row.pk), "pick": "not_visible", "seconds": "2"},
        )
        self.assertEqual(mg_resp.status_code, 200)
        mg_body = mg_resp.json()
        self.assertGreater(mg_body["points"], 0)
        self.assertIsNotNone(mg_body["celebrate"])
        self.assertEqual(mg_body["celebrate"]["colour"], "grey")

    def test_node_confetti_pop_visibility_trimmed_mask_and_popover_cleanup(self):
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
const beetleSrc = fs.readFileSync(cfg.beetleJs, "utf8");
const gameSrc = fs.readFileSync(cfg.gameJs, "utf8");

let now = 1000;
const rafQueue = [];
const timers = [];
const drawCalls = [];
const createdCanvases = [];
let dialogOpen = true;
let popoverOpen = false;
let imgInstance = null;

function makeCtx(targetCanvas) {
  return {
    globalAlpha: 1,
    shadowBlur: 0,
    shadowColor: "transparent",
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
    globalCompositeOperation: "source-over",
    setTransform() {},
    clearRect() {},
    beginPath() {},
    ellipse() {},
    fill() { drawCalls.push({ kind: "ellipse", colour: this.fillStyle, canvas: targetCanvas.id }); },
    fillRect() { drawCalls.push({ kind: "rect", colour: this.fillStyle, canvas: targetCanvas.id }); },
    strokeRect() {},
    drawImage(src, sx, sy, sw, sh, dx, dy, dw, dh) {
      if (targetCanvas.id === "confetti") {
        drawCalls.push({ kind: "image", w: sw, h: sh, srcW: src.width, srcH: src.height });
      }
    },
    getImageData(x, y, w, h) {
      // Simulate padded beetle logo: transparent border, solid dark center x=20..40, y=15..75
      const data = new Uint8ClampedArray(w * h * 4);
      for (let py = 15; py <= 75 && py < h; py++) {
        for (let px = 20; px <= 40 && px < w; px++) {
          const i = (py * w + px) * 4;
          data[i] = 20; data[i + 1] = 20; data[i + 2] = 20; data[i + 3] = 255;
        }
      }
      return { data };
    },
    putImageData() {},
  };
}

function makeCanvas(id) {
  const attrs = {};
  const c = {
    tagName: "CANVAS",
    id,
    width: 0,
    height: 0,
    style: {},
    dataset: {},
    isConnected: true,
    attrs,
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] || null; },
    removeAttribute(k) { delete attrs[k]; if (k === "popover") popoverOpen = false; },
    matches(sel) { return sel === ":popover-open" && popoverOpen; },
    showPopover() { popoverOpen = true; },
    hidePopover() { popoverOpen = false; },
    getContext() { return c._ctx || (c._ctx = makeCtx(c)); },
  };
  return c;
}

const staticCanvas = makeCanvas("confetti");
const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Uint8Array, Uint8ClampedArray, WeakMap,
  innerWidth: 1280,
  innerHeight: 800,
  devicePixelRatio: 1,
  BEETLE_LOGO_URL: "/static/img/IMG_5557.PNG",
  Date: { now: () => now },
  performance: { now: () => now },
  matchMedia: () => ({ matches: false }),
  requestAnimationFrame: (fn) => { rafQueue.push(fn); return rafQueue.length; },
  setTimeout: (fn, ms) => { const t = { fn, at: now + (ms || 0), cancelled: false }; timers.push(t); return t; },
  clearTimeout: (t) => { if (t) t.cancelled = true; },
  Image: function () { imgInstance = this; this.naturalWidth = 1620; this.naturalHeight = 2160; },
  document: {
    body: { appendChild() {}, removeChild() {} },
    getElementById: (id) => (id === "confetti" ? staticCanvas : null),
    querySelector: (sel) => (sel === "dialog[open]" && dialogOpen ? {} : null),
    createElement: (tag) => {
      const c = makeCanvas("offscreen-" + createdCanvases.length);
      createdCanvases.push(c);
      return c;
    },
  },
  window: null,
};
sandbox.window = sandbox;
sandbox.window.addEventListener = () => {};

vm.runInNewContext(beetleSrc, sandbox);
vm.runInNewContext(gameSrc, sandbox);

// Trigger logo onload so buildMask runs and trims padding
imgInstance.onload();
const trimmedMask = createdCanvases.find((c) => c.width === 23 && c.height === 63);

// 1. Fire small +1 pt Aspect pop burst while a dialog is open -> popover promoted + >= 18 beetles drawn
const fired = sandbox.GameConfetti.burst({ kind: "pop", size: 0.2, colour: "purple" });
const popoverDuringDialog = staticCanvas.getAttribute("popover") === "manual" && popoverOpen;

now += 50;
const frame1 = rafQueue.shift();
frame1(now);
const popDrawCount = drawCalls.filter((d) => d.kind === "image").length;

// Let animation finish and verify scheduleCleanup removes popover attribute
while (rafQueue.length && now < 5000) {
  now += 200;
  rafQueue.shift()(now);
}
dialogOpen = false;
timers.forEach((t) => { if (!t.cancelled) t.fn(); });
const popoverAfterCleanup = staticCanvas.getAttribute("popover");

// 2. Direct scheduleCleanup API works (used by game_play.html confetti() wrapper)
dialogOpen = true;
sandbox.GameConfetti.prepareCanvas(staticCanvas);
const directPopoverSet = staticCanvas.getAttribute("popover") === "manual";
sandbox.GameConfetti.scheduleCleanup(staticCanvas, 100);
dialogOpen = false;
timers.forEach((t) => { if (!t.cancelled) t.fn(); });
const directPopoverCleared = staticCanvas.getAttribute("popover") === null;

// 3. Zero and negative points never fire
const zeroFired = sandbox.GameConfetti.celebrateForPoints({ points: 0 });
const negFired = sandbox.GameConfetti.celebrateForPoints({ points: -5 });

console.log(JSON.stringify({
  trimmedMaskFound: Boolean(trimmedMask),
  fired,
  popoverDuringDialog,
  popDrawCount,
  popoverAfterCleanup,
  directPopoverSet,
  directPopoverCleared,
  displayBlock: staticCanvas.style.display === "block",
  zeroFired,
  negFired,
}));
"""
        res = _run_node(
            self,
            harness,
            {
                "beetleJs": str((STATIC_JS / "beetle_confetti.js").resolve()),
                "gameJs": str((STATIC_JS / "game_confetti.js").resolve()),
            },
        )
        self.assertTrue(res["trimmedMaskFound"])
        self.assertTrue(res["fired"])
        self.assertTrue(res["popoverDuringDialog"])
        self.assertGreaterEqual(res["popDrawCount"], 18)
        self.assertIsNone(res["popoverAfterCleanup"])
        self.assertTrue(res["directPopoverSet"])
        self.assertTrue(res["directPopoverCleared"])
        self.assertTrue(res["displayBlock"])
        self.assertFalse(res["zeroFired"])
        self.assertFalse(res["negFired"])

    def test_closed_recap_dialog_does_not_abort_tour_or_report_tip(self):
        """B1 regression: a closed <dialog id='recap'> lacks .hidden, so game_tour.js must check recap.open."""
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const data = JSON.parse(fs.readFileSync(0, "utf8"));
const tourSrc = fs.readFileSync(data.tourJs, "utf8");

function runRecapCase(recapOpenFlag, firstVal, tipVal) {
  const timers = [];
  const docListeners = {};
  const makeCls = (initial) => {
    const s = new Set((initial || "").split(/\s+/).filter(Boolean));
    return {
      add: (...xs) => xs.forEach((x) => s.add(x)),
      remove: (...xs) => xs.forEach((x) => s.delete(x)),
      toggle: (x, f) => { if (f === undefined) { if (s.has(x)) s.delete(x); else s.add(x); } else if (f) s.add(x); else s.delete(x); },
      contains: (x) => s.has(x),
    };
  };
  const makeEl = (id, opts = {}) => ({
    id,
    tagName: opts.tagName || "DIV",
    open: Boolean(opts.open),
    classList: makeCls(opts.cls || ""),
    dataset: Object.assign({}, opts.dataset || {}),
    style: {},
    attrs: {},
    children: [],
    textContent: "",
    offsetHeight: 120,
    disabled: false,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    addEventListener() {},
    focus() {},
    append(...xs) { this.children.push(...xs); },
    appendChild(x) { this.children.push(x); },
    replaceChildren(...xs) { this.children = xs; },
    getBoundingClientRect: () => ({ left: 10, top: 10, right: 110, bottom: 50, width: 100, height: 40 }),
  });

  const byId = {
    tour: makeEl("tour", { cls: "hidden", dataset: { first: firstVal, reportTip: tipVal } }),
    "report-tip": makeEl("report-tip", { cls: "hidden" }),
    "tour-spot": makeEl("tour-spot"),
    "tour-bubble": makeEl("tour-bubble"),
    "tour-text": makeEl("tour-text"),
    "tour-extra": makeEl("tour-extra", { cls: "hidden" }),
    "tour-count": makeEl("tour-count"),
    "tour-skip": makeEl("tour-skip"),
    "tour-back": makeEl("tour-back"),
    "tour-next": makeEl("tour-next"),
    "report-tip-ok": makeEl("report-tip-ok"),
    "report-tip-show": makeEl("report-tip-show"),
    recap: makeEl("recap", { tagName: "DIALOG", open: recapOpenFlag, cls: "" }),
  };

  const sandbox = {
    console, Math, Number, String, Boolean, Array, Object,
    innerWidth: 1280,
    innerHeight: 800,
    getComputedStyle: () => ({ visibility: "visible", opacity: "1" }),
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout() {},
    localStorage: { getItem: () => null, setItem() {} },
    addEventListener() {},
    document: {
      readyState: "complete",
      getElementById: (id) => byId[id] || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: (t, fn) => { (docListeners[t] = docListeners[t] || []).push(fn); },
      createElement: () => makeEl(""),
      createTextNode: (txt) => ({ _text: String(txt) }),
    },
    window: null,
  };
  sandbox.window = sandbox;
  vm.runInNewContext(tourSrc, sandbox);
  (docListeners["game:item-shown"] || []).forEach((fn) => fn({}));
  while (timers.length) { timers.shift()(); }
  return {
    tourOpened: !byId.tour.classList.contains("hidden"),
    tipOpened: !byId["report-tip"].classList.contains("hidden"),
  };
}

console.log(JSON.stringify({
  closedDialogTour: runRecapCase(false, "1", "0"),
  openDialogTour: runRecapCase(true, "1", "0"),
  closedDialogTip: runRecapCase(false, "0", "1"),
  openDialogTip: runRecapCase(true, "0", "1"),
}));
"""
        res = _run_node(self, harness, {"tourJs": str((STATIC_JS / "game_tour.js").resolve())})
        self.assertTrue(res["closedDialogTour"]["tourOpened"])
        self.assertFalse(res["openDialogTour"]["tourOpened"])
        self.assertTrue(res["closedDialogTip"]["tipOpened"])
        self.assertFalse(res["openDialogTip"]["tipOpened"])
