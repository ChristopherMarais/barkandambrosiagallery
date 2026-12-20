"""
Comprehensive regression tests for Back & Previous-round review flows across ALL 8 game modes
(Naming, Similarity, Odd One Out, Find Them All, Aspect/Orientation, Morphology Map, Morphology Picker,
and Fact Check) in BOTH standalone pages and Mixed mode (game_play.html):

1. Standardized single-previous-round behavior & copy across ALL modes:
   - ZERO Previous/Next/Older/Newer pager buttons or position counters in ANY Back view.
   - Standardized close/return button label: "Back to game" everywhere.
   - Internal 2-slot buffer ([older, latest]) so Back from a Question opens the latest answered round
     and Back from a Result opens the immediately preceding round (never the current round, never stepping further).
2. Mixed mode (game_play.html):
   - Aspect (orient) rounds are recorded in mixedReviewHistory and displayed cleanly via showOrientPrevious()
     with safe DOM APIs (zero innerHTML) and working lightbox/flag without crashing on box: null.
   - Back works during BOTH Question and Result phases across Classic, Aspect, Morphology Map, Morphology Picker,
     and Fact Check without corrupting live Classic review lightbox/flag context.
   - onMixedExtraAnswered syncs BOTH mixedMorphHost.syncBackButton() and mixedFactHost.syncBackButton().
3. Morphology Map (check_photo) & Morphology Picker (match_beetle) (morph_game.js + morph_pin_overlay.js + morph_game.css):
   - openPreviousDialogWith() calls showModal() STRICTLY BEFORE positionServerPins()/initCardZoomables(),
     schedules requestAnimationFrame + [data-mg='photo-img'] load re-positioning, and strips dead controls.
   - MorphPinOverlay.positionOverlayPins() schedules rAF re-measure when canvas.offsetWidth === 0 even for cached images.
   - Empty .mg-area-side on pin-only Morphology Map Back reviews is hidden cleanly.
   - flagfact:submitted syncs both live and #mg-previous-body cards and persists across reopen.
4. Fact Check (fact_game.js + fact_game.html + fact_game.css):
   - Module-scoped flaggedRowIds + applyFlaggedStateIn + flagfact:submitted sync across embedded & standalone.
   - Standalone #fg-back-btn and card [data-testid='fg-back'] stay synchronized on Question and Result phases.
5. Aspect (orient_game.js + orient_game.css + orient_game.html):
   - .og-previous-dialog and .og-previous-body sit AFTER .og-dialog and @media (min-width: 64rem).
   - Standalone inline #og-review shows the single previous round with "Back to game" (no Prev/Next pager),
     supports Expand, Lighting, Flag, post-skip review, and Result-phase Back.
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_CSS = REPO_ROOT / "static" / "css"
STATIC_JS = REPO_ROOT / "static" / "js"
TEMPLATES = REPO_ROOT / "templates" / "beetles"

PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


class BackReviewTemplateAndCssTests(SimpleTestCase):
    """Static template, CSS cascade, standardization, and hygiene verification across all modes."""

    def test_all_modes_standardize_back_to_game_and_have_no_review_pagers(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        mg_dialogs = (TEMPLATES / "includes" / "morph_game_dialogs.html").read_text(encoding="utf-8")
        fg_html = (TEMPLATES / "fact_game.html").read_text(encoding="utf-8")
        fg_prev = (TEMPLATES / "includes" / "fact_game_previous.html").read_text(encoding="utf-8")
        og_html = (TEMPLATES / "orient_game.html").read_text(encoding="utf-8")
        mg_js = (STATIC_JS / "morph_game.js").read_text(encoding="utf-8")
        fg_js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")
        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")
        mg_css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")
        fg_css = (STATIC_CSS / "fact_game.css").read_text(encoding="utf-8")
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")

        # 1. Every review/Back close button says "Back to game" (zero "Return to current" / "Return to game")
        self.assertIn('id="previous-done" class="btn-primary w-full h-12 text-base rounded-xl">Back to game</button>', play_html)
        self.assertIn('include "beetles/includes/fact_game_previous.html"', play_html)
        self.assertIn('include "beetles/includes/fact_game_previous.html"', fg_html)
        self.assertIn('id="fg-previous-done" class="btn-primary fg-tap" data-testid="fg-previous-done">Back to game</button>', fg_prev)
        self.assertIn('id="mg-previous-done" class="btn-primary mg-tap" data-testid="mg-previous-done">Back to game</button>', mg_dialogs)
        self.assertNotIn('id="og-previous-dialog"', og_html)
        self.assertIn('returnSpan.textContent = "Back to game";', og_js)

        for label, src in (
            ("game_play.html", play_html),
            ("morph_game_dialogs.html", mg_dialogs),
            ("fact_game.html", fg_html),
            ("orient_game.html", og_html),
            ("morph_game.js", mg_js),
            ("fact_game.js", fg_js),
            ("orient_game.js", og_js),
        ):
            self.assertNotIn("Return to current", src, label)
            self.assertNotIn("Return to game", src, label)

        # 2. ZERO pager buttons or position counters in ANY Back view
        forbidden_pager_tokens = (
            "previous-pager",
            "previous-older",
            "previous-newer",
            "previous-pos",
            "mg-previous-pager",
            "mg-previous-older",
            "mg-previous-newer",
            "mg-previous-pos",
            "fg-previous-pager",
            "fg-previous-older",
            "fg-previous-newer",
            "fg-previous-pos",
            "og-review-nav",
            "og-review-prev",
            "og-review-next",
            "og-review-pos",
        )
        for label, src in (
            ("game_play.html", play_html),
            ("morph_game_dialogs.html", mg_dialogs),
            ("fact_game.html", fg_html),
            ("orient_game.html", og_html),
            ("morph_game.js", mg_js),
            ("fact_game.js", fg_js),
            ("orient_game.js", og_js),
            ("morph_game.css", mg_css),
            ("fact_game.css", fg_css),
            ("orient_game.css", og_css),
        ):
            for tok in forbidden_pager_tokens:
                self.assertNotIn(tok, src, f"{tok} must not exist in {label}")

        # 3. 2-slot buffer caps across all modes
        self.assertIn("const MAX_MIXED_HISTORY = 2;", play_html)
        self.assertIn("var MAX_HISTORY = 2;", mg_js)
        self.assertIn("var MAX_RESULT_HISTORY = 2;", mg_js)
        self.assertIn("var MAX_HISTORY = 2;", fg_js)
        self.assertIn("var MAX_SESSION_HISTORY = 2;", fg_js)
        self.assertIn("const MAX_HISTORY = 2;", og_js)

        # 4. CSS cascade ordering & full-viewport inline Previous round pages (not floating <dialog> modals)
        og_prev_idx = og_css.index(".og-previous-page {")
        self.assertGreater(og_prev_idx, og_css.index(".og-dialog {"))
        self.assertGreater(og_prev_idx, og_css.index("@media (min-width: 64rem)"))
        self.assertIn(".og-previous-body > .og-stage", og_css[og_prev_idx:])
        self.assertNotIn(".og-previous-dialog", og_css)

        self.assertIn('<div id="mg-previous-dialog" class="mg-previous-page"', mg_dialogs)
        self.assertNotIn('<dialog id="mg-previous-dialog"', mg_dialogs)
        self.assertIn('<div id="fg-previous-dialog" class="fg-previous-page"', fg_prev)
        self.assertNotIn('<dialog id="fg-previous-dialog"', fg_prev)
        self.assertNotIn('<dialog id="fg-previous-dialog"', fg_html)
        self.assertNotIn('<dialog id="fg-previous-dialog"', play_html)

        mg_prev_idx = mg_css.index(".mg-previous-page {")
        self.assertGreater(mg_prev_idx, mg_css.index(".mg-dialog {"))
        self.assertGreater(mg_prev_idx, mg_css.index("@media (min-width: 64rem)"))
        mg_prev_chunk = mg_css[mg_prev_idx:]
        self.assertIn(".mg-previous-page[hidden]", mg_prev_chunk)
        self.assertIn(".mg-previous-body .mg-area-side[hidden]", mg_prev_chunk)
        self.assertIn(".mg-previous-return", mg_prev_chunk)
        self.assertNotIn(".mg-previous-dialog", mg_css)
        self.assertIn(".mg-pin-legend { flex: none;", mg_css)

        fg_prev_idx = fg_css.index(".fg-previous-page {")
        self.assertGreater(fg_prev_idx, fg_css.index(".fg-dialog {"))
        self.assertGreater(fg_prev_idx, fg_css.index("@media (min-width: 64rem)"))
        self.assertIn(".fg-previous-page[hidden]", fg_css[fg_prev_idx:])
        self.assertIn(".fg-previous-return", fg_css[fg_prev_idx:])
        self.assertNotIn(".fg-previous-dialog", fg_css)

        # 5. Mixed mode Aspect recording, safe DOM review rendering, Fact syncBackButton, and hygiene
        self.assertIn('kind: "orient"', play_html)
        self.assertIn("function showOrientPrevious(", play_html)
        self.assertIn("Recorded aspect", play_html)
        self.assertIn("mixedFactHost.syncBackButton()", play_html)
        self.assertIn("if (typeof document.addEventListener === \"function\")", mg_js)
        self.assertIn("if (typeof document.addEventListener === \"function\")", fg_js)
        for label, src in (
            ("morph_game.js", mg_js),
            ("fact_game.js", fg_js),
            ("orient_game.js", og_js),
            ("morph_pin_overlay.js", (STATIC_JS / "morph_pin_overlay.js").read_text(encoding="utf-8")),
        ):
            self.assertNotIn("MutationObserver", src, label)

        for rel in (
            TEMPLATES / "includes" / "morph_game_dialogs.html",
            TEMPLATES / "fact_game.html",
            TEMPLATES / "orient_game.html",
        ):
            self.assertIsNone(PROSE_DASH_RE.search(rel.read_text(encoding="utf-8")), str(rel))


def _node_or_skip(test_case):
    node = shutil.which("node")
    if not node:
        test_case.skipTest("node executable not available")
    return node


def _run_node(test_case, harness, stdin_text):
    node = _node_or_skip(test_case)
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(harness)
        script_path = Path(tf.name)
    try:
        proc = subprocess.run([node, str(script_path)], input=stdin_text, capture_output=True, text=True)
    finally:
        script_path.unlink(missing_ok=True)
    test_case.assertEqual(proc.returncode, 0, f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


class MixedModeBackRuntimeTests(SimpleTestCase):
    """Node.js VM test exercising real game_play.html + morph_game.js + fact_game.js + morph_pin_overlay.js."""

    def test_mixed_mode_records_all_five_review_types_and_always_opens_single_immediate_previous(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        # Extract the main inline <script> block in game_play.html (the one starting with `(function () {`)
        marker = "<script>\n(function () {"
        start = play_html.index(marker) + len("<script>\n")
        end = play_html.index("</script>", start)
        play_js = play_html[start:end]

        overlay_js = (STATIC_JS / "morph_pin_overlay.js").read_text(encoding="utf-8")
        morph_js = (STATIC_JS / "morph_game.js").read_text(encoding="utf-8")
        fact_js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const payload = JSON.parse(fs.readFileSync(0, "utf8"));

function makeClassList(initial = "") {
  const set = new Set((initial || "").split(/\s+/).filter(Boolean));
  return {
    add(...cls) { cls.forEach((c) => { if (c) set.add(c); }); },
    remove(...cls) { cls.forEach((c) => set.delete(c)); },
    contains(c) { return set.has(c); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) { set.add(c); return true; }
      set.delete(c); return false;
    },
    [Symbol.iterator]() { return set.values(); },
  };
}

function matchesSelector(el, sel) {
  if (!el || !sel || el.nodeType !== 1) return false;
  return sel.split(",").some((rawPart) => {
    const part = rawPart.trim();
    if (!part) return false;
    if (part.includes(" ")) {
      const tokens = part.split(/\s+/).filter(Boolean);
      const last = tokens[tokens.length - 1];
      if (!matchesSimple(el, last)) return false;
      let cur = el.parentNode;
      let idx = tokens.length - 2;
      while (cur && idx >= 0) {
        if (matchesSimple(cur, tokens[idx])) idx -= 1;
        cur = cur.parentNode;
      }
      return idx < 0;
    }
    return matchesSimple(el, part);
  });
}

function matchesSimple(el, s) {
  if (!el || el.nodeType !== 1) return false;
  let rest = s.trim();
  const notMatches = [];
  rest = rest.replace(/:not\(([^)]+)\)/g, (_, inner) => { notMatches.push(inner); return ""; });
  for (const nm of notMatches) {
    if (matchesSimple(el, nm)) return false;
  }
  if (rest.startsWith(":scope >")) rest = rest.slice(8).trim();
  if (rest === ":disabled") return Boolean(el.disabled);
  if (rest === ":checked") return Boolean(el.checked);
  const tagMatch = rest.match(/^([a-zA-Z0-9_-]+)/);
  if (tagMatch && !rest.startsWith(".") && !rest.startsWith("#") && !rest.startsWith("[")) {
    if (el.tagName !== tagMatch[1].toUpperCase()) return false;
    rest = rest.slice(tagMatch[1].length);
  }
  const idMatches = rest.match(/#[a-zA-Z0-9_-]+/g) || [];
  for (const idm of idMatches) {
    if (el.id !== idm.slice(1)) return false;
  }
  rest = rest.replace(/#[a-zA-Z0-9_-]+/g, "");
  const attrRe = /\[([^\]=]+)(?:=['"]?([^\]'"]*)['"]?)?\]/g;
  let am;
  while ((am = attrRe.exec(rest)) !== null) {
    const k = am[1].trim();
    const v = am[2];
    if (k === "open") { if (!el.open) return false; continue; }
    if (k === "hidden") { if (!el.hidden) return false; continue; }
    const got = el.getAttribute(k);
    if (v === undefined) {
      if (got === null) return false;
    } else if (got !== v) {
      return false;
    }
  }
  rest = rest.replace(attrRe, "");
  if (rest.includes(":checked")) { if (!el.checked) return false; rest = rest.replace(/:checked/g, ""); }
  if (rest.includes(":disabled")) { if (!el.disabled) return false; rest = rest.replace(/:disabled/g, ""); }
  const clsMatches = rest.match(/\.[a-zA-Z0-9_-]+/g) || [];
  for (const cm of clsMatches) {
    if (!el.classList.contains(cm.slice(1))) return false;
  }
  return true;
}

const byId = {};
const docListeners = {};
const winListeners = {};
const rafQueue = [];

function makeNode(tag, attrs = {}, parent = null) {
  const listeners = {};
  const attrMap = Object.assign({}, attrs);
  const dataset = {};
  Object.keys(attrMap).forEach((k) => {
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      dataset[camel] = String(attrMap[k]);
    }
  });
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: attrMap.id || "",
    classList: makeClassList(attrMap.class || ""),
    children: [],
    childNodes: [],
    parentNode: parent,
    parentElement: parent,
    dataset,
    type: attrMap.type || "",
    name: attrMap.name || "",
    value: attrMap.value !== undefined ? String(attrMap.value) : "",
    action: attrMap.action || "",
    src: attrMap.src || "",
    href: attrMap.href || "",
    title: attrMap.title || "",
    disabled: Boolean(attrMap.disabled),
    checked: Boolean(attrMap.checked),
    hidden: Boolean(attrMap.hidden),
    open: Boolean(attrMap.open),
    complete: true,
    naturalWidth: 640,
    naturalHeight: 480,
    offsetWidth: 600,
    offsetHeight: 450,
    clientWidth: 600,
    clientHeight: 450,
    scrollTop: 0,
    options: [],
    selectedIndex: 0,
    style: {
      setProperty(k, v) { this[k] = v; },
      removeProperty(k) { delete this[k]; },
    },
    get className() { return Array.from(el.classList).join(" "); },
    set className(v) { el.classList = makeClassList(v); },
    get textContent() {
      if (el._text !== undefined) return el._text;
      return el.childNodes.map((c) => (typeof c === "string" ? c : c.textContent)).join("");
    },
    set textContent(v) { el._text = String(v); el.children = []; el.childNodes = []; },
    get firstChild() { return el.children[0] || null; },
    get isConnected() { return true; },
    get form() { return el.closest("form"); },
    getAttribute(k) {
      if (k === "id") return el.id || null;
      if (k === "class") return el.className || null;
      if (k === "action") return el.action || attrMap.action || null;
      if (k === "src") return el.src || attrMap.src || null;
      if (k === "hidden") return el.hidden ? "" : null;
      if (k === "open") return el.open ? "" : null;
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        if (camel in el.dataset) return String(el.dataset[camel]);
      }
      return Object.prototype.hasOwnProperty.call(attrMap, k) ? String(attrMap[k]) : null;
    },
    setAttribute(k, v) {
      attrMap[k] = String(v);
      if (k === "id") { el.id = String(v); byId[el.id] = el; }
      else if (k === "open") el.open = true;
      else if (k === "hidden") el.hidden = true;
      else if (k === "src") el.src = String(v);
      else if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        el.dataset[camel] = String(v);
      }
    },
    removeAttribute(k) {
      delete attrMap[k];
      if (k === "open") el.open = false;
      else if (k === "hidden") el.hidden = false;
      else if (k === "src") el.src = "";
      else if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        delete el.dataset[camel];
      }
    },
    appendChild(child) {
      if (!child) return child;
      if (child.isFragment) {
        child.childNodes.slice().forEach((c) => el.appendChild(c));
        return child;
      }
      el._text = undefined;
      if (typeof child === "string") {
        el.childNodes.push(child);
        return child;
      }
      child.parentNode = el;
      child.parentElement = el;
      el.childNodes.push(child);
      if (child.nodeType === 1) el.children.push(child);
      return child;
    },
    append(...items) {
      items.forEach((it) => { if (it !== null && it !== undefined) el.appendChild(it); });
    },
    prepend(...items) {
      items.reverse().forEach((it) => {
        if (!it) return;
        el._text = undefined;
        if (typeof it === "string") { el.childNodes.unshift(it); return; }
        it.parentNode = el;
        it.parentElement = el;
        el.childNodes.unshift(it);
        if (it.nodeType === 1) el.children.unshift(it);
      });
    },
    insertBefore(child, ref) {
      return el.appendChild(child);
    },
    removeChild(child) {
      el.children = el.children.filter((c) => c !== child);
      el.childNodes = el.childNodes.filter((c) => c !== child);
      if (child && child.nodeType === 1) { child.parentNode = null; child.parentElement = null; }
      return child;
    },
    replaceChildren(...items) {
      el.children = [];
      el.childNodes = [];
      el._text = undefined;
      items.forEach((it) => { if (it !== null && it !== undefined) el.appendChild(it); });
    },
    remove() {
      if (el.parentNode) el.parentNode.removeChild(el);
    },
    contains(other) {
      let cur = other;
      while (cur) {
        if (cur === el) return true;
        cur = cur.parentNode;
      }
      return false;
    },
    matches(sel) { return matchesSelector(el, sel); },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (matchesSelector(cur, sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      (function walk(node) {
        for (const c of node.children || []) {
          if (matchesSelector(c, sel)) out.push(c);
          walk(c);
        }
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener(t, fn) { listeners[t] = (listeners[t] || []).filter((f) => f !== fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || el;
      if (typeof ev.preventDefault !== "function") ev.preventDefault = () => { ev.defaultPrevented = true; };
      if (typeof ev.stopPropagation !== "function") ev.stopPropagation = () => { ev._stopped = true; };
      let cur = el;
      while (cur) {
        const list = cur._listeners && cur._listeners[ev.type] ? cur._listeners[ev.type].slice() : [];
        for (const fn of list) fn.call(cur, ev);
        if (ev._stopped || !ev.bubbles) break;
        cur = cur.parentNode;
      }
      return true;
    },
    _listeners: listeners,
    click() { el.dispatchEvent({ type: "click", bubbles: true, target: el, preventDefault() {}, stopPropagation() {} }); },
    focus() {},
    blur() {},
    scrollIntoView() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: el.offsetWidth || 400, height: el.offsetHeight || 300 }; },
    getClientRects() { return [{ width: 10, height: 10 }]; },
    getContext() {
      return {
        fillStyle: "", strokeStyle: "", lineWidth: 1,
        fillRect() {}, drawImage() {}, beginPath() {}, rect() {}, roundRect() {}, stroke() {},
      };
    },
    cloneNode() {
      const c = makeNode(el.tagName.toLowerCase(), Object.assign({}, attrMap));
      c.textContent = el.textContent;
      return c;
    },
  };
  if (tag === "dialog") {
    el.showModal = () => { el.open = true; };
    el.close = () => { el.open = false; };
  }
  if (el.id) byId[el.id] = el;
  if (parent) parent.appendChild(el);
  return el;
}

function reg(tag, id, attrs = {}, parent = null) {
  return makeNode(tag, Object.assign({ id }, attrs), parent);
}

const docBody = makeNode("body");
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
reg("button", "progress-btn", { class: "hidden" }, gameRoot);
reg("span", "progress-dot", { class: "hidden" }, gameRoot);
reg("div", "progress-pop", { class: "hidden" }, gameRoot);
reg("span", "level-chip", { class: "hidden" }, gameRoot);
reg("div", "pp-bar-row", { class: "hidden" }, gameRoot);
reg("span", "pp-lv-from", {}, gameRoot);
reg("div", "pp-lv-fill", {}, gameRoot);
reg("span", "pp-lv-to", {}, gameRoot);
reg("span", "pp-session-val", {}, gameRoot);
reg("span", "pp-session-unit", {}, gameRoot);
reg("span", "pp-today-val", {}, gameRoot);
reg("span", "pp-streak-val", {}, gameRoot);
reg("span", "pp-streak-unit", {}, gameRoot);
const comboEl = reg("span", "combo", { class: "hidden" }, gameRoot);
reg("span", "combo-text", {}, comboEl);
reg("span", "pp-ach-count", { class: "hidden" }, gameRoot);
reg("ul", "session-achievements-list", { class: "hidden" }, gameRoot);
reg("p", "session-achievements-empty", {}, gameRoot);
reg("div", "level-bar", {}, gameRoot);
reg("div", "toolbar", { class: "hidden" }, gameRoot);
reg("button", "focus-btn", {}, gameRoot);
reg("i", "focus-icon", {}, gameRoot);
reg("span", "focus-label", {}, gameRoot);
reg("div", "error", { class: "hidden" }, gameRoot);
reg("div", "loading", {}, gameRoot);
reg("p", "loading-line", {}, gameRoot);
reg("div", "loading-bar", { class: "hidden" }, gameRoot);

const stageEl = reg("div", "stage", { class: "hidden" }, gameRoot);
const mixedExtra = reg("div", "mixed-extra", { class: "hidden" }, stageEl);
const mixedExtraInner = reg("div", "mixed-extra-inner", {}, mixedExtra);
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
["dorsal", "lateral", "ventral", "frontal", "posterior", "tilted"].forEach((k) => {
  makeNode("button", { class: "orient-opt", "data-orient": k, "data-cardinal": k === "tilted" ? "" : "1" }, orientChoices);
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

const focusSheet = reg("div", "focus-sheet", { class: "hidden" }, gameRoot);
reg("button", "close-focus", {}, focusSheet);
reg("div", "focus-ranks", {}, focusSheet);
reg("select", "focus-value", {}, focusSheet);
reg("button", "focus-save", {}, focusSheet);
reg("button", "focus-clear", {}, focusSheet);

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

const mgPrevDlg = reg("div", "mg-previous-dialog", { class: "mg-previous-page", hidden: true }, docBody);
mgPrevDlg.hidden = true;
const mgPrevBody = reg("div", "mg-previous-body", {}, mgPrevDlg);
const mgPrevFoot = makeNode("div", { "data-mg-previous-foot": "" }, mgPrevDlg);
reg("button", "mg-previous-close", { type: "button" }, mgPrevDlg);
reg("button", "mg-previous-done", { type: "button" }, mgPrevFoot);

const fgPrevDlg = reg("div", "fg-previous-dialog", { class: "fg-previous-page", hidden: true }, docBody);
fgPrevDlg.hidden = true;
const fgPrevBody = reg("div", "fg-previous-body", {}, fgPrevDlg);
const fgPrevFoot = makeNode("div", { "data-fg-previous-foot": "" }, fgPrevDlg);
reg("button", "fg-previous-close", { type: "button" }, fgPrevDlg);
reg("button", "fg-previous-done", { type: "button" }, fgPrevFoot);

function wireCardBuilder(container) {
  Object.defineProperty(container, "innerHTML", {
    get() { return this._html || ""; },
    set(val) {
      this._html = String(val || "");
      this.children = [];
      this.childNodes = [];
      const html = this._html;
      if (html === "__MORPH_MAP_Q__") {
        const form = makeNode("form", { class: "mg-card", "data-mg": "answer", "data-format": "check_photo", "data-testid": "mg-locate-card", action: "/game/morphology/answer/" }, this);
        makeNode("input", { type: "hidden", name: "id", value: "301" }, form);
        makeNode("input", { type: "hidden", name: "pin_x", value: "0.45", "data-mg": "pin-x" }, form);
        makeNode("input", { type: "hidden", name: "pin_y", value: "0.35", "data-mg": "pin-y" }, form);
        makeNode("input", { type: "hidden", name: "pick", value: "pin" }, form);
        const wrap = makeNode("div", { class: "mg-photo-wrap", "data-mg": "photo-wrap", "data-needs-pin": "1" }, form);
        const vp = makeNode("div", { class: "mg-photo-viewport" }, wrap);
        const canvas = makeNode("div", { class: "mg-photo-canvas", "data-mg": "photo-canvas" }, vp);
        makeNode("img", { class: "mg-photo-img", src: "/crop/m1-s.jpg", "data-mg": "photo-img" }, canvas);
        makeNode("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, form);
        makeNode("button", { type: "submit", "data-testid": "mg-answer" }, form);
      } else if (html === "__MORPH_MAP_R__") {
        const card = makeNode("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "301", "data-kind": "morph-map" }, this);
        const wrap = makeNode("div", { class: "mg-photo-wrap", "data-mg": "photo-wrap", "data-crop-pad": "0.25", "data-needs-pin": "0" }, card);
        const jsonWrap = makeNode("div", { "data-mg-community-pins-json": "" }, wrap);
        const script = makeNode("script", { id: "mg-community-pins" }, jsonWrap);
        script.textContent = JSON.stringify([{ x: 0.44, y: 0.36, n: 1 }, { x: 0.46, y: 0.37, n: 1 }]);
        const vp = makeNode("div", { class: "mg-photo-viewport" }, wrap);
        const canvas = makeNode("div", { class: "mg-photo-canvas", "data-mg": "photo-canvas" }, vp);
        makeNode("img", { class: "mg-photo-img", src: "/crop/m1-s.jpg", "data-mg": "photo-img" }, canvas);
        const overlay = makeNode("div", { class: "mg-pin-overlay", "data-mg": "pin-overlay" }, canvas);
        makeNode("div", { class: "mg-overlay-layer", "data-mg-layer": "community-pins", hidden: true }, overlay);
        makeNode("span", { class: "mg-pin mg-pin-user", "data-mg": "result-pin", "data-roi-x": "0.45", "data-roi-y": "0.35" }, overlay);
        const side = makeNode("div", { class: "mg-area-side" }, card);
        const foot = makeNode("div", { class: "mg-side-footer" }, card);
        const nf = makeNode("form", { "data-mg": "next" }, foot);
        makeNode("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, nf);
        makeNode("button", { type: "submit", "data-testid": "mg-next" }, nf);
      } else if (html === "__MORPH_PICKER_Q__") {
        const form = makeNode("form", { class: "mg-card", "data-mg": "answer", "data-format": "match_beetle", "data-testid": "mg-match-card", action: "/game/morphology/answer/" }, this);
        makeNode("input", { type: "hidden", name: "id", value: "302" }, form);
        const cb = makeNode("input", { type: "checkbox", name: "pick_slots", value: "0" }, form);
        cb.checked = true;
        makeNode("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, form);
        makeNode("button", { type: "submit", "data-testid": "mg-answer" }, form);
      } else if (html === "__MORPH_PICKER_R__") {
        const card = makeNode("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "302", "data-kind": "morph-picker" }, this);
        const side = makeNode("div", { class: "mg-area-side" }, card);
        makeNode("dl", { class: "mg-summary-box", "data-testid": "mg-result-summary" }, side);
        const foot = makeNode("div", { class: "mg-side-footer" }, card);
        const nf = makeNode("form", { "data-mg": "next" }, foot);
        makeNode("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, nf);
        makeNode("button", { type: "submit", "data-testid": "mg-next" }, nf);
      } else if (html === "__FACT_Q__") {
        const form = makeNode("form", { class: "fg-card", "data-fg": "answer", action: "/game/source/answer/" }, this);
        makeNode("input", { type: "hidden", name: "id", value: "401" }, form);
        const rad = makeNode("input", { type: "radio", name: "pick", value: "opt:0" }, form);
        rad.checked = true;
        makeNode("button", { type: "button", "data-fg": "back", "data-testid": "fg-back", "aria-disabled": "true" }, form);
        makeNode("button", { type: "submit", "data-testid": "fg-answer" }, form);
      } else if (html === "__FACT_R__") {
        const card = makeNode("div", { class: "fg-card", "data-testid": "fg-result", "data-fg-row-id": "401", "data-kind": "fact" }, this);
        const foot = makeNode("div", { class: "fg-side-footer" }, card);
        const nf = makeNode("form", { "data-fg": "next" }, foot);
        makeNode("button", { type: "button", "data-fg": "back", "data-testid": "fg-back", "aria-disabled": "true" }, nf);
        makeNode("button", { type: "submit", "data-testid": "fg-next" }, nf);
      }
    },
  });
}
wireCardBuilder(mixedExtraInner);
wireCardBuilder(mgPrevBody);
wireCardBuilder(fgPrevBody);

class FakeFormData {
  constructor(form) {
    this.map = new Map();
    if (form && form.querySelectorAll) {
      form.querySelectorAll("input").forEach((inp) => {
        if (!inp.name) return;
        if ((inp.type === "checkbox" || inp.type === "radio") && !inp.checked) return;
        this.map.set(inp.name, inp.value || "");
      });
    }
  }
  set(k, v) { this.map.set(k, String(v)); }
  append(k, v) { this.map.set(k, String(v)); }
  get(k) { return this.map.has(k) ? this.map.get(k) : null; }
}

let nowMs = 50000;
const rollOrder = ["orient", "morph_locate", "morph_pair", "fact", ""];
let rollCursor = 0;
const flagReports = [];

const classicItem1 = {
  index: 0,
  mode: "classify",
  images: [{ url: "/img/c1.jpg", small: "/crop/c1-s.jpg", large: "/crop/c1-l.jpg", box: [0.1, 0.1, 0.5, 0.5], ar: 1.2 }],
  prefetch: [],
};
const classicItem2 = {
  index: 1,
  mode: "classify",
  images: [{ url: "/img/c2.jpg", small: "/crop/c2-s.jpg", large: "/crop/c2-l.jpg", box: [0.1, 0.1, 0.5, 0.5], ar: 1.2 }],
  prefetch: [],
};
const classicReview1 = {
  mode: "classify",
  where: { round: "r-1", index: 0 },
  headline: "Right on classic round 1",
  verdict: "wrong",
  points: 5,
  images: classicItem1.images,
  classify: {
    truth: { subfamily: "Scolytinae", tribe: "Ipini", genus: "Ips", species: "Ips calligraphus" },
    ranks: [
      { rank: "subfamily", yours: "Scolytinae", yours_url: "/taxonomy/?subfamily=Scolytinae", truth: "Scolytinae", state: "right" },
      { rank: "tribe", yours: "Ipini", yours_url: "/taxonomy/?subfamily=Scolytinae&tribe=Ipini", truth: "Ipini", state: "right" },
      { rank: "genus", yours: "Ips", yours_url: "/taxonomy/?subfamily=Scolytinae&tribe=Ipini&genus=Ips", truth: "Ips", state: "right" },
      { rank: "species", yours: "Ips typographus", yours_url: "/taxonomy/?species=sp_ips_typo", truth: "Ips calligraphus", state: "wrong" },
    ],
  },
  beetles: [{ validated: true, ranks: [{ rank: "subfamily", name: "Scolytinae" }] }],
};
const classicReview2 = {
  mode: "classify",
  where: { round: "r-1", index: 1 },
  headline: "Right on classic round 6",
  verdict: null,
  points: 5,
  images: classicItem2.images,
  classify: {
    truth: null,
    players: 0,
    ranks: [
      { rank: "subfamily", yours: "Platypodinae", yours_url: "/taxonomy/?subfamily=Platypodinae", players: null, ai: null },
      { rank: "tribe", yours: "", players: null, ai: null },
      { rank: "genus", yours: "", players: null, ai: null },
      { rank: "species", yours: "", players: null, ai: null },
    ],
  },
  beetles: [{ validated: false, ranks: [{ rank: "subfamily", name: "Platypodinae" }] }],
};

let classicAnswerCount = 0;
function makeResp(body) {
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
}

const sandbox = {
  console,
  Math: Object.create(Math, {
    random: {
      value() {
        const nextKind = rollOrder[Math.min(rollCursor, rollOrder.length - 1)];
        rollCursor += 1;
        if (nextKind === "orient") return 0.05;
        if (nextKind === "morph_locate") return 0.25;
        if (nextKind === "morph_pair") return 0.45;
        if (nextKind === "fact") return 0.65;
        return 0.95;
      },
    },
  }),
  Number, String, Boolean, Array, Object, Map, Set, URL, URLSearchParams,
  Date: { now: () => nowMs },
  performance: { now: () => nowMs, mark() {}, measure() {}, clearMarks() {}, getEntriesByName: () => [] },
  setTimeout: (fn) => { return 1; },
  clearTimeout: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  requestAnimationFrame: (fn) => { rafQueue.push(fn); return rafQueue.length; },
  cancelAnimationFrame: () => {},
  FormData: FakeFormData,
  Event: class FakeEvent { constructor(type, opts) { this.type = type; this.bubbles = Boolean(opts && opts.bubbles); } },
  CustomEvent: class FakeCustomEvent { constructor(type, opts) { this.type = type; this.detail = opts && opts.detail; } },
  Image: class FakeImage {
    constructor() { this.naturalWidth = 640; this.naturalHeight = 480; }
    set src(v) { this._src = v; queueMicrotask(() => { if (this.onload) this.onload(); }); }
    get src() { return this._src || ""; }
    decode() { return Promise.resolve(); }
  },
  navigator: {},
  history: { state: null, pushState() {} },
  localStorage: { getItem: () => null, setItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  location: { href: "http://localhost/game/play/mixed/", origin: "http://localhost", pathname: "/game/play/mixed/" },
  innerWidth: 1280,
  innerHeight: 800,
  getComputedStyle: () => ({ fontSize: "16px", gridTemplateColumns: "1fr 1fr", visibility: "visible" }),
  matchMedia: () => ({ matches: true, addEventListener() {} }),
  digitGroupsText: (v) => String(v),
  onLongPress: () => {},
  FlagRoiModal: {
    _open: false,
    isOpen() { return this._open; },
    open(cfg) { flagReports.push(cfg); if (cfg.onSuccess) cfg.onSuccess({ ok: true }); },
    close() { this._open = false; },
  },
  fetch(url, opts) {
    if (url.includes("/game/api/start/")) {
      return makeResp({
        round: "r-1",
        item: classicItem1,
        chip: { today: 1, goal: 20, streak: 1, level: 5, level_progress: 0.5 },
        prefs: {
          choose_game: true,
          light: true,
          focus_ranks: [{ rank: "subfamily", unlocked: true, level: 2 }],
          games: [],
          all_modes: {
            classic_count: 1,
            orient_in_mixed: true, orient_weight: 0.2,
            orient_next_url: "/game/orientation/next/",
            orient_answer_url: "/game/orientation/answer/",
            orient_report_url: "/game/orientation/report-image/",
            morph_locate_in_mixed: true, morph_locate_weight: 0.2,
            morph_pair_in_mixed: true, morph_pair_weight: 0.2,
            morph_next_url: "/game/morphology/next/",
            fact_in_mixed: true, fact_weight: 0.2, fact_min_session: 0,
            fact_next_url: "/game/source/next/",
          },
        },
      });
    }
    if (url.includes("/game/api/taxa/")) {
      return makeResp({ options: [{ value: "Scolytinae" }, { value: "Platypodinae" }] });
    }
    if (url.includes("/game/api/answer/")) {
      classicAnswerCount += 1;
      if (classicAnswerCount === 1) {
        return makeResp({ review: classicReview1, next: 1, item: classicItem2, round: "r-1" });
      }
      return makeResp({ review: classicReview2, next: null, done: true, round: "r-1" });
    }
    if (url.includes("/game/orientation/next/")) {
      return makeResp({ q: { id: 201, crop_small: "/crop/o1-s.jpg", crop_large: "/crop/o1-l.jpg", aspect_ratio: 1.33 } });
    }
    if (url.includes("/game/orientation/answer/")) {
      return makeResp({
        result: {
          id: 201,
          verdict: "right",
          headline: "Right on aspect!",
          points: 2,
          points_text: "+2 pts",
          detail: "Matched dorsal view.",
          choice_label: "Dorsal",
          expected_label: "Dorsal",
          species_name: "Ips typographus",
          crop_small: "/crop/o1-s.jpg",
          crop_large: "/crop/o1-l.jpg",
        },
      });
    }
    if (url.includes("/game/morphology/next/")) {
      const sub = opts && opts.body && opts.body.get ? opts.body.get("submode") : "";
      return makeResp({ card: sub === "match" ? "__MORPH_PICKER_Q__" : "__MORPH_MAP_Q__" });
    }
    if (url.includes("/game/morphology/answer/")) {
      const rid = opts && opts.body && opts.body.get ? opts.body.get("id") : "";
      return makeResp({ card: rid === "302" ? "__MORPH_PICKER_R__" : "__MORPH_MAP_R__", points: 3 });
    }
    if (url.includes("/game/source/next/")) {
      return makeResp({ card: "__FACT_Q__" });
    }
    if (url.includes("/game/source/answer/")) {
      return makeResp({ card: "__FACT_R__", points: 4 });
    }
    return makeResp({});
  },
  document: {
    body: docBody,
    documentElement: { style: { setProperty() {}, removeProperty() {} } },
    visibilityState: "visible",
    getElementById: (id) => byId[id] || null,
    querySelector(sel) {
      if (sel === 'meta[name="csrf-token"]') return { content: "tok", getAttribute: () => "tok" };
      if (sel === "dialog[open]") {
        return null;
      }
      return docBody.querySelector(sel);
    },
    querySelectorAll: (sel) => docBody.querySelectorAll(sel),
    createElement: (tag) => makeNode(tag),
    createTextNode: (t) => String(t),
    createDocumentFragment: () => ({ isFragment: true, childNodes: [], appendChild(c) { this.childNodes.push(c); } }),
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener(t, fn) { docListeners[t] = (docListeners[t] || []).filter((f) => f !== fn); },
    dispatchEvent(ev) {
      (docListeners[ev.type] || []).forEach((fn) => fn(ev));
    },
  },
  window: null,
};
sandbox.window = sandbox;
sandbox.addEventListener = (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); };
sandbox.removeEventListener = () => {};

function flush(n = 8) {
  let p = Promise.resolve();
  for (let i = 0; i < n; i += 1) p = p.then(() => new Promise((r) => setImmediate(r)));
  return p;
}
function fireDocKey(type, key) {
  const ev = { type, key, repeat: false, target: docBody, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
  (docListeners[type] || []).forEach((fn) => fn(ev));
  return ev;
}

vm.runInNewContext(payload.overlayJs, sandbox);
vm.runInNewContext(payload.morphJs, sandbox);
vm.runInNewContext(payload.factJs, sandbox);
vm.runInNewContext(payload.playJs, sandbox);

(async () => {
  await flush(10);
  const r1QBackDisabled = byId["back"].getAttribute("aria-disabled");

  // Round 1: Classic Naming
  nowMs += 1000;
  byId["pick-subfamily"].value = "Scolytinae";
  byId["pick-subfamily"].dispatchEvent({ type: "change", bubbles: true });
  await flush(6);
  byId["submit"].click();
  await flush(8);
  const r1ResultBackDisabled = byId["back"].getAttribute("aria-disabled");
  const r1LiveReviewText = byId["review"].textContent;
  const r1LivePicksEl = byId["review"].querySelector("[data-testid='rv-classify-picks']");
  const r1LivePicks = r1LivePicksEl ? {
    text: r1LivePicksEl.textContent,
    rightTicks: r1LivePicksEl.querySelectorAll(".rv-yes").length,
    wrongTicks: r1LivePicksEl.querySelectorAll(".rv-no").length,
    links: r1LivePicksEl.querySelectorAll("a.rv-taxon-link").length,
    italics: r1LivePicksEl.querySelectorAll("em").length,
  } : null;

  // Advance to Round 2: Aspect (orient)
  nowMs += 1000;
  byId["submit"].click();
  await flush(8);
  const r2Mode = gameRoot.dataset.mode;
  const r2QBackDisabled = byId["back"].getAttribute("aria-disabled");

  // Click Back on Round 2 Question -> opens Round 1 Classic in #previous
  byId["back"].click();
  await flush(4);
  const r2QBackOpenedClassic = !prevOverlay.classList.contains("hidden") && byId["previous-review"].textContent.includes("Right on classic round 1");
  const r2QBackClassicPicksText = (byId["previous-review"].querySelector("[data-testid='rv-classify-picks']") || {}).textContent || "";
  byId["previous-done"].click();

  // Answer Round 2 Aspect -> On Round 2 Aspect Result, Back is ENABLED and opens Round 1 Classic!
  nowMs += 1000;
  orientChoices.children[0].click();
  byId["submit"].click();
  await flush(8);
  const r2ResultBackDisabled = byId["back"].getAttribute("aria-disabled");
  byId["back"].click();
  await flush(4);
  const r2ResultBackOpenedR1Classic = !prevOverlay.classList.contains("hidden") && byId["previous-review"].textContent.includes("Right on classic round 1");
  byId["previous-done"].click();

  // Advance to Round 3: Morphology Map (morph_locate)
  nowMs += 1000;
  byId["submit"].click();
  await flush(8);
  const r3Mode = gameRoot.dataset.mode;
  const r3QBackBtn = mixedExtraInner.querySelector("[data-testid='mg-back']");
  const r3QBackDisabled = r3QBackBtn.getAttribute("aria-disabled");
  r3QBackBtn.click();
  await flush(4);
  const r3QBackOpenedOrient = {
    open: !prevOverlay.classList.contains("hidden"),
    text: byId["previous-review"].textContent,
    photoOverlayText: byId["previous-photos"].textContent,
    hasPhotoCell: Boolean(byId["previous-photos"].querySelector(".cell")),
  };
  // Clicking the historical Aspect photo opens lightbox with full taxonomy in #lb-names
  const prevOrientWhole = byId["previous-photos"].querySelector("[data-testid='review-whole-photo']");
  if (prevOrientWhole) prevOrientWhole.click();
  await flush(2);
  r3QBackOpenedOrient.lightboxNames = byId["lb-names"].textContent;
  fireDocKey("keydown", "Escape");
  await flush(1);
  // Simulate click delay / direct lightbox open via report-cog
  byId["previous-done"].click();

  // Submit Round 3 Morphology Map -> On Result, Back opens Round 2 Aspect!
  nowMs += 1000;
  const mMapForm = mixedExtraInner.querySelector("form[data-mg='answer']");
  mMapForm.dispatchEvent({ type: "submit", bubbles: true, target: mMapForm });
  await flush(8);
  const r3ResBackBtn = mixedExtraInner.querySelector("[data-testid='mg-back']");
  const r3ResBackDisabled = r3ResBackBtn.getAttribute("aria-disabled");
  r3ResBackBtn.click();
  await flush(4);
  const r3ResBackOpenedOrient = !prevOverlay.classList.contains("hidden") && byId["previous-review"].textContent.includes("Right on aspect!");
  byId["previous-done"].click();

  // Advance to Round 4: Morphology Picker (morph_pair)
  nowMs += 1000;
  const mMapNextForm = mixedExtraInner.querySelector("form[data-mg='next']");
  mMapNextForm.dispatchEvent({ type: "submit", bubbles: true, target: mMapNextForm });
  await flush(8);
  const r4QBackBtn = mixedExtraInner.querySelector("[data-testid='mg-back']");
  r4QBackBtn.click();
  await flush(4);
  // Drain rAF callbacks scheduled by openPreviousDialogWith
  while (rafQueue.length) rafQueue.shift()();
  const r4QBackOpenedMorphMap = {
    open: mgPrevDlg.open,
    rowId: mgPrevBody.querySelector("[data-testid='mg-result']") ? mgPrevBody.querySelector("[data-testid='mg-result']").getAttribute("data-mg-row-id") : "",
    userPinLeft: mgPrevBody.querySelector(".mg-pin-user") ? mgPrevBody.querySelector(".mg-pin-user").style.left : "",
    communityCount: mgPrevBody.querySelectorAll(".mg-community-pin").length,
    sideHidden: Boolean(mgPrevBody.querySelector(".mg-area-side") && mgPrevBody.querySelector(".mg-area-side").hidden),
  };
  // ArrowLeft inside #mg-previous-dialog must NOT switch to an older round!
  fireDocKey("keydown", "ArrowLeft");
  const r4ArrowLeftStayedOnMorphMap = mgPrevDlg.open && mgPrevBody.querySelector("[data-testid='mg-result']").getAttribute("data-mg-row-id") === "301";
  byId["mg-previous-done"].click();

  // Submit Round 4 Morphology Picker -> Back on Result opens Round 3 Morphology Map!
  nowMs += 1000;
  const mPickForm = mixedExtraInner.querySelector("form[data-mg='answer']");
  mPickForm.dispatchEvent({ type: "submit", bubbles: true, target: mPickForm });
  await flush(8);
  mixedExtraInner.querySelector("[data-testid='mg-back']").click();
  await flush(4);
  const r4ResBackOpenedMorphMap = mgPrevDlg.open && mgPrevBody.querySelector("[data-testid='mg-result']").getAttribute("data-mg-row-id") === "301";
  byId["mg-previous-done"].click();

  // Advance to Round 5: Fact Check
  nowMs += 1000;
  const mPickNextForm = mixedExtraInner.querySelector("form[data-mg='next']");
  mPickNextForm.dispatchEvent({ type: "submit", bubbles: true, target: mPickNextForm });
  await flush(8);
  const r5Mode = gameRoot.dataset.mode;
  mixedExtraInner.querySelector("[data-testid='fg-back']").click();
  await flush(4);
  const r5QBackOpenedMorphPicker = mgPrevDlg.open && mgPrevBody.querySelector("[data-testid='mg-result']").getAttribute("data-mg-row-id") === "302";
  byId["mg-previous-done"].click();

  // Submit Round 5 Fact Check -> Back on Result enabled (via syncBackButton) & opens Round 4 Morphology Picker!
  nowMs += 1000;
  const fForm = mixedExtraInner.querySelector("form[data-fg='answer']");
  fForm.dispatchEvent({ type: "submit", bubbles: true, target: fForm });
  await flush(8);
  const r5ResBackBtn = mixedExtraInner.querySelector("[data-testid='fg-back']");
  const r5ResBackDisabled = r5ResBackBtn.getAttribute("aria-disabled");
  r5ResBackBtn.click();
  await flush(4);
  const r5ResBackOpenedMorphPicker = mgPrevDlg.open && mgPrevBody.querySelector("[data-testid='mg-result']").getAttribute("data-mg-row-id") === "302";
  byId["mg-previous-done"].click();

  // Advance to Round 6: Classic Naming
  nowMs += 1000;
  const fNextForm = mixedExtraInner.querySelector("form[data-fg='next']");
  fNextForm.dispatchEvent({ type: "submit", bubbles: true, target: fNextForm });
  await flush(8);
  const r6Mode = gameRoot.dataset.mode;

  // Back on Round 6 Question opens Round 5 Fact Check in #fg-previous-dialog!
  byId["back"].click();
  await flush(4);
  const r6QBackOpenedFact = fgPrevDlg.open && fgPrevBody.querySelector("[data-testid='fg-result']").getAttribute("data-fg-row-id") === "401";
  // Pressing lone Ctrl closes #fg-previous-dialog cleanly
  fireDocKey("keydown", "Control");
  fireDocKey("keyup", "Control");
  const r6CtrlClosedFact = !fgPrevDlg.open;

  // Answer Round 6 Classic Naming -> Back on Round 6 Result opens Round 5 Fact Check!
  nowMs += 1000;
  byId["pick-subfamily"].value = "Platypodinae";
  byId["pick-subfamily"].dispatchEvent({ type: "change", bubbles: true });
  await flush(6);
  byId["submit"].click();
  await flush(8);
  const r6LiveReviewText = byId["review"].textContent;
  const r6LivePicksText = (byId["review"].querySelector("[data-testid='rv-classify-picks']") || {}).textContent || "";
  const r6ResBackDisabled = byId["back"].getAttribute("aria-disabled");
  byId["back"].click();
  await flush(4);
  const r6ResBackOpenedFact = fgPrevDlg.open && fgPrevBody.querySelector("[data-testid='fg-result']").getAttribute("data-fg-row-id") === "401";
  byId["fg-previous-done"].click();

  console.log(JSON.stringify({
    r1QBackDisabled,
    r1ResultBackDisabled,
    r1LiveReviewText,
    r1LivePicks,
    r2Mode,
    r2QBackDisabled,
    r2QBackOpenedClassic,
    r2QBackClassicPicksText,
    r2ResultBackDisabled,
    r2ResultBackOpenedR1Classic,
    r3Mode,
    r3QBackDisabled,
    r3QBackOpenedOrient,
    r3ResBackDisabled,
    r3ResBackOpenedOrient,
    r4QBackOpenedMorphMap,
    r4ArrowLeftStayedOnMorphMap,
    r4ResBackOpenedMorphMap,
    r5Mode,
    r5QBackOpenedMorphPicker,
    r5ResBackDisabled,
    r5ResBackOpenedMorphPicker,
    r6Mode,
    r6QBackOpenedFact,
    r6CtrlClosedFact,
    r6LiveReviewText,
    r6LivePicksText,
    r6ResBackDisabled,
    r6ResBackOpenedFact,
  }));
})();
"""
        res = _run_node(
            self,
            harness,
            json.dumps({"overlayJs": overlay_js, "morphJs": morph_js, "factJs": fact_js, "playJs": play_js}),
        )
        self.assertEqual(res["r1QBackDisabled"], "true")
        self.assertEqual(res["r1ResultBackDisabled"], "true")
        self.assertIsNotNone(res["r1LivePicks"])
        self.assertIn("Your pick", res["r1LivePicks"]["text"])
        self.assertIn("Subfamily", res["r1LivePicks"]["text"])
        self.assertIn("Scolytinae", res["r1LivePicks"]["text"])
        self.assertIn("Genus", res["r1LivePicks"]["text"])
        self.assertIn("Ips", res["r1LivePicks"]["text"])
        self.assertIn("Species", res["r1LivePicks"]["text"])
        self.assertIn("Ips typographus", res["r1LivePicks"]["text"])
        self.assertEqual(res["r1LivePicks"]["rightTicks"], 3)
        self.assertEqual(res["r1LivePicks"]["wrongTicks"], 1)
        self.assertEqual(res["r1LivePicks"]["links"], 4)
        self.assertEqual(res["r1LivePicks"]["italics"], 2)
        self.assertNotIn("Click image to inspect taxonomy.", res["r1LiveReviewText"])
        self.assertEqual(res["r2Mode"], "orient")
        self.assertEqual(res["r2QBackDisabled"], "false")
        self.assertTrue(res["r2QBackOpenedClassic"])
        self.assertIn("Your pick", res["r2QBackClassicPicksText"])
        self.assertIn("Ips typographus", res["r2QBackClassicPicksText"])
        self.assertEqual(res["r2ResultBackDisabled"], "false")
        self.assertTrue(res["r2ResultBackOpenedR1Classic"])
        self.assertEqual(res["r3Mode"], "morph")
        self.assertEqual(res["r3QBackDisabled"], "false")
        self.assertTrue(res["r3QBackOpenedOrient"]["open"])
        self.assertTrue(res["r3QBackOpenedOrient"]["hasPhotoCell"])
        self.assertIn("Right on aspect!", res["r3QBackOpenedOrient"]["text"])
        self.assertIn("Recorded aspect", res["r3QBackOpenedOrient"]["text"])
        self.assertNotIn("Click image to inspect taxonomy.", res["r3QBackOpenedOrient"]["text"])
        self.assertNotIn("Ips typographus", res["r3QBackOpenedOrient"]["text"])
        self.assertIn("Dorsal", res["r3QBackOpenedOrient"]["photoOverlayText"])
        self.assertIn("Ips typographus", res["r3QBackOpenedOrient"]["lightboxNames"])
        self.assertEqual(res["r3ResBackDisabled"], "false")
        self.assertTrue(res["r3ResBackOpenedOrient"])
        self.assertTrue(res["r4QBackOpenedMorphMap"]["open"])
        self.assertEqual(res["r4QBackOpenedMorphMap"]["rowId"], "301")
        self.assertTrue(res["r4QBackOpenedMorphMap"]["userPinLeft"].endswith("%"))
        self.assertGreaterEqual(res["r4QBackOpenedMorphMap"]["communityCount"], 1)
        self.assertTrue(res["r4QBackOpenedMorphMap"]["sideHidden"])
        self.assertTrue(res["r4ArrowLeftStayedOnMorphMap"])
        self.assertTrue(res["r4ResBackOpenedMorphMap"])
        self.assertEqual(res["r5Mode"], "fact")
        self.assertTrue(res["r5QBackOpenedMorphPicker"])
        self.assertEqual(res["r5ResBackDisabled"], "false")
        self.assertTrue(res["r5ResBackOpenedMorphPicker"])
        self.assertEqual(res["r6Mode"], "classify")
        self.assertTrue(res["r6QBackOpenedFact"])
        self.assertTrue(res["r6CtrlClosedFact"])
        self.assertIn("Your pick", res["r6LivePicksText"])
        self.assertIn("Platypodinae", res["r6LivePicksText"])
        self.assertNotIn("Tribe", res["r6LivePicksText"])
        self.assertIn("Nobody else has named it yet.", res["r6LiveReviewText"])
        self.assertNotIn("Click image to inspect taxonomy.", res["r6LiveReviewText"])
        self.assertEqual(res["r6ResBackDisabled"], "false")
        self.assertTrue(res["r6ResBackOpenedFact"])


class MorphologyMapAndBackRuntimeTests(SimpleTestCase):
    """Node.js VM test verifying Morphology Map live & Back pin ordering, rAF/load re-positioning, and flag sync."""

    def test_show_modal_precedes_pin_positioning_raf_load_and_flag_persistence(self):
        overlay_js = (STATIC_JS / "morph_pin_overlay.js").read_text(encoding="utf-8")
        morph_js = (STATIC_JS / "morph_game.js").read_text(encoding="utf-8")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const payload = JSON.parse(fs.readFileSync(0, "utf8"));

const callOrder = [];
const rafQueue = [];
const docListeners = {};

function makeEl(tag, attrs = {}, parent = null) {
  const listeners = {};
  const attrMap = Object.assign({}, attrs);
  const classes = new Set((attrMap.class || "").split(/\s+/).filter(Boolean));
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: attrMap.id || "",
    children: [],
    parentNode: parent,
    parentElement: parent,
    disabled: Boolean(attrMap.disabled),
    hidden: Boolean(attrMap.hidden),
    open: Boolean(attrMap.open),
    complete: attrMap.complete !== undefined ? Boolean(attrMap.complete) : true,
    src: attrMap.src || "",
    offsetWidth: attrMap.offsetWidth !== undefined ? attrMap.offsetWidth : 0,
    offsetHeight: attrMap.offsetHeight !== undefined ? attrMap.offsetHeight : 0,
    clientWidth: attrMap.clientWidth !== undefined ? attrMap.clientWidth : 0,
    clientHeight: attrMap.clientHeight !== undefined ? attrMap.clientHeight : 0,
    scrollTop: 0,
    style: { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } },
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
      toggle(c, f) { if (f === undefined ? !classes.has(c) : f) classes.add(c); else classes.delete(c); },
    },
    get className() { return Array.from(classes).join(" "); },
    set className(v) { classes.clear(); String(v || "").split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); },
    textContent: attrMap.text || "",
    get firstChild() { return el.children[0] || null; },
    get isConnected() { return true; },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrMap, k) ? String(attrMap[k]) : null; },
    setAttribute(k, v) { attrMap[k] = String(v); if (k === "open") el.open = true; },
    removeAttribute(k) { delete attrMap[k]; if (k === "open") el.open = false; },
    appendChild(c) {
      if (c && c.isFragment) { c.children.forEach((x) => el.appendChild(x)); return c; }
      c.parentNode = el; c.parentElement = el; el.children.push(c); return c;
    },
    removeChild(c) { el.children = el.children.filter((x) => x !== c); return c; },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    contains(other) { let cur = other; while (cur) { if (cur === el) return true; cur = cur.parentNode; } return false; },
    matches(sel) {
      return sel.split(",").some((p) => {
        p = p.trim();
        if (p.startsWith(".")) return classes.has(p.slice(1));
        if (p.startsWith("#")) return el.id === p.slice(1);
        const m = p.match(/^\[([^\]=]+)(?:=['"]?([^\]'"]*)['"]?)?\]$/);
        if (m) {
          const got = el.getAttribute(m[1]);
          return m[2] === undefined ? got !== null : got === m[2];
        }
        return false;
      });
    },
    closest(sel) { let cur = el; while (cur) { if (cur.matches(sel)) return cur; cur = cur.parentNode; } return null; },
    querySelectorAll(sel) {
      const out = [];
      (function walk(n) {
        for (const c of n.children || []) {
          const matched = sel.split(",").some((part) => {
            part = part.trim();
            if (part === "[data-mg-community-pins-json] script") {
              return c.tagName === "SCRIPT" && c.parentNode && c.parentNode.getAttribute("data-mg-community-pins-json") !== null;
            }
            if (part === "[data-roi-x][data-roi-y]") {
              return c.getAttribute("data-roi-x") !== null && c.getAttribute("data-roi-y") !== null;
            }
            return c.matches(part);
          });
          if (matched) out.push(c);
          walk(c);
        }
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    addEventListener(t, fn, opts) { (listeners[t] = listeners[t] || []).push({ fn, once: Boolean(opts && opts.once) }); },
    removeEventListener(t, fn) { listeners[t] = (listeners[t] || []).filter((x) => x.fn !== fn); },
    dispatchEvent(ev) {
      const list = (listeners[ev.type] || []).slice();
      for (const item of list) {
        if (item.once) el.removeEventListener(ev.type, item.fn);
        item.fn.call(el, ev);
      }
    },
    getBoundingClientRect() { return { left: 0, top: 0, width: el.offsetWidth || 400, height: el.offsetHeight || 300 }; },
  };
  if (parent) parent.appendChild(el);
  return el;
}

const root = makeEl("div", { id: "morph-game" });
const card = makeEl("div", { id: "mg-card" }, root);
const prevDlg = makeEl("div", { id: "mg-previous-dialog", class: "mg-previous-page", hidden: true }, root);
let _prevHidden = true;
Object.defineProperty(prevDlg, "hidden", {
  get() { return _prevHidden; },
  set(v) {
    _prevHidden = Boolean(v);
    if (!_prevHidden) {
      callOrder.push("revealPage");
      const canvas = prevBody.querySelector("[data-mg='photo-canvas']");
      if (canvas) { canvas.offsetWidth = 600; canvas.offsetHeight = 450; }
    }
  },
});
const prevBody = makeEl("div", { id: "mg-previous-body" }, prevDlg);
const prevFoot = makeEl("div", { "data-mg-previous-foot": "" }, prevDlg);
const prevDone = makeEl("button", { id: "mg-previous-done", type: "button" }, prevFoot);

function buildLocateResult(container, rowId, startWidth) {
  container.children = [];
  const res = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": rowId }, container);
  const wrap = makeEl("div", { class: "mg-photo-wrap", "data-mg": "photo-wrap", "data-crop-pad": "0.25", "data-needs-pin": "0" }, res);
  const jw = makeEl("div", { "data-mg-community-pins-json": "" }, wrap);
  const sc = makeEl("script", { id: "mg-community-pins" }, jw);
  sc.textContent = JSON.stringify([
    { x: 0.45, y: 0.40, n: 1 },
    { x: 0.46, y: 0.41, n: 1 },
    { x: 0.80, y: 0.80, n: 1 },
  ]);
  const vp = makeEl("div", { class: "mg-photo-viewport" }, wrap);
  const canvas = makeEl("div", { class: "mg-photo-canvas", "data-mg": "photo-canvas", offsetWidth: startWidth, offsetHeight: startWidth ? 450 : 0 }, vp);
  const img = makeEl("img", { class: "mg-photo-img", src: "/crop/p.jpg", "data-mg": "photo-img", complete: true }, canvas);
  const overlay = makeEl("div", { class: "mg-pin-overlay", "data-mg": "pin-overlay" }, canvas);
  makeEl("div", { class: "mg-overlay-layer", "data-mg-layer": "community-pins", hidden: true }, overlay);
  makeEl("span", { class: "mg-pin mg-pin-user", "data-mg": "result-pin", "data-roi-x": "0.5", "data-roi-y": "0.5" }, overlay);
  makeEl("button", { type: "button", "data-mg": "light-toggle" }, wrap);
  makeEl("div", { "data-mg": "light-panel", hidden: true }, wrap);
  const side = makeEl("div", { class: "mg-area-side" }, res);
  const flagBtn = makeEl("button", { type: "button", "data-flag-fact-open": "", "data-flag-row-id": rowId }, side);
  makeEl("span", { "data-flag-fact-label": "", text: "Flag this fact for review" }, flagBtn);
  const foot = makeEl("div", { class: "mg-side-footer" }, res);
  makeEl("form", { "data-mg": "next" }, foot);
  return { res, wrap, canvas, img, overlay, flagBtn };
}

let lastPrevDom = null;
Object.defineProperty(prevBody, "innerHTML", {
  get() { return this._html || ""; },
  set(v) {
    this._html = v;
    if (v && v.startsWith("__LOC:")) lastPrevDom = buildLocateResult(prevBody, v.slice(6), 0);
  },
});

const byId = {
  "morph-game": root,
  "mg-card": card,
  "mg-previous-dialog": prevDlg,
  "mg-previous-body": prevBody,
  "mg-previous-done": prevDone,
};

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Map, URL,
  Date: { now: () => 50000 },
  setTimeout: () => 1,
  clearTimeout: () => {},
  requestAnimationFrame: (fn) => { rafQueue.push(fn); return rafQueue.length; },
  cancelAnimationFrame: () => {},
  location: { href: "http://localhost/game/morphology/locate/", origin: "http://localhost", pathname: "/game/morphology/locate/" },
  matchMedia: () => ({ matches: true }),
  addEventListener: () => {},
  removeEventListener: () => {},
  document: {
    body: { classList: { toggle() {} } },
    getElementById: (id) => byId[id] || null,
    querySelector: () => null,
    createElement: (tag) => makeEl(tag),
    createDocumentFragment: () => ({ isFragment: true, children: [], appendChild(c) { this.children.push(c); } }),
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    dispatchEvent(ev) { (docListeners[ev.type] || []).forEach((fn) => fn(ev)); },
  },
  window: null,
};
sandbox.window = sandbox;

vm.runInNewContext(payload.overlayJs, sandbox);
// Spy on positionOverlayPins to verify it runs STRICTLY AFTER page reveal and re-runs on rAF & load!
const origPos = sandbox.window.MorphPinOverlay.positionOverlayPins;
sandbox.window.MorphPinOverlay.positionOverlayPins = function (container) {
  const canvas = container && container.querySelector ? container.querySelector("[data-mg='photo-canvas']") : null;
  callOrder.push("positionOverlayPins:" + (!prevDlg.hidden ? "open" : "closed") + ":" + (canvas ? canvas.offsetWidth : -1));
  return origPos(container);
};

vm.runInNewContext(payload.morphJs, sandbox);

// 1. Open #mg-previous-dialog with a Morphology Map result
sandbox.window.MorphGameCard.openPrevious("__LOC:501");
const lightTogglePreserved = Boolean(prevBody.querySelector("[data-mg='light-toggle']"));
const lightPanelPreserved = Boolean(prevBody.querySelector("[data-mg='light-panel']"));
const nextFormRemoved = !prevBody.querySelector("[data-mg='next']");
const inlineReturnBtn = prevBody.querySelector("[data-testid='mg-previous-return']");
const inlineReturnMounted = Boolean(inlineReturnBtn && inlineReturnBtn.textContent === "Back to game");
const fallbackFootHidden = Boolean(prevFoot.hidden);

// 2. Drain rAF -> re-runs positionOverlayPins with real dimensions
const rafCountBefore = rafQueue.length;
while (rafQueue.length) rafQueue.shift()();

// 3. Fire one-shot load event on [data-mg='photo-img'] -> re-runs positionOverlayPins
const countBeforeLoad = callOrder.length;
lastPrevDom.img.dispatchEvent({ type: "load" });
const ranOnLoad = callOrder.length > countBeforeLoad;

// 4. Flag fact inside #mg-previous-dialog -> syncs immediately AND persists on reopen!
const liveDom = buildLocateResult(card, "501", 0);
sandbox.window.MorphPinOverlay.positionOverlayPins(card);
// Cached image on live card with initial offsetWidth === 0 -> rAF re-measures once canvas gets layout width
liveDom.canvas.offsetWidth = 600;
liveDom.canvas.offsetHeight = 450;
while (rafQueue.length) rafQueue.shift()();
const liveClusterCount = card.querySelectorAll(".mg-community-pin").length;

sandbox.document.dispatchEvent({ type: "flagfact:submitted", detail: { rowId: "501" } });
const prevFlagDisabledAfterEvent = prevBody.querySelector("[data-flag-fact-open]").disabled;
const prevFlagLabelAfterEvent = prevBody.querySelector("[data-flag-fact-label]").textContent;
const liveFlagDisabledAfterEvent = card.querySelector("[data-flag-fact-open]").disabled;

// Close and reopen -> still flagged!
sandbox.window.MorphGameCard.closePrevious();
sandbox.window.MorphGameCard.openPrevious("__LOC:501");
const prevFlagDisabledOnReopen = prevBody.querySelector("[data-flag-fact-open]").disabled;
const prevFlagLabelOnReopen = prevBody.querySelector("[data-flag-fact-label]").textContent;

console.log(JSON.stringify({
  callOrder,
  lightTogglePreserved,
  lightPanelPreserved,
  nextFormRemoved,
  inlineReturnMounted,
  fallbackFootHidden,
  rafCountBefore,
  ranOnLoad,
  liveClusterCount,
  prevFlagDisabledAfterEvent,
  prevFlagLabelAfterEvent,
  liveFlagDisabledAfterEvent,
  prevFlagDisabledOnReopen,
  prevFlagLabelOnReopen,
}));
"""
        res = _run_node(
            self,
            harness,
            json.dumps({"overlayJs": overlay_js, "morphJs": morph_js}),
        )
        # Revealing the full-viewport Previous round page MUST happen strictly BEFORE the first positionOverlayPins call
        self.assertEqual(res["callOrder"][0], "revealPage")
        self.assertEqual(res["callOrder"][1], "positionOverlayPins:open:600")
        self.assertGreaterEqual(res["rafCountBefore"], 1)
        self.assertTrue(res["ranOnLoad"])
        self.assertTrue(res["lightTogglePreserved"])
        self.assertTrue(res["lightPanelPreserved"])
        self.assertTrue(res["nextFormRemoved"])
        self.assertTrue(res["inlineReturnMounted"])
        self.assertTrue(res["fallbackFootHidden"])
        self.assertGreaterEqual(res["liveClusterCount"], 1)
        self.assertTrue(res["prevFlagDisabledAfterEvent"])
        self.assertEqual(res["prevFlagLabelAfterEvent"], "Flagged for review")
        self.assertTrue(res["liveFlagDisabledAfterEvent"])
        self.assertTrue(res["prevFlagDisabledOnReopen"])
        self.assertEqual(res["prevFlagLabelOnReopen"], "Flagged for review")


class FactCheckBackRuntimeTests(SimpleTestCase):
    """Node.js VM test verifying Fact Check standalone & embedded Back + flag persistence."""

    def test_fact_check_standalone_and_embedded_single_previous_and_flag_persistence(self):
        fact_js = (STATIC_JS / "fact_game.js").read_text(encoding="utf-8")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const factJs = fs.readFileSync(0, "utf8");
const docListeners = {};

function makeEl(tag, attrs = {}, parent = null) {
  const listeners = {};
  const attrMap = Object.assign({}, attrs);
  const classes = new Set((attrMap.class || "").split(/\s+/).filter(Boolean));
  const el = {
    tagName: tag.toUpperCase(),
    id: attrMap.id || "",
    children: [],
    parentNode: parent,
    parentElement: parent,
    disabled: Boolean(attrMap.disabled),
    hidden: Boolean(attrMap.hidden),
    open: Boolean(attrMap.open),
    name: attrMap.name || "",
    type: attrMap.type || "",
    value: attrMap.value || "",
    action: attrMap.action || "",
    checked: Boolean(attrMap.checked),
    scrollTop: 0,
    style: {},
    textContent: attrMap.text || "",
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
      toggle(c, f) { if (f === undefined ? !classes.has(c) : f) classes.add(c); else classes.delete(c); },
    },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrMap, k) ? String(attrMap[k]) : null; },
    setAttribute(k, v) { attrMap[k] = String(v); if (k === "open") el.open = true; },
    removeAttribute(k) { delete attrMap[k]; if (k === "open") el.open = false; },
    get firstChild() { return el.children[0] || null; },
    appendChild(c) { c.parentNode = el; c.parentElement = el; el.children.push(c); return c; },
    removeChild(c) { el.children = el.children.filter((x) => x !== c); return c; },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    matches(sel) {
      return sel.split(",").some((p) => {
        p = p.trim();
        if (!p) return false;
        let rest = p;
        if (rest.includes(":checked")) {
          if (!el.checked) return false;
          rest = rest.replace(/:checked/g, "");
        }
        if (rest.includes(":disabled")) {
          if (!el.disabled) return false;
          rest = rest.replace(/:disabled/g, "");
        }
        const tagM = rest.match(/^([a-zA-Z0-9_-]+)/);
        if (tagM && !rest.startsWith(".") && !rest.startsWith("[")) {
          if (el.tagName !== tagM[1].toUpperCase()) return false;
          rest = rest.slice(tagM[1].length);
        }
        const attrRe = /\[([^\]=]+)(?:=['"]?([^\]'"]*)['"]?)?\]/g;
        let am;
        while ((am = attrRe.exec(rest)) !== null) {
          const got = el.getAttribute(am[1].trim());
          if (am[2] === undefined ? got === null : got !== am[2]) return false;
        }
        rest = rest.replace(attrRe, "");
        const clsM = rest.match(/\.[a-zA-Z0-9_-]+/g) || [];
        for (const cm of clsM) {
          if (!classes.has(cm.slice(1))) return false;
        }
        return true;
      });
    },
    closest(sel) { let cur = el; while (cur) { if (cur.matches(sel)) return cur; cur = cur.parentNode; } return null; },
    querySelectorAll(sel) {
      const out = [];
      (function walk(n) {
        for (const c of n.children || []) {
          if (c.matches(sel)) out.push(c);
          walk(c);
        }
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || el;
      if (!ev.preventDefault) ev.preventDefault = () => {};
      let cur = el;
      while (cur) {
        (cur._listeners[ev.type] || []).forEach((fn) => fn.call(cur, ev));
        if (!ev.bubbles) break;
        cur = cur.parentNode;
      }
    },
    _listeners: listeners,
    click() { el.dispatchEvent({ type: "click", bubbles: true, target: el, preventDefault() {} }); },
    focus() {},
    getBoundingClientRect() { return { top: 10, bottom: 100 }; },
  };
  if (tag === "dialog") {
    el.showModal = () => { el.open = true; };
    el.close = () => { el.open = false; };
  }
  if (parent) parent.appendChild(el);
  return el;
}

const root = makeEl("div", { id: "fact-game", "data-next": "/game/source/next/" });
const stage = makeEl("div", { id: "fg-stage" }, root);
const card = makeEl("div", { id: "fg-card", "data-fg-preloaded": "1" }, stage);
const backBtn = makeEl("button", { id: "fg-back-btn", disabled: true }, root);
const prevDlg = makeEl("div", { id: "fg-previous-dialog", class: "fg-previous-page", hidden: true }, root);
prevDlg.hidden = true;
const prevBody = makeEl("div", { id: "fg-previous-body" }, prevDlg);
const prevClose = makeEl("button", { id: "fg-previous-close" }, prevDlg);
const prevFoot = makeEl("div", { "data-fg-previous-foot": "" }, prevDlg);
const prevDone = makeEl("button", { id: "fg-previous-done" }, prevFoot);
const stateForm = makeEl("form", { id: "fg-state-form", action: "/game/source/next/" }, root);
makeEl("input", { name: "csrfmiddlewaretoken", value: "tok" }, stateForm);

function mountMock(el, html) {
  el.children = [];
  if (html && html.startsWith("__Q:")) {
    const rid = html.slice(4);
    const form = makeEl("form", { class: "fg-card", "data-fg": "answer", action: "/game/source/answer/" }, el);
    makeEl("input", { name: "id", value: rid }, form);
    const r = makeEl("input", { type: "radio", name: "pick", value: "opt:0", checked: true }, form);
    r.checked = true;
    makeEl("button", { type: "button", "data-fg": "back", "data-testid": "fg-back", "aria-disabled": "true" }, form);
    makeEl("button", { type: "submit", "data-testid": "fg-answer" }, form);
  } else if (html && html.startsWith("__R:")) {
    const rid = html.slice(4);
    const res = makeEl("div", { class: "fg-card", "data-testid": "fg-result", "data-fg-row-id": rid }, el);
    const fb = makeEl("button", { type: "button", "data-flag-fact-open": "", "data-flag-row-id": rid }, res);
    makeEl("span", { "data-flag-fact-label": "", text: "Flag this fact for review" }, fb);
    const foot = makeEl("div", { class: "fg-side-footer" }, res);
    const nf = makeEl("form", { "data-fg": "next", action: "/game/source/next/" }, foot);
    makeEl("button", { type: "button", "data-fg": "back", "data-testid": "fg-back", "aria-disabled": "true" }, nf);
    makeEl("button", { type: "submit", "data-testid": "fg-next" }, nf);
  }
}

[card, prevBody].forEach((target) => {
  Object.defineProperty(target, "innerHTML", {
    get() { return this._html || ""; },
    set(v) { this._html = v; mountMock(this, v); },
  });
});
card.innerHTML = "__Q:1";

const byId = {
  "fact-game": root,
  "fg-stage": stage,
  "fg-card": card,
  "fg-back-btn": backBtn,
  "fg-previous-dialog": prevDlg,
  "fg-previous-body": prevBody,
  "fg-previous-close": prevClose,
  "fg-previous-done": prevDone,
  "fg-state-form": stateForm,
};

let nextQNum = 1;
class FakeFormData {
  constructor(form) {
    this.m = new Map();
    if (form && form.querySelectorAll) {
      form.querySelectorAll("input").forEach((i) => { if (i.name) this.m.set(i.name, i.value); });
    }
  }
  set(k, v) { this.m.set(k, String(v)); }
  get(k) { return this.m.get(k); }
}

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object,
  Date: { now: () => 50000 },
  performance: { now: () => 50000 },
  setTimeout: () => 1,
  clearTimeout: () => {},
  FormData: FakeFormData,
  Event: class { constructor(t) { this.type = t; } },
  matchMedia: () => ({ matches: true }),
  addEventListener: () => {},
  fetch(url, opts) {
    if (url.includes("/answer/")) {
      const rid = opts.body.get("id");
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ card: "__R:" + rid }) });
    }
    nextQNum += 1;
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ card: "__Q:" + nextQNum }) });
  },
  document: {
    createElement: (tag) => makeEl(tag),
    getElementById: (id) => byId[id] || null,
    querySelector: () => null,
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    dispatchEvent(ev) { (docListeners[ev.type] || []).forEach((fn) => fn(ev)); },
  },
  window: null,
};
sandbox.window = sandbox;

vm.runInNewContext(factJs, sandbox);

function flush() {
  return new Promise((r) => setImmediate(r)).then(() => new Promise((r) => setImmediate(r)));
}

(async () => {
  // Answer Round 1 -> on Result 1, Back is disabled
  card.querySelector("form[data-fg='answer']").dispatchEvent({ type: "submit", bubbles: true });
  await flush();
  const r1ResBackDisabled = card.querySelector("[data-testid='fg-back']").getAttribute("aria-disabled") === "true";

  // Advance to Round 2 Question -> Back enabled, opens Round 1
  card.querySelector("form[data-fg='next']").dispatchEvent({ type: "submit", bubbles: true });
  await flush();
  const r2QBackEnabled = card.querySelector("[data-testid='fg-back']").getAttribute("aria-disabled") === "false";
  card.querySelector("[data-testid='fg-back']").click();
  const r2QPrevRow = !prevDlg.hidden ? prevBody.querySelector("[data-testid='fg-result']").getAttribute("data-fg-row-id") : "";
  const r2QInlineReturn = prevBody.querySelector("[data-testid='fg-previous-return']");
  const r2QInlineReturnMounted = Boolean(r2QInlineReturn && r2QInlineReturn.textContent === "Back to game" && prevFoot.hidden);
  // Flag row 1 while open in #fg-previous-dialog
  sandbox.document.dispatchEvent({ type: "flagfact:submitted", detail: { rowId: "1" } });
  const r1FlaggedInPrev = prevBody.querySelector("[data-flag-fact-open]").disabled
    && prevBody.querySelector("[data-flag-fact-label]").textContent === "Flagged for review";
  r2QInlineReturn.click();
  const r2QClosedByInlineReturn = Boolean(prevDlg.hidden);

  // Answer Round 2 -> on Result 2, Back enabled, opens Round 1 (and still flagged!)
  card.querySelector("form[data-fg='answer']").dispatchEvent({ type: "submit", bubbles: true });
  await flush();
  card.querySelector("[data-testid='fg-back']").click();
  const r2ResPrevRow = !prevDlg.hidden ? prevBody.querySelector("[data-testid='fg-result']").getAttribute("data-fg-row-id") : "";
  const r1StillFlaggedOnReopen = prevBody.querySelector("[data-flag-fact-open]").disabled;
  // Escape closes inline #fg-previous-dialog cleanly
  (docListeners.keydown || []).forEach((fn) => fn({ key: "Escape", target: root, repeat: false, preventDefault() {} }));
  const r2ResClosedByEscape = Boolean(prevDlg.hidden);

  // Advance to Round 3 Question & Answer Round 3 -> on Result 3, Back opens Round 2 (never Round 1!)
  card.querySelector("form[data-fg='next']").dispatchEvent({ type: "submit", bubbles: true });
  await flush();
  card.querySelector("form[data-fg='answer']").dispatchEvent({ type: "submit", bubbles: true });
  await flush();
  card.querySelector("[data-testid='fg-back']").click();
  const r3ResPrevRow = !prevDlg.hidden ? prevBody.querySelector("[data-testid='fg-result']").getAttribute("data-fg-row-id") : "";
  // ArrowLeft does NOT page back to Round 1
  (docListeners.keydown || []).forEach((fn) => fn({ key: "ArrowLeft", target: root, repeat: false, preventDefault() {} }));
  const r3ResAfterArrowLeft = prevBody.querySelector("[data-testid='fg-result']").getAttribute("data-fg-row-id");
  prevDone.click();

  console.log(JSON.stringify({
    r1ResBackDisabled,
    r2QBackEnabled,
    r2QPrevRow,
    r2QInlineReturnMounted,
    r2QClosedByInlineReturn,
    r1FlaggedInPrev,
    r2ResPrevRow,
    r1StillFlaggedOnReopen,
    r2ResClosedByEscape,
    r3ResPrevRow,
    r3ResAfterArrowLeft,
  }));
})();
"""
        res = _run_node(self, harness, fact_js)
        self.assertTrue(res["r1ResBackDisabled"])
        self.assertTrue(res["r2QBackEnabled"])
        self.assertEqual(res["r2QPrevRow"], "1")
        self.assertTrue(res["r2QInlineReturnMounted"])
        self.assertTrue(res["r2QClosedByInlineReturn"])
        self.assertTrue(res["r1FlaggedInPrev"])
        self.assertEqual(res["r2ResPrevRow"], "1")
        self.assertTrue(res["r1StillFlaggedOnReopen"])
        self.assertTrue(res["r2ResClosedByEscape"])
        self.assertEqual(res["r3ResPrevRow"], "2")
        self.assertEqual(res["r3ResAfterArrowLeft"], "2")


class AspectBackRuntimeTests(SimpleTestCase):
    """Node.js VM test verifying standalone Aspect (#og-review) single-previous behavior & Back to game button."""

    def test_aspect_standalone_inline_review_single_previous_back_to_game_and_tools(self):
        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const ogJs = fs.readFileSync(0, "utf8");
const docListeners = {};

function makeEl(tag, attrs = {}, parent = null) {
  const listeners = {};
  const attrMap = Object.assign({}, attrs);
  const classes = new Set((attrMap.class || "").split(/\s+/).filter(Boolean));
  const dataset = {};
  Object.keys(attrMap).forEach((k) => {
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      dataset[camel] = String(attrMap[k]);
    }
  });
  const el = {
    tagName: tag.toUpperCase(),
    id: attrMap.id || "",
    children: [],
    parentNode: parent,
    parentElement: parent,
    dataset,
    disabled: Boolean(attrMap.disabled),
    hidden: Boolean(attrMap.hidden),
    open: Boolean(attrMap.open),
    src: attrMap.src || "",
    value: attrMap.value || "",
    style: { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } },
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      contains(c) { return classes.has(c); },
      toggle(c, f) { if (f === undefined ? !classes.has(c) : f) classes.add(c); else classes.delete(c); },
      [Symbol.iterator]() { return classes.values(); },
    },
    get className() { return Array.from(classes).join(" "); },
    set className(v) { classes.clear(); String(v || "").split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); },
    get textContent() {
      if (el._text !== undefined) return el._text;
      return el.children.map((c) => c.textContent).join("");
    },
    set textContent(v) { el._text = String(v); el.children = []; },
    get firstChild() { return el.children[0] || null; },
    get isConnected() { return true; },
    getAttribute(k) {
      if (k === "id") return el.id || null;
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        if (camel in el.dataset) return String(el.dataset[camel]);
      }
      return Object.prototype.hasOwnProperty.call(attrMap, k) ? String(attrMap[k]) : null;
    },
    setAttribute(k, v) {
      attrMap[k] = String(v);
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        el.dataset[camel] = String(v);
      }
    },
    removeAttribute(k) { delete attrMap[k]; },
    appendChild(c) { if (!c) return c; el._text = undefined; c.parentNode = el; c.parentElement = el; el.children.push(c); return c; },
    insertBefore(c, ref) {
      if (!c) return c;
      el._text = undefined;
      c.parentNode = el; c.parentElement = el;
      const idx = ref ? el.children.indexOf(ref) : -1;
      if (idx === -1) el.children.push(c);
      else el.children.splice(idx, 0, c);
      return c;
    },
    removeChild(c) { el.children = el.children.filter((x) => x !== c); if (c) { c.parentNode = null; c.parentElement = null; } return c; },
    append(...items) { items.forEach((c) => { if (c) el.appendChild(c); }); },
    prepend(...items) { items.reverse().forEach((c) => { if (!c) return; el._text = undefined; c.parentNode = el; c.parentElement = el; el.children.unshift(c); }); },
    after(c) {
      if (!el.parentNode || !c) return;
      const idx = el.parentNode.children.indexOf(el);
      c.parentNode = el.parentNode; c.parentElement = el.parentNode;
      el.parentNode.children.splice(idx + 1, 0, c);
    },
    replaceWith(c) {
      if (!el.parentNode || !c) return;
      const idx = el.parentNode.children.indexOf(el);
      c.parentNode = el.parentNode; c.parentElement = el.parentNode;
      el.parentNode.children.splice(idx, 1, c);
    },
    remove() { if (el.parentNode) el.parentNode.children = el.parentNode.children.filter((x) => x !== el); },
    matches(sel) {
      return sel.split(",").some((p) => {
        p = p.trim();
        if (p.startsWith(".")) return classes.has(p.slice(1));
        if (p.startsWith("#")) return el.id === p.slice(1);
        const m = p.match(/^\[([^\]=]+)(?:=['"]?([^\]'"]*)['"]?)?\]$/);
        if (m) {
          const got = el.getAttribute(m[1]);
          return m[2] === undefined ? got !== null : got === m[2];
        }
        return false;
      });
    },
    closest(sel) { let cur = el; while (cur) { if (cur.matches(sel)) return cur; cur = cur.parentNode; } return null; },
    querySelectorAll(sel) {
      const out = [];
      (function walk(n) {
        for (const c of n.children || []) {
          if (c.matches(sel)) out.push(c);
          walk(c);
        }
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || el;
      if (!ev.preventDefault) ev.preventDefault = () => {};
      let cur = el;
      while (cur) {
        (cur._listeners[ev.type] || []).forEach((fn) => fn.call(cur, ev));
        if (!ev.bubbles) break;
        cur = cur.parentNode;
      }
    },
    _listeners: listeners,
    click() { el.dispatchEvent({ type: "click", bubbles: true, target: el, preventDefault() {} }); },
    focus() {},
    scrollIntoView() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 300 }; },
  };
  if (tag === "dialog") {
    el.showModal = () => { el.open = true; };
    el.close = () => { el.open = false; };
  }
  if (parent) parent.appendChild(el);
  return el;
}

const shell = makeEl("div", {
  id: "og-shell",
  "data-next-url": "/game/orientation/next/",
  "data-answer-url": "/game/orientation/answer/",
  "data-report-url": "/game/orientation/report-image/",
  "data-home-url": "/game/",
});
const card = makeEl("div", { id: "og-card" }, shell);
const reviewEl = makeEl("div", { id: "og-review", hidden: true }, shell);
const lbDlg = makeEl("dialog", { id: "og-lightbox" }, shell);
const lbImg = makeEl("img", { id: "og-lightbox-img" }, lbDlg);

function buildOgDom(container, html) {
  container.children = [];
  if (!html) return;
  if (html.startsWith("__OG_Q:")) {
    const rid = html.slice(7);
    const st = makeEl("div", { class: "og-stage", "data-og-phase": "question", "data-row-id": rid, "data-crop-small": "/c/s" + rid, "data-crop-large": "/c/l" + rid }, container);
    const frame = makeEl("div", { "data-og-frame": "" }, st);
    makeEl("img", { "data-og-img": "", src: "/c/s" + rid, "data-src-large": "/c/l" + rid }, frame);
    makeEl("button", { "data-og-expand": "" }, st);
    makeEl("button", { "data-og-flag-open": "" }, st);
    makeEl("button", { "data-og-light-toggle": "" }, st);
    makeEl("div", { id: "og-light-panel", "data-og-light-panel": "", hidden: true }, st);
    const form = makeEl("form", { class: "og-panel", "data-og-form": "answer" }, st);
    const choices = makeEl("div", { class: "og-choices" }, form);
    makeEl("button", { class: "og-choice-btn", "data-choice": "dorsal", "data-shortcut": "1" }, choices);
    const foot = makeEl("div", { class: "og-panel-foot" }, form);
    makeEl("button", { type: "button", "data-choice": "skip" }, foot);
    makeEl("button", { type: "button", "data-og-back": "", disabled: true, "aria-disabled": "true" }, foot);
    makeEl("button", { type: "submit", "data-testid": "og-submit", disabled: true }, foot);
  } else if (html.startsWith("__OG_R:")) {
    const rid = html.slice(7);
    const st = makeEl("div", { class: "og-stage", "data-og-phase": "result", "data-row-id": rid, "data-crop-small": "/c/s" + rid, "data-crop-large": "/c/l" + rid }, container);
    const frame = makeEl("div", { "data-og-frame": "" }, st);
    makeEl("img", { "data-og-img": "", src: "/c/s" + rid, "data-src-large": "/c/l" + rid }, frame);
    makeEl("button", { "data-og-expand": "" }, st);
    makeEl("button", { "data-og-flag-open": "" }, st);
    makeEl("button", { "data-og-light-toggle": "" }, st);
    makeEl("div", { id: "og-light-panel", "data-og-light-panel": "", hidden: true }, st);
    const panel = makeEl("div", { class: "og-panel" }, st);
    const foot = makeEl("div", { class: "og-panel-foot" }, panel);
    makeEl("button", { type: "button", "data-og-back": "", disabled: true, "aria-disabled": "true" }, foot);
    makeEl("button", { type: "button", "data-og-next": "" }, foot);
  }
}
[card, reviewEl].forEach((c) => {
  Object.defineProperty(c, "innerHTML", {
    get() { return this._html || ""; },
    set(v) { this._html = v; buildOgDom(this, v); },
  });
});
card.innerHTML = "__OG_Q:11";

const byId = {
  "og-shell": shell,
  "og-card": card,
  "og-review": reviewEl,
  "og-lightbox": lbDlg,
  "og-lightbox-img": lbImg,
};

let nextId = 11;
const flaggedPayloads = [];
let nowMs = 50000;

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set,
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  matchMedia: () => ({ matches: true }),
  addEventListener: () => {},
  getComputedStyle: () => ({ gridTemplateColumns: "1fr 1fr" }),
  Image: class { set src(v) {} },
  FlagRoiModal: {
    open(cfg) { flaggedPayloads.push(cfg.payload); cfg.onSuccess({ ok: true }); },
  },
  fetch(url, opts) {
    const body = JSON.parse(opts.body || "{}");
    if (url.includes("/answer/")) {
      if (body.choice === "skip") {
        nextId += 1;
        return Promise.resolve({
          ok: true, status: 200,
          json: () => Promise.resolve({
            skipped: true,
            skipped_card: "__OG_R:" + body.id,
            result: { id: Number(body.id), verdict: "skip" },
            card: "__OG_Q:" + nextId,
          }),
        });
      }
      return Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({
          skipped: false,
          result: { id: Number(body.id), verdict: "right", points: 2 },
          card: "__OG_R:" + body.id,
        }),
      });
    }
    nextId += 1;
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ card: "__OG_Q:" + nextId }) });
  },
  document: {
    cookie: "",
    getElementById: (id) => byId[id] || null,
    querySelector: (sel) => {
      if (sel === 'meta[name="csrf-token"]') return { content: "tok" };
      if (sel === "dialog[open]") return lbDlg.open ? lbDlg : null;
      return null;
    },
    createElement: (t) => makeEl(t),
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
  },
  window: null,
};
sandbox.window = sandbox;

vm.runInNewContext(ogJs, sandbox);

function flush() {
  return new Promise((r) => setImmediate(r)).then(() => new Promise((r) => setImmediate(r)));
}
function fireKey(type, key) {
  (docListeners[type] || []).forEach((fn) => fn({ key, repeat: false, target: shell, preventDefault() {} }));
}

(async () => {
  // Answer Round 11 -> Result 11 Back disabled
  card.querySelector("[data-choice='dorsal']").click();
  card.querySelector("[data-og-form='answer']").dispatchEvent({ type: "submit", bubbles: true });
  await flush();
  const r11ResBackDisabled = card.querySelector("[data-og-back]").disabled;

  // Next -> Question 12 -> Back enabled, opens Row 11 in #og-review with "Back to game" and NO prev/next/pos!
  nowMs += 1000;
  card.querySelector("[data-og-next]").click();
  await flush();
  card.querySelector("[data-og-back]").click();
  const rev11 = {
    hidden: reviewEl.hidden,
    rowId: reviewEl.querySelector(".og-stage").dataset.rowId,
    returnText: reviewEl.querySelector("[data-testid='og-review-return']").textContent,
    hasPrev: Boolean(reviewEl.querySelector("[data-testid='og-review-prev']")),
    hasNext: Boolean(reviewEl.querySelector("[data-testid='og-review-next']")),
    hasPos: Boolean(reviewEl.querySelector("[data-testid='og-review-pos']")),
    hasNav: Boolean(reviewEl.querySelector("[data-testid='og-review-nav']")),
  };
  // Expand, Lighting, and Flag inside #og-review all work cleanly
  reviewEl.querySelector("[data-og-expand]").click();
  const lbOpenedInReview = lbDlg.open && lbImg.src === "/c/l11";
  lbDlg.close();
  reviewEl.querySelector("[data-og-light-toggle]").click();
  const lightOpenedInReview = !reviewEl.querySelector("[data-og-light-panel]").hidden;
  reviewEl.querySelector("[data-og-flag-open]").click();
  const flagNoteShown = Boolean(reviewEl.querySelector("[data-testid='og-flagged-note']"));
  // Clicking "Back to game" returns to Question 12
  reviewEl.querySelector("[data-testid='og-review-return']").click();
  const returnedToQ12 = reviewEl.hidden && !card.hidden && card.querySelector(".og-stage").dataset.rowId === "12";

  // Skip Question 12 -> skips are excluded from Previous history, so Question 13 Back opens answered Row 11!
  nowMs += 1000;
  card.querySelector("[data-choice='skip']").click();
  await flush();
  card.querySelector("[data-og-back]").click();
  const rev12RowId = reviewEl.querySelector(".og-stage").dataset.rowId;
  // ArrowLeft does NOT page history; Backspace exits back to game!
  fireKey("keydown", "ArrowLeft");
  const rev12AfterArrowLeft = reviewEl.querySelector(".og-stage").dataset.rowId;
  fireKey("keydown", "Backspace");
  const bExitedReview = reviewEl.hidden && !card.hidden;

  // Answer Question 13 -> on Result 13, Back opens last answered Row 11 (never skipped Row 12!)
  nowMs += 1000;
  card.querySelector("[data-choice='dorsal']").click();
  card.querySelector("[data-og-form='answer']").dispatchEvent({ type: "submit", bubbles: true });
  await flush();
  const r13ResBackDisabled = card.querySelector("[data-og-back]").disabled;
  card.querySelector("[data-og-back]").click();
  const r13ResBackRowId = reviewEl.querySelector(".og-stage").dataset.rowId;
  reviewEl.querySelector("[data-testid='og-review-return']").click();

  console.log(JSON.stringify({
    r11ResBackDisabled,
    rev11,
    lbOpenedInReview,
    lightOpenedInReview,
    flagNoteShown,
    flaggedPayloads,
    returnedToQ12,
    rev12RowId,
    rev12AfterArrowLeft,
    bExitedReview,
    r13ResBackDisabled,
    r13ResBackRowId,
  }));
})();
"""
        res = _run_node(self, harness, og_js)
        self.assertTrue(res["r11ResBackDisabled"])
        self.assertFalse(res["rev11"]["hidden"])
        self.assertEqual(res["rev11"]["rowId"], "11")
        self.assertEqual(res["rev11"]["returnText"], "Back to game")
        self.assertFalse(res["rev11"]["hasPrev"])
        self.assertFalse(res["rev11"]["hasNext"])
        self.assertFalse(res["rev11"]["hasPos"])
        self.assertFalse(res["rev11"]["hasNav"])
        self.assertTrue(res["lbOpenedInReview"])
        self.assertTrue(res["lightOpenedInReview"])
        self.assertTrue(res["flagNoteShown"])
        self.assertEqual(res["flaggedPayloads"], [{"id": "11"}])
        self.assertTrue(res["returnedToQ12"])
        self.assertEqual(res["rev12RowId"], "11")
        self.assertEqual(res["rev12AfterArrowLeft"], "11")
        self.assertTrue(res["bExitedReview"])
        self.assertFalse(res["r13ResBackDisabled"])
        self.assertEqual(res["r13ResBackRowId"], "11")
