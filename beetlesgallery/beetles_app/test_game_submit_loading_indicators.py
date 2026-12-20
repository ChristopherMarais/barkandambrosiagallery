"""
Tests for Submit, Skip, and Next loading indicators across all 4 game frontends:
1. Classic + Mixed / All-modes host + Mixed Aspect (`game_play.html`)
2. Morphology Map & Morphology Picker (`morph_game.js` + `morph_game.css`, embedded and standalone)
3. Fact Check (`fact_game.js` + `fact_game.css`, embedded and standalone)
4. Standalone Aspect (`orient_game.js` + `orient_game.css`)

Includes both static Django template/CSS guards and live Node.js DOM runtime tests
verifying button spinners, `aria-busy`, double-click guards, deferred `onNext()`
transitions, and balanced `beginTabLoading()` / `endTabLoading()` calls.
"""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from django.conf import settings
from django.test import SimpleTestCase

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates" / "beetles"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"
STATIC_CSS = REPO_ROOT / "beetlesgallery" / "static" / "css"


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
        raise AssertionError(f"Node harness failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip())


# Shared minimal DOM engine injected into Node harnesses for real script execution.
_MINI_DOM_JS = r"""
function makeClassList(el) {
  const set = new Set();
  return {
    add(...cls) { cls.forEach((c) => { if (c) String(c).split(/\s+/).filter(Boolean).forEach((x) => set.add(x)); }); },
    remove(...cls) { cls.forEach((c) => { if (c) String(c).split(/\s+/).filter(Boolean).forEach((x) => set.delete(x)); }); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains(c) { return set.has(c); },
    [Symbol.iterator]() { return set.values(); },
    toString() { return Array.from(set).join(" "); },
  };
}

function makeEl(tag, attrs, parent) {
  const el = {
    tagName: String(tag || "DIV").toUpperCase(),
    attrs: {},
    children: [],
    parentNode: parent || null,
    parentElement: parent || null,
    style: {
      setProperty(k, v) { this[k] = v; },
      removeProperty(k) { delete this[k]; },
    },
    dataset: {},
    _listeners: {},
    _text: "",
    _html: "",
    disabled: false,
    hidden: false,
    checked: false,
    value: "",
    name: "",
    type: "",
    action: "",
    form: null,
    open: false,
    scrollTop: 0,
    isConnected: true,
    get id() { return this.attrs.id || ""; },
    set id(v) { this.attrs.id = String(v); },
    get className() { return this.classList.toString(); },
    set className(v) {
      this.classList = makeClassList(this);
      this.classList.add(String(v || ""));
    },
    get firstChild() { return this.children[0] || null; },
    get textContent() {
      if (this.children.length) {
        return this._text + this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join("");
      }
      return this._text;
    },
    set textContent(v) {
      this._text = String(v == null ? "" : v);
      this.children = [];
    },
    get innerHTML() { return this._html; },
    set innerHTML(v) {
      this._html = String(v == null ? "" : v);
      this.children = [];
      this._text = "";
    },
    getAttribute(k) {
      if (k === "class") return this.className;
      if (k === "action" && this.action) return this.action;
      if (k === "name" && this.name) return this.name;
      if (k === "type" && this.type) return this.type;
      return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
    },
    setAttribute(k, v) {
      const sv = String(v);
      this.attrs[k] = sv;
      if (k === "class") this.className = sv;
      if (k === "name") this.name = sv;
      if (k === "type") this.type = sv;
      if (k === "action") this.action = sv;
      if (k === "value") this.value = sv;
      if (k === "disabled") this.disabled = true;
      if (k === "hidden") this.hidden = true;
      if (k.startsWith("data-")) {
        const dk = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[dk] = sv;
      }
    },
    removeAttribute(k) {
      delete this.attrs[k];
      if (k === "disabled") this.disabled = false;
      if (k === "hidden") this.hidden = false;
    },
    hasAttribute(k) {
      return Object.prototype.hasOwnProperty.call(this.attrs, k);
    },
    addEventListener(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
    },
    removeEventListener(type, fn) {
      this._listeners[type] = (this._listeners[type] || []).filter((f) => f !== fn);
    },
    dispatchEvent(ev) {
      ev.target = ev.target || this;
      if (typeof ev.preventDefault !== "function") {
        ev.defaultPrevented = false;
        ev.preventDefault = function () { this.defaultPrevented = true; };
      }
      if (typeof ev.stopPropagation !== "function") {
        ev.stopPropagation = function () {};
      }
      let cur = this;
      while (cur) {
        const list = (cur._listeners && cur._listeners[ev.type]) || [];
        list.slice().forEach((fn) => fn(ev));
        if (!ev.bubbles) break;
        cur = cur.parentNode;
      }
      return !ev.defaultPrevented;
    },
    click() {
      return this.dispatchEvent({ type: "click", bubbles: true, target: this });
    },
    focus() {},
    blur() {},
    scrollIntoView() {},
    getBoundingClientRect() { return { left: 0, top: 0, right: 100, bottom: 100, width: 100, height: 100 }; },
    getClientRects() { return [{ width: 100, height: 40 }]; },
    appendChild(child) {
      if (child && typeof child === "object") {
        child.parentNode = this;
        child.parentElement = this;
      }
      this.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      if (child && typeof child === "object") {
        child.parentNode = this;
        child.parentElement = this;
      }
      const idx = ref ? this.children.indexOf(ref) : -1;
      if (idx === -1) this.children.push(child);
      else this.children.splice(idx, 0, child);
      return child;
    },
    prepend(...nodes) {
      for (let i = nodes.length - 1; i >= 0; i--) {
        this.insertBefore(nodes[i], this.children[0] || null);
      }
    },
    append(...nodes) {
      nodes.forEach((n) => {
        if (typeof n === "string") this._text += n;
        else if (n) this.appendChild(n);
      });
    },
    replaceChildren(...nodes) {
      this.children = [];
      this._text = "";
      this.append(...nodes);
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) {
        this.children.splice(idx, 1);
        if (child && typeof child === "object") {
          child.parentNode = null;
          child.parentElement = null;
        }
      }
      return child;
    },
    remove() {
      if (this.parentNode) this.parentNode.removeChild(this);
    },
    contains(other) {
      let cur = other;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
      return false;
    },
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).filter(Boolean).some((part) => matchSimple(this, part));
    },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      (function walk(node) {
        (node.children || []).forEach((child) => {
          if (child && typeof child === "object") {
            if (child.matches && child.matches(sel)) out.push(child);
            walk(child);
          }
        });
      })(this);
      return out;
    },
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    },
  };
  el.classList = makeClassList(el);
  if (attrs) {
    Object.keys(attrs).forEach((k) => {
      if (k === "text") el._text = String(attrs[k]);
      else if (k === "disabled") el.disabled = Boolean(attrs[k]);
      else if (k === "hidden") el.hidden = Boolean(attrs[k]);
      else if (k === "checked") el.checked = Boolean(attrs[k]);
      else el.setAttribute(k, attrs[k]);
    });
  }
  return el;
}

function matchSimple(el, part) {
  let s = part.trim();
  // Descendant combinator: check right-most simple selector + ancestor
  if (/\s+/.test(s)) {
    const pieces = s.split(/\s+/);
    const tail = pieces.pop();
    if (!matchSimple(el, tail)) return false;
    let cur = el.parentNode;
    while (cur) {
      if (matchSimple(cur, pieces.join(" "))) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  let checkedRequired = false;
  let notDisabled = false;
  if (s.includes(":checked")) { checkedRequired = true; s = s.replace(":checked", ""); }
  if (s.includes(":not(:disabled)")) { notDisabled = true; s = s.replace(":not(:disabled)", ""); }
  if (checkedRequired && !el.checked) return false;
  if (notDisabled && el.disabled) return false;

  const attrMatches = [];
  s = s.replace(/\[([^\]=]+)(?:=['"]?([^'"\]]*)['"]?)?\]/g, (_, name, val) => {
    attrMatches.push([name.trim(), val]);
    return "";
  });
  const classMatches = [];
  s = s.replace(/\.([a-zA-Z0-9_-]+)/g, (_, cls) => {
    classMatches.push(cls);
    return "";
  });
  let idMatch = null;
  s = s.replace(/#([a-zA-Z0-9_-]+)/g, (_, id) => {
    idMatch = id;
    return "";
  });
  const tagMatch = s.trim();
  if (tagMatch && el.tagName !== tagMatch.toUpperCase()) return false;
  if (idMatch && el.id !== idMatch) return false;
  for (const cls of classMatches) {
    if (!el.classList.contains(cls)) return false;
  }
  for (const [attr, expected] of attrMatches) {
    const got = el.getAttribute(attr);
    if (expected === undefined) {
      if (got === null) return false;
    } else if (got !== expected) {
      return false;
    }
  }
  return true;
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

async function flushMicrotasks(n) {
  for (let i = 0; i < (n || 6); i++) {
    await new Promise((r) => setImmediate(r));
  }
}
"""


class GameSubmitLoadingStaticTests(SimpleTestCase):
    """Static checks for markup, CSS contrast on busy buttons, and repo hygiene rules."""

    def test_game_play_has_skip_spinner_and_tab_loading_guards(self):
        src = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        self.assertIn('id="skip-spin" class="loading-spinner loading-spinner-xs loading-spinner-current hidden"', src)
        self.assertIn("#skip #skip-spin { display: inline-block;", src)
        self.assertIn('#skip[aria-busy="true"]', src)
        self.assertIn("function startTabLoading()", src)
        self.assertIn("function stopTabLoading()", src)
        self.assertIn("let mixedAdvancePromise = null;", src)
        self.assertIn("let nextInFlight = false;", src)
        self.assertNotIn("MutationObserver", src)

    def test_component_css_preserves_contrast_for_busy_buttons_and_hidden_fg_spin(self):
        morph_css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")
        fact_css = (STATIC_CSS / "fact_game.css").read_text(encoding="utf-8")
        orient_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")

        self.assertIn('.mg-actions .btn-primary[aria-busy="true"]:disabled', morph_css)
        self.assertIn('.mg-actions .btn-secondary[aria-busy="true"]:disabled', morph_css)
        self.assertIn('.fg-actions .btn-primary[aria-busy="true"]:disabled', fact_css)
        self.assertIn('.fg-actions .btn-secondary[aria-busy="true"]:disabled', fact_css)
        self.assertIn("[data-fg-spin][hidden] { display: none; }", fact_css)
        self.assertIn('.og-submit-btn[aria-busy="true"]:disabled', orient_css)
        self.assertIn('.og-next-btn[aria-busy="true"]:disabled', orient_css)
        self.assertIn('.og-skip-btn[aria-busy="true"]:disabled', orient_css)

        for js_name in ("morph_game.js", "fact_game.js", "orient_game.js"):
            js = (STATIC_JS / js_name).read_text(encoding="utf-8")
            with self.subTest(js=js_name):
                self.assertNotIn("MutationObserver", js)
                self.assertIn("beginTabLoading", js)
                self.assertIn("endTabLoading", js)


class GameSubmitLoadingRuntimeTests(SimpleTestCase):
    """Live Node.js DOM runtime verification across all 4 game frontends."""

    def test_game_play_submit_skip_next_and_mixed_transitions_show_loading_immediately(self):
        harness = _MINI_DOM_JS + r"""
const fs = require("fs");
const vm = require("vm");

const html = fs.readFileSync(process.argv[1], "utf8");
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
const inlineJs = scripts[scripts.length - 1][1];

const byId = new Map();
function reg(el) {
  if (el.id) byId.set(el.id, el);
  return el;
}

const body = makeEl("body");
const gameRoot = reg(makeEl("div", {
  id: "game",
  "data-mode": "mixed",
  "data-start-url": "/game/api/start/",
  "data-answer-url": "/game/api/round/00000000-0000-0000-0000-000000000000/answer/",
  "data-break-minutes": "60",
  "data-exit-url": "/game/api/exit/",
  "data-idle-minutes": "10",
  "data-home-url": "/game/",
  "data-taxa-url": "/game/api/taxa/",
  "data-prefs-url": "/game/api/prefs/",
  "data-warm-url": "/game/api/warm/",
  "data-upcoming-url": "/game/api/round/00000000-0000-0000-0000-000000000000/upcoming/",
  "data-item-url": "/game/api/round/00000000-0000-0000-0000-000000000000/item/0/",
  "data-prepare-url": "/game/api/round/00000000-0000-0000-0000-000000000000/prepare/",
  "data-report-url": "/game/api/report/",
  "data-last-review-url": "",
  "data-mixed-url": "/game/play/mixed/",
  "data-orient-url": "/game/aspect/",
  "data-orient-on": "1",
  "data-orient-in-mixed": "1",
}, body));
body.appendChild(gameRoot);

const ids = [
  "exit", "game-title", "focus-line", "chip", "chip-flame", "chip-text", "chip-check",
  "progress-btn", "progress-dot", "progress-pop", "level-chip", "pp-bar-row", "pp-lv-from",
  "pp-lv-fill", "pp-lv-to", "pp-session-val", "pp-session-unit", "pp-today-val",
  "pp-streak-val", "pp-streak-unit", "combo", "combo-text", "session-achievements",
  "session-achievements-count", "session-achievements-list", "session-achievements-empty",
  "level-bar", "toolbar", "focus-btn", "focus-icon", "focus-label", "error", "loading",
  "loading-line", "loading-bar", "stage", "mixed-extra", "mixed-extra-inner", "photo-area",
  "odd", "odd-prompt", "select", "select-prompt", "photos", "light-btn", "light-panel",
  "light-brightness", "light-contrast", "light-reset", "wait-bar", "panel", "break-nudge",
  "break-title", "break-text", "break-done", "break-more", "review", "ranks", "ladder",
  "orient-panel", "orient-choices",
  "orient-tilted-summary", "rank-lock", "rank-lock-text", "submit-hint", "actions",
  "caughtup", "caughtup-text", "caughtup-focus", "sum-round", "sum-total", "sum-accuracy",
  "review-link", "help-sheet", "open-help", "close-help", "previous", "close-previous",
  "previous-photos", "previous-review", "previous-done", "focus-sheet", "close-focus",
  "focus-ranks", "focus-value", "focus-clear", "focus-save", "toasts", "confetti",
  "lightbox", "lb-photo", "lb-frame", "lb-zoom", "lightbox-img", "lb-soft", "lb-soft-img",
  "lb-primary", "lightbox-box", "report-cog", "lb-names", "lb-light", "lb-prev", "lb-next",
  "lb-count",
];
ids.forEach((id) => {
  const tag = id.includes("brightness") || id.includes("contrast") ? "input"
    : id === "focus-value" ? "select"
    : id === "confetti" ? "canvas"
    : id.endsWith("-btn") || id === "exit" ? "button"
    : "div";
  const el = reg(makeEl(tag, { id }, gameRoot));
  if (id === "light-brightness" || id === "light-contrast") el.value = "100";
  if (id === "loading-bar" || id === "wait-bar" || id === "lightbox" || id === "previous" || id === "light-panel" || id === "progress-pop" || id === "focus-sheet" || id === "help-sheet") {
    el.classList.add("hidden");
  }
  gameRoot.appendChild(el);
});
byId.get("photo-area").appendChild(byId.get("light-panel"));
byId.get("mixed-extra").appendChild(byId.get("mixed-extra-inner"));

const skipBtn = reg(makeEl("button", { id: "skip", type: "button" }, byId.get("actions")));
skipBtn.appendChild(reg(makeEl("span", { id: "skip-text", text: "Skip" }, skipBtn)));
skipBtn.appendChild(reg(makeEl("span", { id: "skip-spin", class: "loading-spinner loading-spinner-xs loading-spinner-current hidden" }, skipBtn)));
byId.get("actions").appendChild(skipBtn);

const backBtn = reg(makeEl("button", { id: "back", type: "button", "aria-disabled": "true" }, byId.get("actions")));
byId.get("actions").appendChild(backBtn);

const submitBtn = reg(makeEl("button", { id: "submit", type: "button", disabled: true }, byId.get("actions")));
submitBtn.appendChild(reg(makeEl("span", { id: "submit-text", text: "Submit" }, submitBtn)));
submitBtn.appendChild(reg(makeEl("span", { id: "submit-spin", class: "loading-spinner loading-spinner-sm loading-spinner-current hidden" }, submitBtn)));
byId.get("actions").appendChild(submitBtn);
byId.get("panel").appendChild(byId.get("actions"));

const dorsalOpt = makeEl("button", { type: "button", class: "orient-opt", "data-orient": "dorsal" }, byId.get("orient-choices"));
const dorsalWrap = makeEl("span", { class: "orient-opt-text" }, dorsalOpt);
dorsalWrap.appendChild(makeEl("span", { text: "Dorsal" }, dorsalWrap));
dorsalOpt.appendChild(dorsalWrap);
byId.get("orient-choices").appendChild(dorsalOpt);

const csrfMeta = makeEl("meta", { name: "csrf-token", content: "tok-123" });

let nowMs = 10000;
let tabCount = 0;
let tabBegins = 0;
let tabEnds = 0;
let morphMounts = [];
let forceExtraRoll = false;
const pendingFetches = [];

class FakeImage {
  set src(v) {
    this._src = v;
    this.naturalWidth = 100;
    this.naturalHeight = 100;
    setImmediate(() => { if (this.onload) this.onload(); });
  }
  decode() { return Promise.resolve(); }
}

const docListeners = {};
const sandbox = {
  console,
  Math: Object.create(Math),
  Number,
  String,
  Boolean,
  Array,
  Object,
  Map,
  Set,
  Promise,
  URL,
  URLSearchParams,
  FormData: class { constructor() { this.m = new Map(); } append(k, v) { this.m.set(k, v); } },
  Event: class { constructor(t, o) { this.type = t; this.bubbles = Boolean(o && o.bubbles); } },
  CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
  Image: FakeImage,
  Date: { now: () => nowMs },
  performance: { now: () => nowMs, mark() {}, measure() {}, clearMarks() {}, getEntriesByName: () => [] },
  setTimeout: (fn) => 1,
  clearTimeout: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  requestAnimationFrame: (fn) => { fn(); return 1; },
  cancelAnimationFrame: () => {},
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  getComputedStyle: () => ({ fontSize: "16px", gridTemplateColumns: "1fr 1fr", visibility: "visible" }),
  localStorage: { getItem: () => null, setItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  history: { state: null, pushState() {} },
  location: { href: "http://localhost/game/play/mixed/", pathname: "/game/play/mixed/" },
  innerWidth: 1200,
  innerHeight: 800,
  navigator: {},
  onLongPress() {},
  digitGroupsText: (n) => String(n),
  beginTabLoading() { tabCount += 1; tabBegins += 1; },
  endTabLoading() { tabCount -= 1; tabEnds += 1; },
  MorphGameCard: {
    createHost(opts) {
      return {
        mountHtml(h) { morphMounts.push(h); return true; },
        handleKeydown() {},
        handleEscape() { return false; },
        openPrevious() { return false; },
        closePrevious() {},
        hasPrevious() { return false; },
        syncBackButton() {},
      };
    },
  },
  FactGameCard: {
    createHost() {
      return {
        mountHtml() { return true; },
        handleKeydown() {},
        handleEscape() { return false; },
        openPrevious() { return false; },
        closePrevious() {},
        hasPrevious() { return false; },
        syncBackButton() {},
      };
    },
  },
  fetch(url, opts) {
    if (/\/(upcoming|prepare|warm)\//.test(url)) {
      return Promise.resolve({ ok: true, json: async () => ({}) });
    }
    const d = deferred();
    pendingFetches.push({ url, opts, deferred: d });
    return d.promise;
  },
  document: {
    body,
    documentElement: { style: { setProperty() {} } },
    activeElement: null,
    visibilityState: "visible",
    getElementById: (id) => byId.get(id) || null,
    createElement: (tag) => {
      const el = makeEl(tag);
      if (tag === "canvas") {
        el.getContext = () => ({
          drawImage() {}, fillRect() {}, beginPath() {}, rect() {}, roundRect() {}, stroke() {},
        });
      }
      return el;
    },
    createTextNode: (t) => String(t),
    querySelector: (sel) => {
      if (sel === 'meta[name="csrf-token"]') return csrfMeta;
      return body.querySelector(sel);
    },
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
    removeEventListener() {},
    dispatchEvent() {},
  },
  addEventListener() {},
  removeEventListener() {},
};
sandbox.Math.random = () => (forceExtraRoll ? 0.05 : 0.99);
sandbox.window = sandbox;

vm.runInNewContext(inlineJs, sandbox);

(async () => {
  // 1. Initial startFeed fetch should have activated tab loading immediately
  const startFetch = pendingFetches.shift();
  const duringStartTab = tabCount;
  startFetch.deferred.resolve({
    ok: true,
    json: async () => ({
      round: "r-1",
      chip: { today: 1, goal: 20, streak: 1, goal_met: false },
      prefs: {
        light: false,
        choose_game: true,
        focus_ranks: [{ rank: "subfamily", unlocked: true, level: 1 }],
        games: [],
        all_modes: {
          classic_count: 1,
          orient_in_mixed: true,
          orient_weight: 0,
          orient_next_url: "/game/aspect/next/",
          orient_answer_url: "/game/aspect/answer/",
          morph_locate_in_mixed: true,
          morph_locate_weight: 0.5,
          morph_next_url: "/game/morphology/next/",
          fact_in_mixed: false,
          fact_weight: 0,
          fact_next_url: "/game/source/next/",
        },
      },
      item: {
        index: 0,
        mode: "odd",
        rank: "genus",
        odds: 1,
        images: [
          { url: "/media/a.jpg", small: "/crop/a.jpg", box: [0, 0, 1, 1], ar: 1 },
          { url: "/media/b.jpg", small: "/crop/b.jpg", box: [0, 0, 1, 1], ar: 1 },
        ],
        prefetch: [],
      },
    }),
  });
  await flushMicrotasks(10);
  const afterStartTab = tabCount;

  // Pick a tile and click Submit after mash guard
  nowMs += 1000;
  const firstFrame = byId.get("photos").querySelector(".frame");
  firstFrame.click();
  submitBtn.click();
  const duringSubmit = {
    submitSpinVisible: !byId.get("submit-spin").classList.contains("hidden"),
    submitBusyClass: submitBtn.classList.contains("next-busy"),
    submitAriaBusy: submitBtn.getAttribute("aria-busy"),
    skipSpinHidden: byId.get("skip-spin").classList.contains("hidden"),
    tabCount,
    pendingText: byId.get("review").textContent,
  };

  // Resolve Classic Submit answer -> review screen
  const ansFetch = pendingFetches.shift();
  ansFetch.deferred.resolve({
    ok: true,
    json: async () => ({
      chip: { today: 2, goal: 20, streak: 1, goal_met: false },
      review: { mode: "odd", verdict: "right", headline: "Spot on", beetles: [], images: [] },
      item: {
        index: 1,
        mode: "odd",
        rank: "genus",
        odds: 1,
        images: [
          { url: "/media/c.jpg", small: "/crop/c.jpg", box: [0, 0, 1, 1], ar: 1 },
          { url: "/media/d.jpg", small: "/crop/d.jpg", box: [0, 0, 1, 1], ar: 1 },
        ],
        prefetch: [],
      },
    }),
  });
  await flushMicrotasks(10);
  const afterSubmit = {
    submitSpinHidden: byId.get("submit-spin").classList.contains("hidden"),
    tabCount,
  };

  // 2. Click Next on Classic review when Mixed rolls morph_locate -> MUST show spinner & tab loading immediately AND block double click!
  nowMs += 1000;
  forceExtraRoll = true;
  submitBtn.click();
  submitBtn.click(); // duplicate click while in flight must be ignored
  const duringMixedNext = {
    fetchCount: pendingFetches.length,
    fetchUrl: pendingFetches[0] && pendingFetches[0].url,
    submitSpinVisible: !byId.get("submit-spin").classList.contains("hidden"),
    submitBusyClass: submitBtn.classList.contains("next-busy"),
    submitAriaBusy: submitBtn.getAttribute("aria-busy"),
    tabCount,
  };
  pendingFetches.shift().deferred.resolve({
    ok: true,
    json: async () => ({ ok: true, card: '<div data-testid="mg-locate-card">Morph</div>' }),
  });
  await flushMicrotasks(10);
  const afterMixedNext = {
    mode: gameRoot.dataset.mode,
    morphMounted: morphMounts.length,
    tabCount,
  };

  // 3. Test Classic Skip (#skip-spin + tab loading)
  forceExtraRoll = false;
  // Reset back to Classic by calling startFeed via caughtup or loading a fresh orient/classic:
  // Trigger a fresh classic item via gameApplyMix with morph weight 0 and orient weight 0
  const mixPromise = sandbox.window.gameApplyMix({
    light: false,
    choose_game: true,
    focus_ranks: [{ rank: "subfamily", unlocked: true, level: 1 }],
    games: [],
    all_modes: {
      classic_count: 1,
      orient_in_mixed: false,
      orient_weight: 0,
      orient_next_url: "/game/aspect/next/",
      orient_answer_url: "/game/aspect/answer/",
      morph_locate_in_mixed: false,
      morph_locate_weight: 0,
      morph_next_url: "/game/morphology/next/",
      fact_in_mixed: false,
      fact_weight: 0,
      fact_next_url: "/game/source/next/",
    },
  });
  await flushMicrotasks(4);
  pendingFetches.shift().deferred.resolve({
    ok: true,
    json: async () => ({
      round: "r-2",
      chip: { today: 2, goal: 20, streak: 1, goal_met: false },
      prefs: {
        light: false,
        choose_game: true,
        focus_ranks: [{ rank: "subfamily", unlocked: true, level: 1 }],
        games: [],
        all_modes: {
          classic_count: 1,
          orient_in_mixed: true,
          orient_weight: 1.0,
          orient_next_url: "/game/aspect/next/",
          orient_answer_url: "/game/aspect/answer/",
          morph_locate_in_mixed: false,
          morph_locate_weight: 0,
          fact_in_mixed: false,
          fact_weight: 0,
        },
      },
      item: {
        index: 0,
        mode: "odd",
        rank: "genus",
        odds: 1,
        images: [
          { url: "/media/e.jpg", small: "/crop/e.jpg", box: [0, 0, 1, 1], ar: 1 },
          { url: "/media/f.jpg", small: "/crop/f.jpg", box: [0, 0, 1, 1], ar: 1 },
        ],
        prefetch: [],
      },
    }),
  });
  await mixPromise;
  await flushMicrotasks(10);

  nowMs += 1000;
  skipBtn.click();
  const duringClassicSkip = {
    skipSpinVisible: !byId.get("skip-spin").classList.contains("hidden"),
    skipAriaBusy: skipBtn.getAttribute("aria-busy"),
    submitSpinHidden: byId.get("submit-spin").classList.contains("hidden"),
    submitBusyClass: submitBtn.classList.contains("next-busy"),
    submitAriaBusy: submitBtn.getAttribute("aria-busy"),
    submitText: byId.get("submit-text").textContent,
    tabCount,
  };
  pendingFetches.shift().deferred.resolve({
    ok: true,
    json: async () => ({
      chip: { today: 2, goal: 20, streak: 1, goal_met: false },
      item: {
        index: 1,
        mode: "odd",
        rank: "genus",
        odds: 1,
        images: [{ url: "/media/g.jpg", small: "/crop/g.jpg", box: [0, 0, 1, 1], ar: 1 }],
        prefetch: [],
      },
    }),
  });
  await flushMicrotasks(6);
  // Skip rolls Orient next because orient_weight = 1.0 and forceExtraRoll = false -> r = 0.99 < 1.0!
  const orientNextFetch = pendingFetches.shift();
  const duringSkipToOrient = {
    url: orientNextFetch && orientNextFetch.url,
    skipSpinStillVisible: !byId.get("skip-spin").classList.contains("hidden"),
    tabCount,
  };
  orientNextFetch.deferred.resolve({
    ok: true,
    json: async () => ({
      q: { id: 77, crop_small: "/crop/o1.jpg", crop_large: "/crop/o1l.jpg", aspect_ratio: 1 },
    }),
  });
  await flushMicrotasks(10);
  const afterOrientMounted = {
    mode: gameRoot.dataset.mode,
    skipSpinHidden: byId.get("skip-spin").classList.contains("hidden"),
    tabCount,
  };

  // 4. Mixed Aspect Submit + Review + Next (advanceMixed)
  nowMs += 1000;
  dorsalOpt.click();
  submitBtn.click();
  const duringOrientSubmit = {
    submitSpinVisible: !byId.get("submit-spin").classList.contains("hidden"),
    submitAriaBusy: submitBtn.getAttribute("aria-busy"),
    pendingText: byId.get("review").textContent,
    tabCount,
  };
  pendingFetches.shift().deferred.resolve({
    ok: true,
    json: async () => ({
      result: { verdict: "right", headline: "Right", points: 10, points_text: "+10 pts", choice_label: "Dorsal" },
    }),
  });
  await flushMicrotasks(10);

  nowMs += 1000;
  submitBtn.click();
  const duringOrientNext = {
    submitSpinVisible: !byId.get("submit-spin").classList.contains("hidden"),
    submitBusyClass: submitBtn.classList.contains("next-busy"),
    submitAriaBusy: submitBtn.getAttribute("aria-busy"),
    tabCount,
  };
  pendingFetches.shift().deferred.resolve({
    ok: true,
    json: async () => ({
      q: { id: 78, crop_small: "/crop/o2.jpg", crop_large: "/crop/o2l.jpg", aspect_ratio: 1 },
    }),
  });
  await flushMicrotasks(10);

  console.log(JSON.stringify({
    duringStartTab,
    afterStartTab,
    duringSubmit,
    afterSubmit,
    duringMixedNext,
    afterMixedNext,
    duringClassicSkip,
    duringSkipToOrient,
    afterOrientMounted,
    duringOrientSubmit,
    duringOrientNext,
    finalTabCount: tabCount,
    tabBegins,
    tabEnds,
  }));
})();
"""
        out = _run_node(harness, str(TEMPLATES / "game_play.html"))

        self.assertGreater(out["duringStartTab"], 0)
        self.assertEqual(out["afterStartTab"], 0)

        self.assertTrue(out["duringSubmit"]["submitSpinVisible"])
        self.assertTrue(out["duringSubmit"]["submitBusyClass"])
        self.assertEqual(out["duringSubmit"]["submitAriaBusy"], "true")
        self.assertTrue(out["duringSubmit"]["skipSpinHidden"])
        self.assertGreater(out["duringSubmit"]["tabCount"], 0)
        self.assertIn("Checking your answer", out["duringSubmit"]["pendingText"])
        self.assertTrue(out["afterSubmit"]["submitSpinHidden"])
        self.assertEqual(out["afterSubmit"]["tabCount"], 0)

        self.assertEqual(out["duringMixedNext"]["fetchCount"], 1)
        self.assertEqual(out["duringMixedNext"]["fetchUrl"], "/game/morphology/next/")
        self.assertTrue(out["duringMixedNext"]["submitSpinVisible"])
        self.assertTrue(out["duringMixedNext"]["submitBusyClass"])
        self.assertEqual(out["duringMixedNext"]["submitAriaBusy"], "true")
        self.assertGreater(out["duringMixedNext"]["tabCount"], 0)
        self.assertEqual(out["afterMixedNext"]["mode"], "morph")
        self.assertEqual(out["afterMixedNext"]["morphMounted"], 1)
        self.assertEqual(out["afterMixedNext"]["tabCount"], 0)

        self.assertTrue(out["duringClassicSkip"]["skipSpinVisible"])
        self.assertEqual(out["duringClassicSkip"]["skipAriaBusy"], "true")
        self.assertTrue(out["duringClassicSkip"]["submitSpinHidden"])
        self.assertFalse(out["duringClassicSkip"]["submitBusyClass"])
        self.assertEqual(out["duringClassicSkip"]["submitAriaBusy"], "false")
        self.assertEqual(out["duringClassicSkip"]["submitText"], "Submit")
        self.assertGreater(out["duringClassicSkip"]["tabCount"], 0)
        self.assertEqual(out["duringSkipToOrient"]["url"], "/game/aspect/next/")
        self.assertTrue(out["duringSkipToOrient"]["skipSpinStillVisible"])
        self.assertGreater(out["duringSkipToOrient"]["tabCount"], 0)
        self.assertEqual(out["afterOrientMounted"]["mode"], "orient")
        self.assertTrue(out["afterOrientMounted"]["skipSpinHidden"])
        self.assertEqual(out["afterOrientMounted"]["tabCount"], 0)

        self.assertTrue(out["duringOrientSubmit"]["submitSpinVisible"])
        self.assertEqual(out["duringOrientSubmit"]["submitAriaBusy"], "true")
        self.assertIn("Checking your answer", out["duringOrientSubmit"]["pendingText"])
        self.assertGreater(out["duringOrientSubmit"]["tabCount"], 0)

        self.assertTrue(out["duringOrientNext"]["submitSpinVisible"])
        self.assertTrue(out["duringOrientNext"]["submitBusyClass"])
        self.assertEqual(out["duringOrientNext"]["submitAriaBusy"], "true")
        self.assertGreater(out["duringOrientNext"]["tabCount"], 0)
        self.assertEqual(out["finalTabCount"], 0)
        self.assertEqual(out["tabBegins"], out["tabEnds"])

    def test_morph_game_embedded_and_standalone_loading_indicators(self):
        harness = _MINI_DOM_JS + r"""
const fs = require("fs");
const vm = require("vm");
const morphSrc = fs.readFileSync(process.argv[1], "utf8");

function buildMorphQuestion(parent) {
  parent.children = [];
  const form = makeEl("form", { class: "mg-card", action: "/game/morphology/answer/", "data-mg": "answer", "data-format": "check_photo" }, parent);
  parent.appendChild(form);
  const csrf = makeEl("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "tok" }, form);
  const idInp = makeEl("input", { type: "hidden", name: "id", value: "10" }, form);
  const wrap = makeEl("div", { "data-mg": "photo-wrap", "data-needs-pin": "0" }, form);
  const radio = makeEl("input", { type: "radio", name: "pick", value: "opt:0", checked: true }, form);
  radio.form = form;
  const nvBtn = makeEl("button", { type: "button", "data-pick": "not_visible", "data-testid": "mg-not-visible" }, form);
  const skipBtn = makeEl("button", { type: "button", "data-pick": "skip", "data-testid": "mg-skip" }, form);
  const submitBtn = makeEl("button", { type: "submit", "data-testid": "mg-answer" }, form);
  const errEl = makeEl("p", { class: "mg-error", hidden: true }, form);
  form.append(csrf, idInp, wrap, radio, nvBtn, skipBtn, submitBtn, errEl);
  return { form, nvBtn, skipBtn, submitBtn };
}

function buildMorphResult(parent) {
  parent.children = [];
  const card = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "10" }, parent);
  parent.appendChild(card);
  const nextForm = makeEl("form", { action: "/game/morphology/next/", "data-mg": "next" }, card);
  card.appendChild(nextForm);
  const nextBtn = makeEl("button", { type: "submit", "data-testid": "mg-next" }, nextForm);
  nextForm.appendChild(nextBtn);
  return { card, nextForm, nextBtn };
}

class FakeFormData {
  constructor(form) {
    this.map = new Map();
    if (form) {
      form.querySelectorAll("input").forEach((inp) => {
        if (inp.name && (inp.type !== "radio" || inp.checked)) this.map.set(inp.name, inp.value);
      });
    }
  }
  set(k, v) { this.map.set(k, String(v)); }
  get(k) { return this.map.get(k); }
}

let nowMs = 10000;
let tabCount = 0;
const pendingFetches = [];
let onNextDeferred = null;
let onNextCalls = 0;

// --- Part A: Embedded Host ---
const hostEl = makeEl("div", { id: "mixed-extra" });
const cardEl = makeEl("div", { id: "mixed-extra-inner" }, hostEl);
hostEl.appendChild(cardEl);
let lastDom = null;
Object.defineProperty(cardEl, "innerHTML", {
  set(html) {
    this._html = html;
    if (html === "__Q__") lastDom = buildMorphQuestion(cardEl);
    else if (html === "__R__") lastDom = buildMorphResult(cardEl);
    else cardEl.children = [];
  },
  get() { return this._html || ""; },
});

const sandboxA = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, URL,
  FormData: FakeFormData,
  Event: class { constructor(t, o) { this.type = t; this.bubbles = Boolean(o && o.bubbles); } },
  Date: { now: () => nowMs },
  setTimeout: () => 1,
  clearTimeout: () => {},
  matchMedia: () => ({ matches: false }),
  location: { href: "http://localhost/game/play/mixed/", origin: "http://localhost", pathname: "/game/play/mixed/" },
  beginTabLoading() { tabCount += 1; },
  endTabLoading() { tabCount -= 1; },
  fetch(url, opts) {
    if (/\/(upcoming|prepare|warm)\//.test(url)) {
      return Promise.resolve({ ok: true, json: async () => ({}) });
    }
    const d = deferred();
    pendingFetches.push({ url, opts, deferred: d });
    return d.promise;
  },
  document: {
    body: hostEl,
    activeElement: null,
    getElementById: () => null,
    createElement: (tag) => makeEl(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  },
  addEventListener() {},
};
sandboxA.window = sandboxA;
vm.runInNewContext(morphSrc, sandboxA);

// --- Part B: Standalone Mode ---
let standaloneTabCount = 0;
const standaloneFetches = [];
const standaloneRoot = makeEl("div", { id: "morph-game" });
const standaloneCard = makeEl("div", { id: "mg-card", "data-mg-preloaded": "1" }, standaloneRoot);
const filterForm = makeEl("form", { id: "mg-filter-form", action: "/game/morphology/next/" }, standaloneRoot);
filterForm.appendChild(makeEl("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "tok" }, filterForm));
standaloneRoot.append(standaloneCard, filterForm);
let sDom = buildMorphQuestion(standaloneCard);
Object.defineProperty(standaloneCard, "innerHTML", {
  set(html) {
    this._html = html;
    if (html === "__Q__") sDom = buildMorphQuestion(standaloneCard);
    else if (html === "__R__") sDom = buildMorphResult(standaloneCard);
    else standaloneCard.children = [];
  },
  get() { return this._html || ""; },
});
const sDocListeners = {};
const sandboxB = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, URL,
  FormData: FakeFormData,
  AbortController: class { constructor() { this.signal = {}; } abort() {} },
  Event: class { constructor(t, o) { this.type = t; this.bubbles = Boolean(o && o.bubbles); } },
  Date: { now: () => nowMs },
  setTimeout: () => 1,
  clearTimeout: () => {},
  matchMedia: () => ({ matches: false }),
  location: { href: "http://localhost/game/morphology/", origin: "http://localhost", pathname: "/game/morphology/" },
  beginTabLoading() { standaloneTabCount += 1; },
  endTabLoading() { standaloneTabCount -= 1; },
  fetch(url, opts) {
    const d = deferred();
    standaloneFetches.push({ url, opts, deferred: d });
    return d.promise;
  },
  document: {
    body: standaloneRoot,
    activeElement: null,
    getElementById(id) {
      if (id === "morph-game") return standaloneRoot;
      if (id === "mg-card") return standaloneCard;
      if (id === "mg-filter-form") return filterForm;
      return null;
    },
    createElement: (tag) => makeEl(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener(type, fn) { (sDocListeners[type] = sDocListeners[type] || []).push(fn); },
  },
  addEventListener() {},
};
sandboxB.window = sandboxB;
vm.runInNewContext(morphSrc, sandboxB);

(async () => {
  const host = sandboxA.window.MorphGameCard.createHost({
    hostEl,
    cardEl,
    isActive: () => true,
    onNext: () => {
      onNextCalls += 1;
      onNextDeferred = deferred();
      return onNextDeferred.promise;
    },
  });

  // 1. Embedded Submit
  host.mountHtml("__Q__");
  nowMs += 1000;
  let q = lastDom;
  q.form.dispatchEvent({ type: "submit", bubbles: true, target: q.form, submitter: q.submitBtn });
  const embSubmitDuring = {
    hasSpinner: Boolean(q.submitBtn.querySelector("[data-mg-spinner]")),
    ariaBusy: q.submitBtn.getAttribute("aria-busy"),
    disabled: q.submitBtn.disabled,
    tabCount,
  };
  pendingFetches.shift().deferred.resolve({ ok: true, json: async () => ({ ok: true, card: "__R__" }) });
  await flushMicrotasks(8);
  const embSubmitAfter = { tabCount };

  // 2. Embedded Next (keeps spinner & tab loading across deferred opts.onNext, blocks double submit)
  nowMs += 1000;
  let r = lastDom;
  r.nextForm.dispatchEvent({ type: "submit", bubbles: true, target: r.nextForm, submitter: r.nextBtn });
  r.nextForm.dispatchEvent({ type: "submit", bubbles: true, target: r.nextForm, submitter: r.nextBtn });
  await flushMicrotasks(4);
  const embNextDuring = {
    onNextCalls,
    hasSpinner: Boolean(r.nextBtn.querySelector("[data-mg-spinner]")),
    ariaBusy: r.nextBtn.getAttribute("aria-busy"),
    disabled: r.nextBtn.disabled,
    cardAriaBusy: cardEl.getAttribute("aria-busy"),
    tabCount,
  };
  onNextDeferred.resolve();
  await flushMicrotasks(8);
  const embNextAfter = {
    hasSpinner: Boolean(r.nextBtn.querySelector("[data-mg-spinner]")),
    ariaBusy: r.nextBtn.getAttribute("aria-busy"),
    disabled: r.nextBtn.disabled,
    tabCount,
  };

  // 3. Embedded Skip (spinner on mg-skip stays ON across BOTH answer fetch AND deferred opts.onNext!)
  host.mountHtml("__Q__");
  nowMs += 1000;
  q = lastDom;
  q.skipBtn.click();
  const embSkipFetch = {
    skipSpinner: Boolean(q.skipBtn.querySelector("[data-mg-spinner]")),
    submitSpinner: Boolean(q.submitBtn.querySelector("[data-mg-spinner]")),
    tabCount,
  };
  pendingFetches.shift().deferred.resolve({ ok: true, json: async () => ({ ok: true }) });
  await flushMicrotasks(6);
  const embSkipWaitingOnNext = {
    skipSpinnerStillOn: Boolean(q.skipBtn.querySelector("[data-mg-spinner]")),
    skipAriaBusy: q.skipBtn.getAttribute("aria-busy"),
    tabCount,
  };
  onNextDeferred.resolve();
  await flushMicrotasks(8);
  const embSkipAfter = {
    skipSpinner: Boolean(q.skipBtn.querySelector("[data-mg-spinner]")),
    tabCount,
  };

  // 4. Embedded Not visible via keyboard N
  host.mountHtml("__Q__");
  nowMs += 1000;
  q = lastDom;
  host.handleKeydown({ key: "n", target: hostEl, repeat: false, preventDefault() {} });
  const embNvDuring = {
    nvSpinner: Boolean(q.nvBtn.querySelector("[data-mg-spinner]")),
    nvAriaBusy: q.nvBtn.getAttribute("aria-busy"),
    nvDisabled: q.nvBtn.disabled,
    tabCount,
  };
  pendingFetches.shift().deferred.resolve({ ok: true, json: async () => ({ ok: true, card: "__R__" }) });
  await flushMicrotasks(8);

  // 5. Standalone Submit -> Result -> Next while prefetchedPromise is STILL IN FLIGHT
  nowMs += 1000;
  sDom.form.dispatchEvent({ type: "submit", bubbles: true, target: sDom.form, submitter: sDom.submitBtn });
  const soloSubmitDuring = {
    hasSpinner: Boolean(sDom.submitBtn.querySelector("[data-mg-spinner]")),
    ariaBusy: sDom.submitBtn.getAttribute("aria-busy"),
    disabled: sDom.submitBtn.disabled,
    standaloneTabCount,
  };
  standaloneFetches.shift().deferred.resolve({ ok: true, status: 200, json: async () => ({ ok: true, card: "__R__" }) });
  await flushMicrotasks(8);
  // Result mounted -> prefetchNext fired silently in standaloneFetches[0]
  const soloPrefetchInFlight = standaloneFetches.length === 1;
  nowMs += 1000;
  const soloNextBtn = sDom.nextBtn;
  sDom.nextForm.dispatchEvent({ type: "submit", bubbles: true, target: sDom.nextForm, submitter: soloNextBtn });
  const soloNextDuringPrefetch = {
    hasSpinner: Boolean(soloNextBtn.querySelector("[data-mg-spinner]")),
    ariaBusy: soloNextBtn.getAttribute("aria-busy"),
    disabled: soloNextBtn.disabled,
    standaloneTabCount,
  };
  standaloneFetches.shift().deferred.resolve({ ok: true, status: 200, json: async () => ({ ok: true, card: "__Q__" }) });
  await flushMicrotasks(8);
  const soloNextAfter = { standaloneTabCount };

  console.log(JSON.stringify({
    embSubmitDuring,
    embSubmitAfter,
    embNextDuring,
    embNextAfter,
    embSkipFetch,
    embSkipWaitingOnNext,
    embSkipAfter,
    embNvDuring,
    embFinalTab: tabCount,
    soloSubmitDuring,
    soloPrefetchInFlight,
    soloNextDuringPrefetch,
    soloNextAfter,
  }));
})();
"""
        out = _run_node(harness, str(STATIC_JS / "morph_game.js"))

        self.assertTrue(out["embSubmitDuring"]["hasSpinner"])
        self.assertEqual(out["embSubmitDuring"]["ariaBusy"], "true")
        self.assertTrue(out["embSubmitDuring"]["disabled"])
        self.assertEqual(out["embSubmitDuring"]["tabCount"], 1)
        self.assertEqual(out["embSubmitAfter"]["tabCount"], 0)

        self.assertEqual(out["embNextDuring"]["onNextCalls"], 1)
        self.assertTrue(out["embNextDuring"]["hasSpinner"])
        self.assertEqual(out["embNextDuring"]["ariaBusy"], "true")
        self.assertTrue(out["embNextDuring"]["disabled"])
        self.assertEqual(out["embNextDuring"]["cardAriaBusy"], "true")
        self.assertEqual(out["embNextDuring"]["tabCount"], 1)
        self.assertFalse(out["embNextAfter"]["hasSpinner"])
        self.assertIsNone(out["embNextAfter"]["ariaBusy"])
        self.assertFalse(out["embNextAfter"]["disabled"])
        self.assertEqual(out["embNextAfter"]["tabCount"], 0)

        self.assertTrue(out["embSkipFetch"]["skipSpinner"])
        self.assertFalse(out["embSkipFetch"]["submitSpinner"])
        self.assertEqual(out["embSkipFetch"]["tabCount"], 1)
        self.assertTrue(out["embSkipWaitingOnNext"]["skipSpinnerStillOn"])
        self.assertEqual(out["embSkipWaitingOnNext"]["skipAriaBusy"], "true")
        self.assertEqual(out["embSkipWaitingOnNext"]["tabCount"], 1)
        self.assertFalse(out["embSkipAfter"]["skipSpinner"])
        self.assertEqual(out["embSkipAfter"]["tabCount"], 0)

        self.assertTrue(out["embNvDuring"]["nvSpinner"])
        self.assertEqual(out["embNvDuring"]["nvAriaBusy"], "true")
        self.assertTrue(out["embNvDuring"]["nvDisabled"])
        self.assertEqual(out["embNvDuring"]["tabCount"], 1)
        self.assertEqual(out["embFinalTab"], 0)

        self.assertTrue(out["soloSubmitDuring"]["hasSpinner"])
        self.assertEqual(out["soloSubmitDuring"]["ariaBusy"], "true")
        self.assertTrue(out["soloSubmitDuring"]["disabled"])
        self.assertEqual(out["soloSubmitDuring"]["standaloneTabCount"], 1)
        self.assertTrue(out["soloPrefetchInFlight"])
        self.assertTrue(out["soloNextDuringPrefetch"]["hasSpinner"])
        self.assertEqual(out["soloNextDuringPrefetch"]["ariaBusy"], "true")
        self.assertTrue(out["soloNextDuringPrefetch"]["disabled"])
        self.assertEqual(out["soloNextDuringPrefetch"]["standaloneTabCount"], 1)
        self.assertEqual(out["soloNextAfter"]["standaloneTabCount"], 0)

    def test_fact_game_embedded_and_standalone_loading_indicators(self):
        harness = _MINI_DOM_JS + r"""
const fs = require("fs");
const vm = require("vm");
const factSrc = fs.readFileSync(process.argv[1], "utf8");

function buildFactQuestion(parent) {
  parent.children = [];
  const form = makeEl("form", { class: "fg-card", action: "/game/source/answer/", "data-fg": "answer" }, parent);
  parent.appendChild(form);
  const srcInp = makeEl("input", { type: "hidden", name: "source_opened", value: "1", "data-fg-source-opened": "" }, form);
  const radio = makeEl("input", { type: "radio", name: "pick", value: "opt:0", checked: true }, form);
  radio.form = form;
  const noAccessBtn = makeEl("button", { type: "button", "data-pick": "no_access", "data-testid": "fg-no-access" }, form);
  const skipBtn = makeEl("button", { type: "button", "data-pick": "skip", "data-testid": "fg-skip" }, form);
  const submitBtn = makeEl("button", { type: "submit", "data-testid": "fg-answer" }, form);
  const submitSpin = makeEl("span", { class: "loading-spinner loading-spinner-sm loading-spinner-current", "data-fg-spin": "", hidden: true }, submitBtn);
  submitBtn.appendChild(submitSpin);
  const errEl = makeEl("p", { class: "fg-error", hidden: true }, form);
  form.append(srcInp, radio, noAccessBtn, skipBtn, submitBtn, errEl);
  return { form, noAccessBtn, skipBtn, submitBtn, submitSpin };
}

function buildFactResult(parent) {
  parent.children = [];
  const card = makeEl("div", { class: "fg-card", "data-testid": "fg-result", "data-fg-row-id": "42" }, parent);
  parent.appendChild(card);
  const nextForm = makeEl("form", { action: "/game/source/next/", "data-fg": "next" }, card);
  card.appendChild(nextForm);
  const nextBtn = makeEl("button", { type: "submit", "data-testid": "fg-next" }, nextForm);
  const nextSpin = makeEl("span", { class: "loading-spinner loading-spinner-sm loading-spinner-current", "data-fg-spin": "", hidden: true }, nextBtn);
  nextBtn.appendChild(nextSpin);
  nextForm.appendChild(nextBtn);
  return { card, nextForm, nextBtn, nextSpin };
}

class FakeFormData {
  constructor(form) {
    this.map = new Map();
    if (form) {
      form.querySelectorAll("input").forEach((inp) => {
        if (inp.name && (inp.type !== "radio" || inp.checked)) this.map.set(inp.name, inp.value);
      });
    }
  }
  set(k, v) { this.map.set(k, String(v)); }
  get(k) { return this.map.get(k); }
}

let nowMs = 10000;
let embTab = 0;
const embFetches = [];
let onNextDeferred = null;
let onNextCalls = 0;

// --- Embedded Fact Host ---
const hostEl = makeEl("div", { id: "mixed-extra" });
const cardEl = makeEl("div", { id: "mixed-extra-inner" }, hostEl);
hostEl.appendChild(cardEl);
let eDom = null;
Object.defineProperty(cardEl, "innerHTML", {
  set(html) {
    this._html = html;
    if (html === "__Q__") eDom = buildFactQuestion(cardEl);
    else if (html === "__R__") eDom = buildFactResult(cardEl);
    else cardEl.children = [];
  },
  get() { return this._html || ""; },
});

const sandboxA = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, URL,
  FormData: FakeFormData,
  Event: class { constructor(t, o) { this.type = t; this.bubbles = Boolean(o && o.bubbles); } },
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  setTimeout: () => 1,
  clearTimeout: () => {},
  matchMedia: () => ({ matches: false }),
  beginTabLoading() { embTab += 1; },
  endTabLoading() { embTab -= 1; },
  fetch(url, opts) {
    const d = deferred();
    embFetches.push({ url, opts, deferred: d });
    return d.promise;
  },
  document: {
    body: hostEl,
    getElementById: () => null,
    createElement: (tag) => makeEl(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  },
  addEventListener() {},
};
sandboxA.window = sandboxA;
vm.runInNewContext(factSrc, sandboxA);

// --- Standalone Fact Mode ---
let soloTab = 0;
const soloFetches = [];
const soloRoot = makeEl("div", { id: "fact-game", "data-next": "/game/source/next/" });
const soloCard = makeEl("div", { id: "fg-card", "data-fg-preloaded": "1" }, soloRoot);
const stateForm = makeEl("form", { id: "fg-state-form", action: "/game/source/next/" }, soloRoot);
stateForm.appendChild(makeEl("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "tok" }, stateForm));
soloRoot.append(soloCard, stateForm);
let sDom = buildFactQuestion(soloCard);
Object.defineProperty(soloCard, "innerHTML", {
  set(html) {
    this._html = html;
    if (html === "__Q__") sDom = buildFactQuestion(soloCard);
    else if (html === "__R__") sDom = buildFactResult(soloCard);
    else soloCard.children = [];
  },
  get() { return this._html || ""; },
});

const sandboxB = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, URL,
  FormData: FakeFormData,
  AbortController: class { constructor() { this.signal = {}; } abort() {} },
  Event: class { constructor(t, o) { this.type = t; this.bubbles = Boolean(o && o.bubbles); } },
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  setTimeout: () => 1,
  clearTimeout: () => {},
  matchMedia: () => ({ matches: false }),
  beginTabLoading() { soloTab += 1; },
  endTabLoading() { soloTab -= 1; },
  fetch(url, opts) {
    const d = deferred();
    soloFetches.push({ url, opts, deferred: d });
    return d.promise;
  },
  document: {
    body: soloRoot,
    getElementById(id) {
      if (id === "fact-game") return soloRoot;
      if (id === "fg-card") return soloCard;
      if (id === "fg-state-form") return stateForm;
      return null;
    },
    createElement: (tag) => makeEl(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  },
  addEventListener() {},
};
sandboxB.window = sandboxB;
vm.runInNewContext(factSrc, sandboxB);

(async () => {
  const host = sandboxA.window.FactGameCard.createHost({
    hostEl,
    cardEl,
    isActive: () => true,
    onNext: () => {
      onNextCalls += 1;
      onNextDeferred = deferred();
      return onNextDeferred.promise;
    },
  });

  // 1. Embedded Submit
  host.mountHtml("__Q__");
  nowMs += 1000;
  let q = eDom;
  q.form.dispatchEvent({ type: "submit", bubbles: true, target: q.form, submitter: q.submitBtn });
  const embSubmitDuring = {
    spinVisible: !q.submitSpin.hidden,
    ariaBusy: q.submitBtn.getAttribute("aria-busy"),
    disabled: q.submitBtn.disabled,
    embTab,
  };
  embFetches.shift().deferred.resolve({ ok: true, json: async () => ({ ok: true, card: "__R__" }) });
  await flushMicrotasks(8);

  // 2. Embedded Next (shows spinner on fg-next, blocks double click, waits for opts.onNext)
  nowMs += 1000;
  let r = eDom;
  r.nextForm.dispatchEvent({ type: "submit", bubbles: true, target: r.nextForm, submitter: r.nextBtn });
  r.nextForm.dispatchEvent({ type: "submit", bubbles: true, target: r.nextForm, submitter: r.nextBtn });
  await flushMicrotasks(4);
  const embNextDuring = {
    onNextCalls,
    spinVisible: !r.nextSpin.hidden,
    ariaBusy: r.nextBtn.getAttribute("aria-busy"),
    disabled: r.nextBtn.disabled,
    embTab,
  };
  onNextDeferred.resolve();
  await flushMicrotasks(8);
  const embNextAfter = {
    spinHidden: r.nextSpin.hidden,
    ariaBusy: r.nextBtn.getAttribute("aria-busy"),
    disabled: r.nextBtn.disabled,
    embTab,
  };

  // 3. Embedded Skip (spinner on fg-skip, NOT fg-answer; stays ON across deferred opts.onNext)
  host.mountHtml("__Q__");
  nowMs += 1000;
  q = eDom;
  q.submitBtn.disabled = true;
  q.skipBtn.click();
  const embSkipFetch = {
    skipDynSpin: Boolean(q.skipBtn.querySelector("[data-fg-dyn-spin]")),
    skipAriaBusy: q.skipBtn.getAttribute("aria-busy"),
    submitSpinStillHidden: q.submitSpin.hidden,
    embTab,
  };
  embFetches.shift().deferred.resolve({ ok: true, json: async () => ({ ok: true }) });
  await flushMicrotasks(6);
  const embSkipWaitingOnNext = {
    skipDynSpinStillOn: Boolean(q.skipBtn.querySelector("[data-fg-dyn-spin]")),
    skipAriaBusy: q.skipBtn.getAttribute("aria-busy"),
    embTab,
  };
  onNextDeferred.resolve();
  await flushMicrotasks(8);
  const embSkipAfter = {
    skipDynSpin: Boolean(q.skipBtn.querySelector("[data-fg-dyn-spin]")),
    embTab,
  };

  // 4. Standalone No access + Standalone Next during in-flight prefetch
  nowMs += 1000;
  const noAccessBtn = sDom.noAccessBtn;
  const soloSubmitSpin = sDom.submitSpin;
  noAccessBtn.click();
  const soloNoAccessDuring = {
    noAccessDynSpin: Boolean(noAccessBtn.querySelector("[data-fg-dyn-spin]")),
    noAccessAriaBusy: noAccessBtn.getAttribute("aria-busy"),
    submitSpinStillHidden: soloSubmitSpin.hidden,
    soloTab,
  };
  soloFetches.shift().deferred.resolve({ ok: true, status: 200, json: async () => ({ ok: true, card: "__R__" }) });
  await flushMicrotasks(8);
  const soloPrefetchInFlight = soloFetches.length === 1;
  nowMs += 1000;
  const soloNextBtn = sDom.nextBtn;
  const soloNextSpin = sDom.nextSpin;
  sDom.nextForm.dispatchEvent({ type: "submit", bubbles: true, target: sDom.nextForm, submitter: soloNextBtn });
  const soloNextDuring = {
    nextSpinVisible: !soloNextSpin.hidden,
    nextAriaBusy: soloNextBtn.getAttribute("aria-busy"),
    nextDisabled: soloNextBtn.disabled,
    soloTab,
  };
  soloFetches.shift().deferred.resolve({ ok: true, status: 200, json: async () => ({ ok: true, card: "__Q__" }) });
  await flushMicrotasks(8);

  console.log(JSON.stringify({
    embSubmitDuring,
    embNextDuring,
    embNextAfter,
    embSkipFetch,
    embSkipWaitingOnNext,
    embSkipAfter,
    soloNoAccessDuring,
    soloPrefetchInFlight,
    soloNextDuring,
    soloFinalTab: soloTab,
  }));
})();
"""
        out = _run_node(harness, str(STATIC_JS / "fact_game.js"))

        self.assertTrue(out["embSubmitDuring"]["spinVisible"])
        self.assertEqual(out["embSubmitDuring"]["ariaBusy"], "true")
        self.assertTrue(out["embSubmitDuring"]["disabled"])
        self.assertEqual(out["embSubmitDuring"]["embTab"], 1)

        self.assertEqual(out["embNextDuring"]["onNextCalls"], 1)
        self.assertTrue(out["embNextDuring"]["spinVisible"])
        self.assertEqual(out["embNextDuring"]["ariaBusy"], "true")
        self.assertTrue(out["embNextDuring"]["disabled"])
        self.assertEqual(out["embNextDuring"]["embTab"], 1)
        self.assertTrue(out["embNextAfter"]["spinHidden"])
        self.assertIsNone(out["embNextAfter"]["ariaBusy"])
        self.assertFalse(out["embNextAfter"]["disabled"])
        self.assertEqual(out["embNextAfter"]["embTab"], 0)

        self.assertTrue(out["embSkipFetch"]["skipDynSpin"])
        self.assertEqual(out["embSkipFetch"]["skipAriaBusy"], "true")
        self.assertTrue(out["embSkipFetch"]["submitSpinStillHidden"])
        self.assertEqual(out["embSkipFetch"]["embTab"], 1)
        self.assertTrue(out["embSkipWaitingOnNext"]["skipDynSpinStillOn"])
        self.assertEqual(out["embSkipWaitingOnNext"]["skipAriaBusy"], "true")
        self.assertEqual(out["embSkipWaitingOnNext"]["embTab"], 1)
        self.assertFalse(out["embSkipAfter"]["skipDynSpin"])
        self.assertEqual(out["embSkipAfter"]["embTab"], 0)

        self.assertTrue(out["soloNoAccessDuring"]["noAccessDynSpin"])
        self.assertEqual(out["soloNoAccessDuring"]["noAccessAriaBusy"], "true")
        self.assertTrue(out["soloNoAccessDuring"]["submitSpinStillHidden"])
        self.assertEqual(out["soloNoAccessDuring"]["soloTab"], 1)
        self.assertTrue(out["soloPrefetchInFlight"])
        self.assertTrue(out["soloNextDuring"]["nextSpinVisible"])
        self.assertEqual(out["soloNextDuring"]["nextAriaBusy"], "true")
        self.assertTrue(out["soloNextDuring"]["nextDisabled"])
        self.assertEqual(out["soloNextDuring"]["soloTab"], 1)
        self.assertEqual(out["soloFinalTab"], 0)

    def test_orient_game_loading_indicators_click_and_keyboard(self):
        harness = _MINI_DOM_JS + r"""
const fs = require("fs");
const vm = require("vm");
const orientSrc = fs.readFileSync(process.argv[1], "utf8");

function buildOrientQuestion(parent) {
  parent.children = [];
  const stage = makeEl("div", { class: "og-stage", "data-og-phase": "question", "data-row-id": "55" }, parent);
  parent.appendChild(stage);
  const form = makeEl("form", { class: "og-panel", "data-og-form": "answer" }, stage);
  stage.appendChild(form);
  const errEl = makeEl("p", { class: "og-error", "data-og-error": "", hidden: true }, form);
  const choices = makeEl("div", { class: "og-choices" }, form);
  const dorsal = makeEl("button", { type: "button", class: "og-choice-btn", "data-choice": "dorsal", "data-shortcut": "1", "data-cardinal": "1" }, choices);
  choices.appendChild(dorsal);
  const skipBtn = makeEl("button", { type: "button", class: "btn-secondary og-skip-btn", "data-choice": "skip", "data-testid": "og-skip-btn" }, form);
  const submitBtn = makeEl("button", { type: "submit", class: "btn-primary og-submit-btn", "data-og-submit": "", "data-testid": "og-submit", disabled: true }, form);
  form.append(errEl, choices, skipBtn, submitBtn);
  return { stage, form, dorsal, skipBtn, submitBtn };
}

function buildOrientResult(parent) {
  parent.children = [];
  const stage = makeEl("div", { class: "og-stage", "data-og-phase": "result", "data-row-id": "55" }, parent);
  parent.appendChild(stage);
  const nextBtn = makeEl("button", { type: "button", class: "btn-primary og-next-btn", "data-og-next": "", "data-testid": "og-next-btn" }, stage);
  stage.appendChild(nextBtn);
  return { stage, nextBtn };
}

let nowMs = 10000;
let tabCount = 0;
let tabBegins = 0;
let tabEnds = 0;
const fetches = [];
const docListeners = {};

const shell = makeEl("div", {
  id: "og-shell",
  "data-next-url": "/game/aspect/next/",
  "data-answer-url": "/game/aspect/answer/",
  "data-report-url": "/game/aspect/report/",
  "data-home-url": "/game/",
});
const card = makeEl("div", { id: "og-card" }, shell);
shell.appendChild(card);
let dom = buildOrientQuestion(card);
Object.defineProperty(card, "innerHTML", {
  set(html) {
    this._html = html;
    if (html === "__Q__") dom = buildOrientQuestion(card);
    else if (html === "__R__") dom = buildOrientResult(card);
    else card.children = [];
  },
  get() { return this._html || ""; },
});

const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise,
  Date: { now: () => nowMs },
  performance: { now: () => nowMs },
  matchMedia: () => ({ matches: false }),
  getComputedStyle: () => ({ display: "flex" }),
  beginTabLoading() { tabCount += 1; tabBegins += 1; },
  endTabLoading() { tabCount -= 1; tabEnds += 1; },
  fetch(url, opts) {
    const d = deferred();
    fetches.push({ url, opts, deferred: d });
    return d.promise;
  },
  document: {
    cookie: "",
    activeElement: null,
    getElementById(id) {
      if (id === "og-shell") return shell;
      if (id === "og-card") return card;
      return null;
    },
    createElement: (tag) => makeEl(tag),
    querySelector: (sel) => {
      if (sel === 'meta[name="csrf-token"]') return { content: "tok" };
      return null;
    },
    querySelectorAll: () => [],
    addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
  },
  addEventListener() {},
};
sandbox.window = sandbox;
vm.runInNewContext(orientSrc, sandbox);

function pressKey(key, target) {
  const ev = { key, target: target || shell, repeat: false, ctrlKey: false, metaKey: false, altKey: false, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
  (docListeners.keydown || []).forEach((fn) => fn(ev));
  return ev;
}

(async () => {
  // 1. Select dorsal and submit via Enter key -> spinner + aria-busy + beginTabLoading
  dom.dorsal.click();
  pressKey("Enter");
  const duringSubmit = {
    hasSpinner: Boolean(dom.submitBtn.querySelector(".og-btn-spinner")),
    ariaBusy: dom.submitBtn.getAttribute("aria-busy"),
    disabled: dom.submitBtn.disabled,
    tabCount,
  };
  fetches.shift().deferred.resolve({
    ok: true,
    status: 200,
    json: async () => ({ card: "__R__", result: { id: 55, verdict: "right", points: 10 } }),
  });
  await flushMicrotasks(8);
  // Result mounted -> prefetchPromise is in flight in fetches[0]
  const prefetchInFlight = fetches.length === 1;

  // 2. Press Enter on result card while prefetch is still pending -> spinner on og-next + tab loading
  nowMs += 1000;
  const nextBtn = dom.nextBtn;
  pressKey("Enter");
  const duringNext = {
    hasSpinner: Boolean(nextBtn.querySelector(".og-btn-spinner")),
    ariaBusy: nextBtn.getAttribute("aria-busy"),
    disabled: nextBtn.disabled,
    tabCount,
  };
  fetches.shift().deferred.resolve({
    ok: true,
    status: 200,
    json: async () => ({ card: "__Q__", q: { id: 56 } }),
  });
  await flushMicrotasks(8);

  // 3. Press X to skip -> spinner on og-skip-btn + aria-busy + beginTabLoading
  const skipBtn = dom.skipBtn;
  pressKey("x");
  const duringSkip = {
    hasSpinner: Boolean(skipBtn.querySelector(".og-btn-spinner")),
    ariaBusy: skipBtn.getAttribute("aria-busy"),
    disabled: skipBtn.disabled,
    tabCount,
  };
  fetches.shift().deferred.resolve({
    ok: true,
    status: 200,
    json: async () => ({ skipped: true, card: "__Q__" }),
  });
  await flushMicrotasks(8);

  console.log(JSON.stringify({
    duringSubmit,
    prefetchInFlight,
    duringNext,
    duringSkip,
    finalTabCount: tabCount,
    tabBegins,
    tabEnds,
  }));
})();
"""
        out = _run_node(harness, str(STATIC_JS / "orient_game.js"))

        self.assertTrue(out["duringSubmit"]["hasSpinner"])
        self.assertEqual(out["duringSubmit"]["ariaBusy"], "true")
        self.assertTrue(out["duringSubmit"]["disabled"])
        self.assertEqual(out["duringSubmit"]["tabCount"], 1)

        self.assertTrue(out["prefetchInFlight"])
        self.assertTrue(out["duringNext"]["hasSpinner"])
        self.assertEqual(out["duringNext"]["ariaBusy"], "true")
        self.assertTrue(out["duringNext"]["disabled"])
        self.assertEqual(out["duringNext"]["tabCount"], 1)

        self.assertTrue(out["duringSkip"]["hasSpinner"])
        self.assertEqual(out["duringSkip"]["ariaBusy"], "true")
        self.assertTrue(out["duringSkip"]["disabled"])
        self.assertEqual(out["duringSkip"]["tabCount"], 1)

        self.assertEqual(out["finalTabCount"], 0)
        self.assertEqual(out["tabBegins"], out["tabEnds"])
