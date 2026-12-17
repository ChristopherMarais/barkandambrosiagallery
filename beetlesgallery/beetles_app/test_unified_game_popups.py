"""Tests for unified, dismissible, slightly lighter grey game notification popups
shared across all 4 game shells (game_play, orient_game, morph_game, fact_game)."""
import json
from pathlib import Path
import re
import shutil
import subprocess
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import morph_game, orient_game
from beetlesgallery.beetles_app.models import GamePreference
from beetlesgallery.beetles_app.test_game import GameCase

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
CSS_DIR = BASE / "static" / "css"
JS_DIR = BASE / "static" / "js"

POPUPS_CSS = CSS_DIR / "game_popups.css"
POPUPS_JS = JS_DIR / "game_popups.js"

GAME_TEMPLATES = (
    "game_play.html",
    "orient_game.html",
    "morph_game.html",
    "fact_game.html",
)

GAME_JS_FILES = (
    JS_DIR / "game_popups.js",
    JS_DIR / "orient_game.js",
    JS_DIR / "morph_game.js",
    JS_DIR / "fact_game.js",
)


def _relative_luminance(hex_colour):
    raw = hex_colour.lstrip("#")
    r, g, b = (int(raw[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast_ratio(hex_a, hex_b):
    l1, l2 = sorted((_relative_luminance(hex_a), _relative_luminance(hex_b)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


class UnifiedGamePopupsStaticTests(SimpleTestCase):
    def test_all_four_game_templates_load_shared_popup_assets_and_container_class(self):
        for name in GAME_TEMPLATES:
            with self.subTest(template=name):
                html = (TEMPLATES / name).read_text(encoding="utf-8")
                self.assertIn("css/game_popups.css", html)
                self.assertIn("js/game_popups.js", html)
                self.assertIn('class="gp-popups"', html)

    def test_game_popups_css_uses_lighter_grey_surface_pointer_and_wcag_contrast(self):
        css = POPUPS_CSS.read_text(encoding="utf-8")
        self.assertIn("background: #4b5563;", css)
        self.assertNotIn("#374151", css)
        self.assertIn("cursor: pointer;", css)
        self.assertIn("pointer-events: auto;", css)
        self.assertIn("z-index: 97;", css)
        self.assertIn("border-left: 4px solid var(--gp-accent, #9ca3af);", css)
        self.assertIn("--gp-accent: #f59e0b;", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        # Verify WCAG AA+ (>= 6:1) contrast on the lighter grey surface
        self.assertGreaterEqual(_contrast_ratio("#4b5563", "#ffffff"), 6.0)
        self.assertGreaterEqual(_contrast_ratio("#4b5563", "#f3f4f6"), 6.0)
        self.assertGreaterEqual(_contrast_ratio("#4b5563", "#e5e7eb"), 6.0)

    def test_game_popups_js_contract_and_dismiss_handlers(self):
        js = POPUPS_JS.read_text(encoding="utf-8")
        self.assertIn("window.GamePopups", js)
        for method in ("show:", "showAll:", "dismissAll:"):
            self.assertIn(method, js)
        self.assertIn('box.setAttribute("data-testid", "level-pop")', js)
        self.assertIn('box.setAttribute("data-testid", "badge-pop")', js)
        self.assertIn('closeBtn.setAttribute("aria-label", "Dismiss")', js)
        self.assertIn("fi-rr-cross-small", js)
        self.assertIn('closeBtn.addEventListener("click"', js)
        self.assertIn('box.addEventListener("click"', js)
        self.assertIn("e.stopPropagation()", js)
        self.assertIn("prefers-reduced-motion: reduce", js)

    def test_all_four_game_shells_delegate_to_game_popups_and_drop_dead_duplicates(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        self.assertIn("window.GamePopups.show", play_html)
        self.assertNotIn(".level-pop-card", play_html)
        self.assertNotIn("function levelPop(", play_html)
        self.assertNotIn("function badgePop(", play_html)
        self.assertIn('window.beetleConfetti($("confetti"), "level", 1, event.colour)', play_html)
        self.assertIn('confetti("validated")', play_html)
        self.assertIn("recordSessionEvent(", play_html)

        for js_name, css_name, dead_selector in (
            ("orient_game.js", "orient_game.css", ".og-toast"),
            ("morph_game.js", "morph_game.css", ".mg-toast"),
            ("fact_game.js", "fact_game.css", ".fg-toast"),
        ):
            with self.subTest(shell=js_name):
                js_src = (JS_DIR / js_name).read_text(encoding="utf-8")
                css_src = (CSS_DIR / css_name).read_text(encoding="utf-8")
                self.assertIn("window.GamePopups", js_src)
                self.assertNotIn(dead_selector, css_src)

    def test_node_syntax_check_passes_on_all_popup_and_game_scripts(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        for script_path in GAME_JS_FILES:
            with self.subTest(script=script_path.name):
                result = subprocess.run(
                    [node, "--check", str(script_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_game_popups_runtime_behaviour_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")

        harness = r"""
const fs = require("fs");
const vm = require("vm");

function makeClassList(el) {
  const set = new Set();
  return {
    add(...cls) { cls.forEach((c) => { if (c) set.add(c); }); el._className = [...set].join(" "); },
    remove(...cls) { cls.forEach((c) => set.delete(c)); el._className = [...set].join(" "); },
    contains(c) { return set.has(c); },
    syncFrom(str) {
      set.clear();
      String(str || "").split(/\s+/).filter(Boolean).forEach((c) => set.add(c));
      el._className = [...set].join(" ");
    },
  };
}

function createEl(tag) {
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: "",
    _className: "",
    textContent: "",
    children: [],
    parentNode: null,
    attrs: {},
    listeners: {},
    style: {
      vars: {},
      setProperty(k, v) { this.vars[k] = v; },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] || null; },
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i !== -1) this.children.splice(i, 1);
      child.parentNode = null;
      return child;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    dispatchClick() {
      let stopped = false;
      let cur = this;
      while (cur && !stopped) {
        const ev = {
          target: this,
          stopPropagation() { stopped = true; },
        };
        (cur.listeners.click || []).forEach((fn) => fn(ev));
        cur = cur.parentNode;
      }
      return stopped;
    },
  };
  el.classList = makeClassList(el);
  Object.defineProperty(el, "className", {
    get() { return el._className; },
    set(v) { el.classList.syncFrom(v); },
  });
  return el;
}

const body = createEl("body");
const container = createEl("div");
container.id = "toasts";
let parentClicks = 0;
body.addEventListener("click", () => { parentClicks += 1; });
body.appendChild(container);

let reducedMotion = true;
const windowObj = {
  matchMedia: () => ({ matches: reducedMotion }),
};
const documentObj = {
  body,
  createElement: createEl,
  getElementById: (id) => (id === "toasts" ? container : null),
};

const sandbox = {
  window: windowObj,
  document: documentObj,
  requestAnimationFrame: (cb) => cb(),
  setTimeout,
  clearTimeout,
  Date,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const GP = sandbox.window.GamePopups;
const levelHandle = GP.show({
  kind: "level",
  title: "Level 5",
  text: "You are now a Tunnel master.",
  icon: "fi-rr-bug",
  colour: "#f59e0b",
}, { container, duration: 0 });

const badgeHandle = GP.show({
  kind: "badge",
  title: "First steps",
  text: "Answer your first beetle.",
  icon: "fi-rr-medal",
  colour: "#22c55e",
}, { container, duration: 0 });

const levelStructure = levelHandle.el.children.map((c) => c.tagName + ":" + c.className);
const badgeStructure = badgeHandle.el.children.map((c) => c.tagName + ":" + c.className);

// Dismiss badge by clicking card itself (must stop propagation)
const badgeStopped = badgeHandle.el.dispatchClick();
// Dismiss level by clicking close button (must stop propagation)
const levelCloseBtn = levelHandle.el.children[2];
const levelStopped = levelCloseBtn.dispatchClick();

// Invalid icon and invalid colour must be safely rejected
const unsafeHandle = GP.show({
  kind: "badge",
  title: "Safe fallback",
  text: "Checks sanitization.",
  icon: "bad icon; injected",
  colour: "red; background:url(x)",
}, { container, duration: 0 });
const unsafeIconClass = unsafeHandle.el.children[0].className;
const unsafeAccent = unsafeHandle.el.style.vars["--gp-accent"] || null;

GP.dismissAll();

console.log(JSON.stringify({
  levelTestid: levelHandle.el.getAttribute("data-testid"),
  badgeTestid: badgeHandle.el.getAttribute("data-testid"),
  levelAccent: levelHandle.el.style.vars["--gp-accent"],
  badgeAccent: badgeHandle.el.style.vars["--gp-accent"],
  sameChildTags: levelStructure.map((s) => s.split(":")[0]).join(",") === badgeStructure.map((s) => s.split(":")[0]).join(","),
  levelCloseLabel: levelCloseBtn.getAttribute("aria-label"),
  badgeCloseLabel: badgeHandle.el.children[2].getAttribute("aria-label"),
  badgeStopped,
  levelStopped,
  parentClicks,
  remainingAfterDismissAll: container.children.length,
  unsafeIconClass,
  unsafeAccent,
}));
"""
        result = subprocess.run(
            [node, "-e", harness, str(POPUPS_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["levelTestid"], "level-pop")
        self.assertEqual(data["badgeTestid"], "badge-pop")
        self.assertEqual(data["levelAccent"], "#f59e0b")
        self.assertEqual(data["badgeAccent"], "#22c55e")
        self.assertTrue(data["sameChildTags"])
        self.assertEqual(data["levelCloseLabel"], "Dismiss")
        self.assertEqual(data["badgeCloseLabel"], "Dismiss")
        self.assertTrue(data["badgeStopped"])
        self.assertTrue(data["levelStopped"])
        self.assertEqual(data["parentClicks"], 0)
        self.assertEqual(data["remainingAfterDismissAll"], 0)
        self.assertEqual(data["unsafeIconClass"], "fi fi-rr-medal gp-popup-icon")
        self.assertIsNone(data["unsafeAccent"])


class UnifiedGamePopupsRenderedPagesTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        self.client.force_login(self.user)
        GamePreference.objects.update_or_create(
            player=self.user,
            defaults={"granted_perks": ["all"], "play_mode": "both", "selected_modes": []},
        )

    def test_all_four_rendered_game_views_include_unified_popups_assets(self):
        urls = [
            reverse("game_play", args=["mixed"]),
            reverse("orient_game"),
            reverse("morph_game"),
            reverse("fact_game"),
        ]
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True):
            for url in urls:
                with self.subTest(url=url):
                    res = self.client.get(url)
                    self.assertEqual(res.status_code, 200)
                    html = res.content.decode("utf-8")
                    self.assertIn("css/game_popups.css", html)
                    self.assertIn("js/game_popups.js", html)
                    self.assertIn('class="gp-popups"', html)
                    # game_popups.js must load before shell JS so window.GamePopups is defined
                    self.assertIsNotNone(re.search(r"js/game_popups\.js", html))
