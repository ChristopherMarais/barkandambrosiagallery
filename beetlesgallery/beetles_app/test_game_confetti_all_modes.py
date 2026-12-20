"""Comprehensive tests for beetle confetti celebrations across all 8 game modes and all 4 shells."""
import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import (
    fact_game,
    game_answer_review,
    game_views,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import (
    GameAnswer,
    GamePreference,
    GameRound,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
    OrientGameAnswer,
)
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer, MorphPartConsensus
from beetlesgallery.beetles_app.test_game import AFFINIS, GameCase

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
JS_DIR = BASE / "static" / "js"


class ConfettiShellAndTemplateTests(SimpleTestCase):
    def test_all_four_shell_templates_include_static_confetti_canvas_outside_fixed_shell(self):
        shells = (
            ("game_play.html", '<div id="game"'),
            ("orient_game.html", 'id="og-shell"'),
            ("morph_game.html", 'id="morph-game"'),
            ("fact_game.html", 'id="fact-game"'),
        )
        for name, shell_marker in shells:
            with self.subTest(template=name):
                html = (TEMPLATES / name).read_text(encoding="utf-8")
                self.assertIn(shell_marker, html)
                canvas_match = re.search(
                    r'<canvas\s+id="confetti"[^>]*z-index:120[^>]*></canvas>',
                    html,
                )
                self.assertIsNotNone(canvas_match, f"{name} missing static #confetti canvas at z-index:120")
                # Canvas must sit at top-level (depth 0) outside the fixed z-index:60 shell container
                content_block = html.split("{% block content %}", 1)[1].split("{% endblock %}", 1)[0]
                before_canvas = content_block[:content_block.index('id="confetti"')]
                open_divs = len(re.findall(r"<div\b", before_canvas))
                close_divs = len(re.findall(r"</div\s*>", before_canvas))
                self.assertEqual(
                    open_divs,
                    close_divs,
                    f"{name} placed #confetti inside an unclosed <div> (depth {open_divs - close_divs})",
                )
                self.assertIn("pointer-events:none", canvas_match.group(0))
                self.assertIn("position:fixed", canvas_match.group(0))

                # Script load order: BEETLE_LOGO_URL -> beetle_confetti.js -> game_confetti.js
                logo_pos = html.index("window.BEETLE_LOGO_URL")
                engine_pos = html.index("js/beetle_confetti.js")
                ctrl_pos = html.index("js/game_confetti.js")
                self.assertLess(logo_pos, engine_pos)
                self.assertLess(engine_pos, ctrl_pos)

    def test_history_checked_celebration_sets_beetle_logo_url(self):
        html = (TEMPLATES / "game_history.html").read_text(encoding="utf-8")
        self.assertIn("window.BEETLE_LOGO_URL", html)
        self.assertLess(html.index("window.BEETLE_LOGO_URL"), html.index("js/beetle_confetti.js"))

    def test_no_prose_dashes_introduced_in_confetti_scripts_or_shell_additions(self):
        for name in ("game_confetti.js", "beetle_confetti.js"):
            js = (JS_DIR / name).read_text(encoding="utf-8")
            with self.subTest(script=name):
                self.assertNotIn("\u2014", js)
                self.assertNotIn("\u2013", js)
                for literal in re.findall(r'"[^"\n]*"|\'[^\'\n]*\'', js):
                    self.assertNotIn(" - ", literal)

    def test_celebrate_points_supports_green_grey_blue_and_purple_palettes(self):
        self.assertIsNone(game_answer_review.celebrate_points(0))
        self.assertIsNone(game_answer_review.celebrate_points(-2.5))

        green_full = game_answer_review.celebrate_points(20, verified=True, complete=True)
        self.assertEqual(green_full["kind"], "validated")
        self.assertEqual(green_full["colour"], "green")

        green_partial = game_answer_review.celebrate_points(10, verified=True, complete=False)
        self.assertEqual(green_partial["kind"], "partial")
        self.assertEqual(green_partial["colour"], "green")

        blue_ai = game_answer_review.celebrate_points(10, verified=False, ai=True)
        self.assertEqual(blue_ai["kind"], "ai")
        self.assertEqual(blue_ai["colour"], "blue")

        both_ai_players = game_answer_review.celebrate_points(10, verified=False, ai=True, players=True)
        self.assertEqual(both_ai_players["kind"], "ai_players")
        self.assertEqual(both_ai_players["colour"], "blue purple")

        purple_players = game_answer_review.celebrate_points(10, verified=False, players=True)
        self.assertEqual(purple_players["kind"], "players")
        self.assertEqual(purple_players["colour"], "purple")

        grey_open = game_answer_review.celebrate_points(10, verified=False)
        self.assertEqual(grey_open["kind"], "partial")
        self.assertEqual(grey_open["colour"], "grey")


class ConfettiRuntimeNodeTests(SimpleTestCase):
    def test_real_beetle_and_game_confetti_engines_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        beetle_js = str((JS_DIR / "beetle_confetti.js").resolve())
        game_js = str((JS_DIR / "game_confetti.js").resolve())
        harness = r"""
const fs = require("fs");
const vm = require("vm");

function runEngineTest({ reducedMotion = false, throwPopover = false, hasDialog = false, staticCanvas = true }) {
  const rafQueue = [];
  const timers = [];
  const drawFills = [];
  let now = 1000;
  let popoverShown = 0;
  let popoverHidden = 0;
  let removedManaged = 0;

  function makeCanvas(id) {
    const attrs = {};
    const ctx = {
      globalAlpha: 1,
      shadowBlur: 0,
      shadowColor: "transparent",
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
      setTransform() {},
      clearRect() {},
      beginPath() {},
      ellipse() {},
      fill() { drawFills.push(this.fillStyle); },
      fillRect() { drawFills.push(this.fillStyle); },
      strokeRect() {},
      drawImage() {},
    };
    return {
      tagName: "CANVAS",
      id,
      width: 0,
      height: 0,
      style: {},
      dataset: {},
      isConnected: true,
      parentNode: null,
      attrs,
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k] || null; },
      removeAttribute(k) { delete attrs[k]; },
      matches(sel) { return sel === ":popover-open" && popoverShown > popoverHidden; },
      showPopover() {
        if (throwPopover) throw new Error("popover unsupported");
        popoverShown += 1;
      },
      hidePopover() { popoverHidden += 1; },
      getContext() { return ctx; },
    };
  }

  const body = {
    children: [],
    appendChild(el) {
      el.isConnected = true;
      el.parentNode = body;
      this.children.push(el);
      return el;
    },
    removeChild(el) {
      el.isConnected = false;
      el.parentNode = null;
      removedManaged += 1;
      return el;
    },
  };

  const confettiCanvas = staticCanvas ? makeCanvas("confetti") : null;
  if (confettiCanvas) body.appendChild(confettiCanvas);

  const sandbox = {
    console,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Date: { now: () => now },
    isFinite,
    innerWidth: 1280,
    innerHeight: 800,
    devicePixelRatio: 1,
    performance: { now: () => now },
    requestAnimationFrame(cb) {
      rafQueue.push(cb);
      return rafQueue.length;
    },
    setTimeout(fn, ms) {
      const id = timers.length + 1;
      timers.push({ id, fn, ms, cancelled: false });
      return id;
    },
    clearTimeout(id) {
      const t = timers.find((x) => x.id === id);
      if (t) t.cancelled = true;
    },
    document: {
      body,
      getElementById(id) {
        if (id === "confetti") return confettiCanvas;
        return body.children.find((c) => c.id === id) || null;
      },
      querySelector(sel) { return sel === "dialog[open]" && hasDialog ? {} : null; },
      createElement(tag) {
        return makeCanvas("");
      },
    },
    window: null,
  };
  sandbox.window = sandbox;
  sandbox.addEventListener = () => {};
  sandbox.matchMedia = (q) => ({ matches: q.includes("prefers-reduced-motion: reduce") && reducedMotion });

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
  vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sandbox);

  const GC = sandbox.window.GameConfetti;
  const BC = sandbox.window.beetleConfetti;

  const greenFired = GC.burst({ kind: "validated", size: 0.7, colour: "green" });
  const greyFired = GC.celebrateForPoints({ points: 10, verified: false });
  const blueFired = GC.celebrateForPoints({ points: 10, verified: false, ai: true });
  const purpleFired = GC.celebrateForPoints({ points: 10, verified: false, players: true });
  const bluePurpleFired = GC.celebrateForPoints({ points: 10, verified: false, ai: true, players: true });
  const levelFired = GC.forEvent({ kind: "level", colour: "#f59e0b" });
  const badgeFired = GC.forEvent({ kind: "badge", colour: "#22c55e" });
  const goalFired = GC.forEvent({ kind: "goal" });
  const milestoneFired = GC.forEvent({ kind: "milestone" });
  const noticeFired = GC.forEvent({ kind: "notice" });

  const activeCanvas = confettiCanvas || body.children.find((c) => c.id === GC.CANVAS_ID) || null;
  const runningBeforeEnd = activeCanvas ? BC.isRunning(activeCanvas) : false;

  // Trigger scheduled cleanup timer while animation is still active: must defer, not remove canvas
  const pendingBefore = timers.filter((t) => !t.cancelled);
  if (pendingBefore.length) {
    pendingBefore[pendingBefore.length - 1].fn();
  }
  const removedWhileRunning = removedManaged;

  // Step a single animation frame to draw pieces and verify palette colours
  if (rafQueue.length) {
    now += 16;
    rafQueue.shift()(now);
  }
  const hasGreen = drawFills.some((c) => ["#15803d", "#16a34a", "#22c55e"].includes(c));
  const hasGrey = drawFills.some((c) => ["#6b7280", "#9ca3af", "#4b5563"].includes(c));
  const hasBlue = drawFills.some((c) => ["#1d4ed8", "#2563eb", "#3b82f6"].includes(c));
  const hasPurple = drawFills.some((c) => ["#7e22ce", "#9333ea", "#a855f7"].includes(c));
  const hasGold = drawFills.some((c) => ["#ca8a04", "#eab308", "#facc15"].includes(c));

  // Advance clock past all piece lifetimes so rAF terminates cleanly
  now += 6000;
  while (rafQueue.length) {
    rafQueue.shift()(now);
  }
  const runningAfterEnd = activeCanvas ? BC.isRunning(activeCanvas) : false;
  const pendingAfter = timers.filter((t) => !t.cancelled);
  if (pendingAfter.length) {
    pendingAfter[pendingAfter.length - 1].fn();
  }

  return {
    greenFired,
    greyFired,
    blueFired,
    purpleFired,
    bluePurpleFired,
    levelFired,
    badgeFired,
    goalFired,
    milestoneFired,
    noticeFired,
    runningBeforeEnd,
    runningAfterEnd,
    removedWhileRunning,
    removedAfterEnd: removedManaged,
    popoverAttrAfterThrow: activeCanvas ? activeCanvas.getAttribute("popover") : null,
    popoverShown,
    popoverHidden,
    hasGreen,
    hasGrey,
    hasBlue,
    hasPurple,
    hasGold,
    drawCount: drawFills.length,
  };
}

console.log(JSON.stringify({
  normalStatic: runEngineTest({ reducedMotion: false, staticCanvas: true }),
  managedDeferred: runEngineTest({ reducedMotion: false, staticCanvas: false }),
  popoverFallback: runEngineTest({ reducedMotion: false, hasDialog: true, throwPopover: true, staticCanvas: true }),
  reduced: runEngineTest({ reducedMotion: true, staticCanvas: true }),
}));
"""
        proc = subprocess.run(
            [node, "-e", harness, beetle_js, game_js],
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(proc.stdout)

        ns = out["normalStatic"]
        for key in (
            "greenFired", "greyFired", "blueFired", "purpleFired", "bluePurpleFired",
            "levelFired", "badgeFired", "goalFired", "milestoneFired",
        ):
            self.assertTrue(ns[key], f"Expected {key} to fire")
        self.assertFalse(ns["noticeFired"])
        self.assertTrue(ns["runningBeforeEnd"])
        self.assertFalse(ns["runningAfterEnd"])
        self.assertTrue(ns["hasGreen"])
        self.assertTrue(ns["hasGrey"])
        self.assertTrue(ns["hasBlue"])
        self.assertTrue(ns["hasPurple"])
        self.assertTrue(ns["hasGold"])

        md = out["managedDeferred"]
        self.assertEqual(md["removedWhileRunning"], 0)
        self.assertEqual(md["removedAfterEnd"], 1)

        pf = out["popoverFallback"]
        self.assertIsNone(pf["popoverAttrAfterThrow"])

        red = out["reduced"]
        self.assertFalse(red["greenFired"])
        self.assertFalse(red["levelFired"])
        self.assertFalse(red["milestoneFired"])
        self.assertEqual(red["drawCount"], 0)

    def test_controllers_respect_explicit_null_celebrate_and_fire_for_events(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        # Verify source-level contract across all 4 shells for explicit null handling and milestone support
        orient_js = (JS_DIR / "orient_game.js").read_text(encoding="utf-8")
        morph_js = (JS_DIR / "morph_game.js").read_text(encoding="utf-8")
        fact_js = (JS_DIR / "fact_game.js").read_text(encoding="utf-8")
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")

        self.assertIn("res.data.celebrate === undefined", orient_js)
        self.assertIn('res.data.result.verdict !== "wrong"', orient_js)
        self.assertIn("body.celebrate === undefined", morph_js)
        self.assertIn("body.celebrate === undefined", fact_js)
        self.assertIn("data.celebrate === undefined", play_html)
        self.assertIn("payload.celebrate === undefined", play_html)
        self.assertIn('event.kind === "goal" || event.kind === "milestone"', play_html)

        # Syntax check every modified JS file
        for name in ("beetle_confetti.js", "game_confetti.js", "orient_game.js", "morph_game.js", "fact_game.js"):
            proc = subprocess.run(
                [node, "--check", str((JS_DIR / name).resolve())],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"Syntax error in {name}: {proc.stderr}")

    def test_embedded_morph_and_fact_hosts_and_all_modes_callbacks_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        morph_js = str((JS_DIR / "morph_game.js").resolve())
        fact_js = str((JS_DIR / "fact_game.js").resolve())
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")

        # Verify game_play.html wires mixedMorphHost, mixedFactHost, and submitOrient into confetti + toast
        self.assertIn('onAnswered: (payload, info) => onMixedExtraAnswered("morph", payload, info)', play_html)
        self.assertIn('onAnswered: (payload, info) => onMixedExtraAnswered("fact", payload, info)', play_html)
        self.assertIn("confetti(payload.celebrate.kind, payload.celebrate.size, payload.celebrate.colour);", play_html)
        self.assertIn("confetti(data.celebrate.kind, data.celebrate.size, data.celebrate.colour);", play_html)

        harness = r"""
const fs = require("fs");
const vm = require("vm");

function makeSimpleEl(tag, attrs = {}) {
  const listeners = {};
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: attrs.id || "",
    className: attrs.class || "",
    attrs: { ...attrs },
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
    hidden: false,
    disabled: false,
    scrollTop: 0,
    innerHTML: "",
    textContent: "",
    listeners,
    classList: {
      add() {},
      remove() {},
      toggle() {},
      contains() { return false; },
    },
    getAttribute(k) { return this.attrs[k] !== undefined ? String(this.attrs[k]) : null; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
    focus() {},
  };
  return el;
}

function makeSandbox(fetchPayload) {
  const sandbox = {
    console,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Date,
    Promise,
    Set,
    Map,
    URL,
    Event: function Event(t) { this.type = t; },
    FormData: class FormData {
      constructor(form) {
        this._m = new Map();
        if (form && form._fields) {
          for (const [k, v] of Object.entries(form._fields)) this._m.set(k, v);
        }
      }
      set(k, v) { this._m.set(k, String(v)); }
      get(k) { return this._m.has(k) ? this._m.get(k) : null; }
      getAll(k) { return this._m.has(k) ? [this._m.get(k)] : []; }
    },
    performance: { now: () => 5000 },
    setTimeout(fn) { fn(); return 1; },
    clearTimeout() {},
    requestAnimationFrame(fn) { fn(); return 1; },
    location: { origin: "https://example.org", pathname: "/game/play/mixed/", href: "https://example.org/game/play/mixed/" },
    matchMedia: () => ({ matches: false }),
    fetch: () => Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve(fetchPayload),
    }),
    document: {
      cookie: "csrftoken=tok123",
      getElementById() { return null; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      addEventListener() {},
      createElement: (tag) => makeSimpleEl(tag),
    },
    window: null,
  };
  sandbox.window = sandbox;
  sandbox.addEventListener = () => {};
  return sandbox;
}

async function runHostCase(scriptPath, globalName, formAttr, formFields, payload) {
  const sb = makeSandbox(payload);
  vm.createContext(sb);
  vm.runInContext(fs.readFileSync(scriptPath, "utf8"), sb);

  const hostEl = makeSimpleEl("div", { id: "mixed-extra" });
  const cardEl = makeSimpleEl("div", { id: "mixed-extra-inner" });
  const received = [];
  const host = sb.window[globalName].createHost({
    hostEl,
    cardEl,
    isActive: () => true,
    onAnswered: (p, info) => received.push({ payload: p, info }),
    onNext: () => {},
  });
  host.mountHtml("<div class='card'></div>");

  const form = makeSimpleEl("form", {
    [formAttr]: "answer",
    action: "https://example.org/game/answer/",
  });
  form._fields = formFields;
  if (globalName === "FactGameCard") {
    form.querySelector = (sel) => {
      if (sel === "input[name='pick']:checked") return { value: formFields.pick || "yes" };
      return null;
    };
  }
  // Ensure readyAt mash guard has elapsed
  const realDateNow = Date.now;
  sb.Date = { now: () => realDateNow() + 2000 };
  sb.performance = { now: () => 99999 };

  const submitFn = hostEl.listeners.submit[0];
  submitFn({ target: form, preventDefault() {}, submitter: null });
  await new Promise((r) => setImmediate(r));
  return received;
}

(async () => {
  const morphRes = await runHostCase(
    process.argv[1],
    "MorphGameCard",
    "data-mg",
    { id: "42", pick: "pin" },
    {
      card: "<div data-testid='mg-result'></div>",
      points: 5,
      celebrate: { kind: "validated", size: 0.47, colour: "green" },
      events: [{ kind: "milestone", title: "10 beetles", text: "That's a lot of beetles." }],
    }
  );
  const morphNullRes = await runHostCase(
    process.argv[1],
    "MorphGameCard",
    "data-mg",
    { id: "43", pick: "pin" },
    {
      card: "<div data-testid='mg-result'></div>",
      points: 2,
      celebrate: null,
      events: [],
    }
  );
  const factRes = await runHostCase(
    process.argv[2],
    "FactGameCard",
    "data-fg",
    { id: "77", pick: "opt:0" },
    {
      card: "<div data-testid='fg-result' data-fg-row-id='77'></div>",
      points: 45,
      celebrate: { kind: "players", size: 1.0, colour: "purple" },
      events: [{ kind: "level", title: "Level 2", text: "Larva", colour: "#f59e0b" }],
    }
  );
  console.log(JSON.stringify({ morphRes, morphNullRes, factRes }));
})();
"""
        proc = subprocess.run(
            [node, "-e", harness, morph_js, fact_js],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["morphRes"]), 1)
        self.assertEqual(data["morphRes"][0]["payload"]["celebrate"], {"kind": "validated", "size": 0.47, "colour": "green"})
        self.assertEqual(data["morphRes"][0]["payload"]["events"][0]["kind"], "milestone")
        self.assertFalse(data["morphRes"][0]["info"]["skipped"])

        self.assertEqual(len(data["morphNullRes"]), 1)
        self.assertIsNone(data["morphNullRes"][0]["payload"]["celebrate"])

        self.assertEqual(len(data["factRes"]), 1)
        self.assertEqual(data["factRes"][0]["payload"]["celebrate"], {"kind": "players", "size": 1.0, "colour": "purple"})
        self.assertEqual(data["factRes"][0]["payload"]["events"][0]["kind"], "level")
        self.assertFalse(data["factRes"][0]["info"]["skipped"])


class AllEightModesConfettiIntegrationTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        morph_game.clear_cache()
        self.client.force_login(self.user)
        GamePreference.objects.update_or_create(player=self.user, defaults={"granted_perks": ["all"]})

    def test_all_shells_and_submode_routes_render_confetti_canvas_and_scripts(self):
        src = KnowledgeSource.objects.create(
            source_id="src:all-modes-conf",
            kind="paper",
            citation="All Modes Confetti Paper (2026)",
            url="https://example.org/paper/all-modes-conf",
        )
        fact = KnowledgeFact.objects.create(
            fact_id="f:all-modes-conf-1",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-all-modes",
            label="Pinus strobus",
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=fact, source=src, supports=True, url="https://example.org/paper/all-modes-conf",
        )
        cache.clear()

        urls = [
            reverse("game_play", args=["mixed"]),
            reverse("game_play", args=["classify"]),
            reverse("game_play", args=["pair"]),
            reverse("game_play", args=["odd"]),
            reverse("game_play", args=["select"]),
            reverse("orient_game"),
            reverse("morph_game"),
            reverse("morph_locate_game"),
            reverse("morph_pair_game"),
            reverse("fact_game"),
        ]
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True):
            for url in urls:
                with self.subTest(url=url):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 200)
                    html = resp.content.decode("utf-8")
                    self.assertIn('<canvas id="confetti"', html)
                    self.assertIn("window.BEETLE_LOGO_URL", html)
                    self.assertIn("js/beetle_confetti.js", html)
                    self.assertIn("js/game_confetti.js", html)

    @override_settings(GAME_ROUND_SIZE=1)
    def test_classic_four_modes_celebrate_on_wins(self):
        # 1. Naming (classify)
        self.roi(self.t_affinis, validated=True)
        rnd, item = self.play("classify")
        res = self.post("game_answer", dict(AFFINIS, index=item["index"]), rnd.id).json()
        self.assertEqual(res["review"]["celebrate"]["colour"], "green")
        self.assertEqual(res["review"]["celebrate"]["kind"], "validated")

        # 2. Similarity (pair)
        self.roi(self.t_affinis, validated=True)
        self.roi(self.t_ferr, validated=True)
        rnd_p, item_p = self.play("pair")
        res_p = self.post("game_answer", {"index": item_p["index"], "pair_answer": "genus"}, rnd_p.id).json()
        self.assertEqual(res_p["review"]["celebrate"]["colour"], "green")

        # 3. Odd One Out (odd)
        r1 = self.roi(self.t_affinis, validated=True)
        r2 = self.roi(self.t_affinis, validated=True)
        r3 = self.roi(self.t_ferr, validated=True)
        r4 = self.roi(self.t_plat, validated=True)
        rnd_o = GameRound.objects.create(
            player=self.user,
            mode="odd",
            items=[{
                "mode": "odd",
                "a": str(r4.id),
                "b": None,
                "tiles": [str(r1.id), str(r2.id), str(r3.id), str(r4.id)],
                "rank": "subfamily",
                "group": {"subfamily": "Scolytinae"},
                "check": True,
                "step": 1,
            }],
        )
        res_o = self.post("game_answer", {"index": 0, "picks": [3]}, rnd_o.id).json()
        self.assertEqual(res_o["review"]["celebrate"]["colour"], "green")
        self.assertEqual(res_o["review"]["celebrate"]["kind"], "validated")

        # 4. Find Them All (select)
        rnd_s = GameRound.objects.create(
            player=self.user,
            mode="select",
            items=[{
                "mode": "select",
                "a": str(r1.id),
                "b": None,
                "tiles": [str(r1.id), str(r2.id), str(r3.id), str(r4.id)],
                "rank": "genus",
                "group": {"subfamily": "Scolytinae", "tribe": "Xyleborini", "genus": "Xyleborus"},
                "check": True,
                "step": 1,
            }],
        )
        res_s = self.post("game_answer", {"index": 0, "picks": [0, 1, 2]}, rnd_s.id).json()
        self.assertEqual(res_s["review"]["celebrate"]["colour"], "green")
        self.assertEqual(res_s["review"]["celebrate"]["kind"], "validated")

    def test_aspect_wrong_settled_open_and_skip_suppress_confetti(self):
        # Settle an open photo as dorsal via 3 other reliable players
        roi_settled = self.roi(self.t_affinis, validated=True)
        roi_settled.aspect = ""
        roi_settled.save(update_fields=["aspect"])
        for idx in range(3):
            voter = self.user.__class__.objects.create_user(username=f"orient_voter_{idx}", password="pw")
            OrientGameAnswer.objects.create(
                player=voter,
                beetle=roi_settled,
                kind=OrientGameAnswer.Kind.OPEN,
                expected="",
                choice="dorsal",
                points=1.0,
            )

        row_wrong_open = OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi_settled,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
        )
        res = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": row_wrong_open.pk, "choice": "ventral", "seconds": 2}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["result"]["verdict"], "wrong")
        self.assertIsNone(body["celebrate"])

        # Skip must also explicitly include celebrate: None
        roi_skip = self.roi(self.t_ferr, validated=True)
        row_skip = OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi_skip,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
        )
        res_skip = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": row_skip.pk, "choice": "skip", "seconds": 1}),
            content_type="application/json",
        )
        self.assertEqual(res_skip.status_code, 200)
        self.assertIn("celebrate", res_skip.json())
        self.assertIsNone(res_skip.json()["celebrate"])

    def test_morphology_map_and_picker_celebrate_rules_and_badges_and_late_level(self):
        roi_a = self.roi(self.t_affinis, validated=True)
        roi_b = self.roi(self.t_ferr, validated=True)
        roi_c = self.roi(self.t_plat, validated=True)

        # Seed a prior Classic GameAnswer so source="morph" bug would previously break morph1 badge!
        old_rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        GameAnswer.objects.create(
            round=old_rnd, player=self.user, mode="classify", index=0, roi=roi_a, **AFFINIS,
        )

        # 5a. Morphology Map: verified pin_check hit -> green validated + morph1 badge event!
        MorphPartConsensus.objects.create(
            beetle_id=str(roi_a.id),
            body_part="pronotum",
            body_region="thorax",
            subject=f"species:{self.t_affinis.valid_species_id}",
            x=0.5,
            y=0.5,
            settled=True,
            curator_verified=True,
        )
        row_map_hit = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-map-hit",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            beetle_id=str(roi_a.id),
            body_part="pronotum",
            body_region="thorax",
            pin_check=True,
            shown={"mode": "pin", "needs_pin": True, "body_part_display": "pronotum"},
        )
        res_hit = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row_map_hit.pk), "pin_x": "0.5", "pin_y": "0.5", "seconds": "3"},
        )
        self.assertEqual(res_hit.status_code, 200)
        body_hit = res_hit.json()
        self.assertEqual(body_hit["celebrate"]["kind"], "validated")
        self.assertEqual(body_hit["celebrate"]["colour"], "green")
        badge_titles = [ev["title"] for ev in body_hit["events"] if ev.get("kind") == "badge"]
        self.assertIn("First trait", badge_titles)

        # 5b. Morphology Map: solo open pin (no peer agreement yet) -> grey confetti
        row_map_open = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-map-open",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            subject=f"species:{self.t_ferr.valid_species_id}",
            beetle_id=str(roi_b.id),
            body_part="declivity",
            body_region="elytra",
            pin_check=False,
            shown={"mode": "pin", "needs_pin": True, "body_part_display": "declivity"},
        )
        res_open = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row_map_open.pk), "pin_x": "0.4", "pin_y": "0.6", "seconds": "3"},
        )
        self.assertEqual(res_open.status_code, 200)
        body_open = res_open.json()
        self.assertGreater(body_open["points"], 0)
        self.assertEqual(body_open["celebrate"]["colour"], "grey")

        # 6a. Morphology Picker: partial multi-select (2 right + 1 wrong -> net +10, right=None) MUST be green partial!
        shown_multi = {
            "format": MorphGameAnswer.Format.MATCH_BEETLE,
            "target_slots": [0, 1],
            "body_part_display": "pronotum",
            "character_label": "shape",
            "recorded_state": "rounded",
            "slots": [
                {"beetle_id": str(roi_a.id), "species_id": self.t_affinis.valid_species_id, "species_name": "Xyleborus affinis", "state": "rounded"},
                {"beetle_id": str(roi_b.id), "species_id": self.t_ferr.valid_species_id, "species_name": "Xyleborus ferrugineus", "state": "rounded"},
                {"beetle_id": str(roi_c.id), "species_id": self.t_plat.valid_species_id, "species_name": "Platypus", "state": "elongate"},
            ],
        }
        row_picker_partial = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-picker-partial",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            body_region="thorax",
            shown=shown_multi,
        )
        res_part = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row_picker_partial.pk), "pick_slots": ["0", "1", "2"], "seconds": "4"},
        )
        self.assertEqual(res_part.status_code, 200)
        body_part = res_part.json()
        self.assertGreater(body_part["points"], 0)
        self.assertEqual(body_part["celebrate"]["kind"], "partial")
        self.assertEqual(body_part["celebrate"]["colour"], "green")

        # 6b. Morphology Picker: full multi-select (all targets, 0 wrong) -> green validated!
        row_picker_full = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-picker-full",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            body_region="thorax",
            shown=shown_multi,
        )
        # Prime cached shown level lower than current level to verify _late_level_events fires in Morphology
        cache.set(game_views.LEVEL_SHOWN.format(self.user.pk), 1, 3600)
        with mock.patch("beetlesgallery.beetles_app.game_rewards.progress") as mock_prog:
            mock_prog.return_value = {
                "today": 5, "goal": 20, "goal_met": False, "streak": 1, "total": 5,
                "level": 2, "level_name": "Larva", "level_progress": 0.2,
                "perks": ["odd_one_out", "fact_check", "choose_game"], "rank": "subfamily", "next": 150,
            }
            res_full = self.client.post(
                reverse("morph_game_answer"),
                {"id": str(row_picker_full.pk), "pick_slots": ["0", "1"], "seconds": "4"},
            )
        self.assertEqual(res_full.status_code, 200)
        body_full = res_full.json()
        self.assertEqual(body_full["celebrate"]["kind"], "validated")
        self.assertEqual(body_full["celebrate"]["colour"], "green")
        self.assertTrue(any(ev.get("kind") == "level" for ev in body_full["events"]))

    def test_fact_check_open_purple_recall_green_disagreement_none_and_late_level(self):
        src = KnowledgeSource.objects.create(
            source_id="src:fc-modes-conf",
            kind="paper",
            citation="Fact Check Confetti Study (2026)",
            url="https://example.org/paper/fc-modes-conf",
        )
        open_fact = KnowledgeFact.objects.create(
            fact_id="f:fc-open-1",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-fc-open",
            label="Pinus taeda",
            level="low",
            by_people=False,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=open_fact, source=src, supports=True, url="https://example.org/paper/fc-modes-conf",
        )
        shown_open = {
            "name": "Xyleborus affinis",
            "citation": src.citation,
            "where": "p. 2",
            "link": src.url,
            "source_kind": "paper",
            "statement": {"label": "Pinus taeda", "target": "gbif:host-fc-open", "group": "", "text": "Pinus taeda"},
        }
        row_open = FactGameAnswer.objects.create(
            player=self.user,
            question="q-fc-open",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.REAL,
            fact_id=open_fact.fact_id,
            subject=open_fact.subject,
            section="hosts",
            predicate="has_host",
            source_id=src.source_id,
            shown=shown_open,
        )
        cache.set(game_views.LEVEL_SHOWN.format(self.user.pk), 1, 3600)
        with mock.patch("beetlesgallery.beetles_app.game_rewards.progress") as mock_prog:
            mock_prog.return_value = {
                "today": 3, "goal": 20, "goal_met": False, "streak": 1, "total": 3,
                "level": 2, "level_name": "Larva", "level_progress": 0.4,
                "perks": ["odd_one_out", "fact_check", "choose_game"], "rank": "subfamily", "next": 150,
            }
            res_open = self.client.post(
                reverse("fact_game_answer"),
                {"id": str(row_open.pk), "pick": "yes", "seconds": "5"},
            )
        self.assertEqual(res_open.status_code, 200)
        body_open = res_open.json()
        self.assertGreater(body_open["points"], 0)
        self.assertEqual(body_open["celebrate"]["kind"], "partial")
        self.assertEqual(body_open["celebrate"]["colour"], "grey")
        self.assertTrue(any(ev.get("kind") == "level" for ev in body_open["events"]))

        # Recall check answered correctly -> green validated
        settled_fact = KnowledgeFact.objects.create(
            fact_id="f:fc-recall-1",
            subject=f"species:{self.t_ferr.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-fc-recall",
            label="Picea abies",
            level="high",
            by_people=True,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=settled_fact, source=src, supports=True, url="https://example.org/paper/fc-modes-conf",
        )
        row_recall = FactGameAnswer.objects.create(
            player=self.user,
            question="q-fc-recall",
            round=2,
            source_shown=False,
            kind=FactGameAnswer.Kind.SETTLED,
            fact_id=settled_fact.fact_id,
            subject=settled_fact.subject,
            section="hosts",
            predicate="has_host",
            source_id=src.source_id,
            shown={
                **shown_open,
                "name": "Xyleborus ferrugineus",
                "statement": {"label": "Picea abies", "target": "gbif:host-fc-recall", "group": "", "text": "Picea abies"},
            },
        )
        res_recall = self.client.post(
            reverse("fact_game_answer"),
            {"id": str(row_recall.pk), "pick": "yes", "seconds": "3"},
        )
        self.assertEqual(res_recall.status_code, 200)
        body_recall = res_recall.json()
        self.assertGreater(body_recall["points"], 0)
        self.assertEqual(body_recall["celebrate"]["kind"], "validated")
        self.assertEqual(body_recall["celebrate"]["colour"], "green")

        # Settled non-check statement where reader disagrees (right=False, positive work points) -> no confetti
        disagreed_fact = KnowledgeFact.objects.create(
            fact_id="f:fc-disagree-1",
            subject=f"species:{self.t_plat.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-fc-disagree",
            label="Abies alba",
            level="low",
            by_people=False,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=disagreed_fact, source=src, supports=True, url="https://example.org/paper/fc-modes-conf",
        )
        row_disagree = FactGameAnswer.objects.create(
            player=self.user,
            question="q-fc-disagree",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.REAL,
            fact_id=disagreed_fact.fact_id,
            subject=disagreed_fact.subject,
            section="hosts",
            predicate="has_host",
            source_id=src.source_id,
            shown={
                **shown_open,
                "name": "Platypus",
                "statement": {"label": "Abies alba", "target": "gbif:host-fc-disagree", "group": "", "text": "Abies alba"},
            },
        )
        # Seed proven readers who already settled this statement as "yes" so answering "absent" disagrees (right=False)
        from beetlesgallery.beetles_app.fact_game_models import FactGameReader
        for idx in range(3):
            reader = self.user.__class__.objects.create_user(username=f"fc_proven_{idx}", password="pw")
            FactGameReader.objects.create(player=reader, proven=True, checks=12, checks_right=12, answers=12)
            FactGameAnswer.objects.create(
                player=reader,
                question="q-fc-disagree",
                round=1,
                source_shown=True,
                kind=FactGameAnswer.Kind.REAL,
                fact_id=disagreed_fact.fact_id,
                subject=disagreed_fact.subject,
                section="hosts",
                predicate="has_host",
                source_id=src.source_id,
                choice=FactGameAnswer.Choice.YES,
                shown=row_disagree.shown,
            )
        res_disagree = self.client.post(
            reverse("fact_game_answer"),
            {"id": str(row_disagree.pk), "pick": "absent", "seconds": "4"},
        )
        self.assertEqual(res_disagree.status_code, 200)
        body_disagree = res_disagree.json()
        self.assertGreater(body_disagree["points"], 0)
        self.assertIsNone(body_disagree["celebrate"])

        # Skip on Fact Check -> celebrate is None
        row_skip = FactGameAnswer.objects.create(
            player=self.user,
            question="q-fc-skip",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.REAL,
            fact_id=open_fact.fact_id,
            subject=open_fact.subject,
            section="hosts",
            predicate="has_host",
            source_id=src.source_id,
            shown=shown_open,
        )
        with mock.patch.object(fact_game, "next_question", return_value=None):
            res_skip = self.client.post(
                reverse("fact_game_answer"),
                {"id": str(row_skip.pk), "pick": "skip", "seconds": "1"},
            )
        self.assertEqual(res_skip.status_code, 200)
        self.assertIsNone(res_skip.json()["celebrate"])
