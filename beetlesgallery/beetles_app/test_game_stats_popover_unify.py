"""Tests for the unified non-blocking header stats popover across all 4 game shells:
game_play.html (Classic / All modes), orient_game.html (Aspect),
morph_game.html (Morphology), and fact_game.html (Fact Check).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import fact_game, morph_game, orient_game
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.knowledge_models import (
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
)
from beetlesgallery.beetles_app.models import GamePreference, OrientGameAnswer
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer
from beetlesgallery.beetles_app.test_auth_and_theme_rules import _find_prose_dash_lines
from beetlesgallery.beetles_app.test_game import GameCase

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
STATIC_JS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js"
STATIC_CSS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "css"
TEMPLATE_PROSE_DASH_RE = re.compile(r"[\u2014\u2013]|&mdash;| - ")
JS_CSS_DASH_RE = re.compile(r"[\u2014\u2013]|&mdash;")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class StatsPopoverStaticTests(SimpleTestCase):
    """Static verification of shared assets, clean copy, and removal of blocking history dialogs."""

    def test_shared_popover_assets_exist_and_have_no_prose_dashes(self):
        tpl_path = TEMPLATES / "includes" / "game_progress_popover.html"
        self.assertTrue(tpl_path.is_file(), f"Missing asset: {tpl_path}")
        tpl_text = _read(tpl_path)
        self.assertIsNone(TEMPLATE_PROSE_DASH_RE.search(tpl_text))
        self.assertEqual(_find_prose_dash_lines(tpl_text), [])

        for path in (STATIC_CSS / "game_progress_popover.css", STATIC_JS / "game_progress_popover.js"):
            with self.subTest(asset=path.name):
                self.assertTrue(path.is_file(), f"Missing asset: {path}")
                text = _read(path)
                self.assertIsNone(JS_CSS_DASH_RE.search(text), f"Em/en dash found in {path.name}")
                self.assertEqual(_find_prose_dash_lines(text), [])

    def test_no_blocking_history_dialogs_or_mutation_observers_remain(self):
        for rel in ("orient_game.html", "morph_game.html", "fact_game.html"):
            html = _read(TEMPLATES / rel)
            with self.subTest(template=rel):
                self.assertIn("css/game_progress_popover.css", html)
                self.assertIn("js/game_progress_popover.js", html)
                self.assertIn('include "beetles/includes/game_progress_popover.html"', html)
                self.assertNotIn("mg-history-dialog", html)
                self.assertNotIn("fg-history-dialog", html)
                self.assertNotIn('data-info-dialog-open="fg-history-dialog"', html)
                self.assertIn('aria-controls="progress-pop"', html)
                self.assertIn('aria-haspopup="true"', html)
                self.assertIn('aria-expanded="false"', html)
                self.assertIn("fi-rr-stats", html)

        play_html = _read(TEMPLATES / "game_play.html")
        self.assertIn("css/game_progress_popover.css", play_html)
        self.assertIn('id="progress-btn"', play_html)
        self.assertIn('id="progress-pop"', play_html)
        self.assertIn('aria-controls="progress-pop"', play_html)

        for js_name in ("game_progress_popover.js", "orient_game.js", "morph_game.js", "fact_game.js", "game_exit_modal.js"):
            js = _read(STATIC_JS / js_name)
            with self.subTest(script=js_name):
                self.assertNotIn("MutationObserver", js)
                self.assertNotIn("openHistoryDialog", js)
                self.assertNotIn("mg-history-dialog", js)
                self.assertNotIn("fg-history-dialog", js)
                self.assertIsNone(JS_CSS_DASH_RE.search(js))
                self.assertEqual(_find_prose_dash_lines(js), [])


class StatsPopoverRenderedAndApiTests(GameCase):
    """Live rendered verification and AJAX progress payload checks across all 4 game shells."""

    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        morph_game.clear_cache()
        GamePreference.objects.update_or_create(
            player=self.user,
            defaults={"granted_perks": ["morphology", "fact_check"]},
        )

    def _seed_synthetic(self):
        roi = self.roi(taxon=self.t_affinis, validated=True)
        roi.aspect = "dorsal"
        roi.save(update_fields=["aspect"])

        src = KnowledgeSource.objects.create(
            source_id="src:pop-unify-1",
            kind="paper",
            citation="Synthetic Popover Unify Study (2026)",
            url="https://example.org/pop-unify/1",
        )
        for idx, host in enumerate(("Host alpha", "Host beta"), start=1):
            fact = KnowledgeFact.objects.create(
                fact_id=f"f:pop-host-{idx}",
                subject=f"species:{self.t_affinis.valid_species_id}",
                section="hosts",
                predicate="has_host",
                target=f"gbif:pop-{idx}",
                label=host,
                in_release=True,
            )
            KnowledgeEvidence.objects.create(
                fact=fact,
                source=src,
                supports=True,
                url="https://example.org/pop-unify/1",
            )
        KnowledgeFact.objects.create(
            fact_id="f:pop-morph-1",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="traits",
            predicate="has_character_state",
            target="pronotum.shape",
            label="convex",
            group="pronotum",
            region="thorax",
            aspect="shape",
            statement="pronotum shape: convex",
            level="medium",
            in_release=True,
        )
        cache.clear()
        orient_game.clear_cache()
        morph_game.clear_cache()

    def test_all_four_shells_render_unified_non_blocking_popover(self):
        self._seed_synthetic()
        self.client.force_login(self.user)

        shells = [
            ("game_play", reverse("game_play", args=["mixed"]), "progress-btn", None),
            ("orient_game", reverse("orient_game"), "og-progress-btn", None),
            ("morph_game", reverse("morph_game"), "mg-history-btn", "mg-stats"),
            ("fact_game", reverse("fact_game"), "fg-history-btn", "fg-reading"),
        ]

        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            for name, url, btn_id, mode_container_id in shells:
                with self.subTest(shell=name):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 200)
                    html = resp.content.decode("utf-8")

                    self.assertIn(f'id="{btn_id}"', html)
                    self.assertIn('aria-controls="progress-pop"', html)
                    self.assertIn('id="progress-pop"', html)
                    self.assertIn('data-testid="progress-pop"', html)
                    self.assertNotIn("<dialog id=\"progress-pop\"", html)
                    self.assertNotIn('id="mg-history-dialog"', html)
                    self.assertNotIn('id="fg-history-dialog"', html)

                    # Core session progress UI present in all 4 shells
                    for marker in (
                        'id="level-chip"',
                        'data-testid="progress-level-bar"',
                        'data-testid="session-metrics"',
                        ">Session</span>",
                        ">Today</span>",
                        ">Streak</span>",
                        'id="combo"',
                        'data-testid="session-achievements"',
                        'data-testid="progress-dot"',
                    ):
                        self.assertIn(marker, html)

                    if name != "game_play":
                        # Server-rendered initial level and points
                        self.assertIn("Level 1", html)
                        self.assertIn("points", html)

                    self.assertNotIn("Full report", html)
                    self.assertNotIn(f'href="{reverse("game_report")}"', html)

                    if mode_container_id:
                        pop_idx = html.index('id="progress-pop"')
                        mode_idx = html.index(f'id="{mode_container_id}"')
                        self.assertLess(pop_idx, mode_idx)
                        if mode_container_id == "mg-stats":
                            self.assertIn('data-testid="mg-mode-stats-section"', html)
                            self.assertIn("Morphology stats &amp; history", html)
                        elif mode_container_id == "fg-reading":
                            self.assertIn('data-testid="fg-mode-stats-section"', html)
                            self.assertIn("Reading stats &amp; history", html)

    def test_answer_endpoints_return_full_level_and_mode_stats_payloads(self):
        self._seed_synthetic()
        self.client.force_login(self.user)

        # 1. Aspect (orient_game_answer)
        self.client.get(reverse("orient_game"))
        orient_row = OrientGameAnswer.objects.filter(player=self.user, choice="").latest("pk")
        orient_res = self.client.post(
            reverse("orient_game_answer"),
            json.dumps({"id": orient_row.pk, "choice": "dorsal", "seconds": 3}),
            content_type="application/json",
        )
        self.assertEqual(orient_res.status_code, 200, orient_res.content)
        orient_body = orient_res.json()
        for key in ("level", "level_name", "level_icon", "score", "next_at", "level_progress", "level_pct", "today", "goal", "goal_met", "streak"):
            self.assertIn(key, orient_body["chip"])

        # 2. Morphology (morph_game_answer)
        self.client.get(reverse("morph_game"))
        morph_row = MorphGameAnswer.objects.filter(player=self.user, choice="").latest("pk")
        if morph_row.format == MorphGameAnswer.Format.CHECK_PHOTO:
            morph_post = {"id": morph_row.pk, "pick": "pin", "pin_x": "0.5", "pin_y": "0.5", "seconds": "4"}
            if (morph_row.shown or {}).get("mode") == "pin_review":
                morph_post = {"id": morph_row.pk, "pick": "pin_slot:0", "seconds": "4"}
        else:
            morph_post = {"id": morph_row.pk, "pick_slots": ["0"], "seconds": "4"}
        morph_res = self.client.post(reverse("morph_game_answer"), morph_post)
        self.assertEqual(morph_res.status_code, 200, morph_res.content)
        morph_body = morph_res.json()
        self.assertIn("stats", morph_body)
        self.assertIn("mg-totals", morph_body["stats"])
        for key in ("level", "level_name", "level_icon", "score", "next_at", "level_progress", "level_pct", "today", "goal", "goal_met", "streak"):
            self.assertIn(key, morph_body["progress"])

        # 3. Fact Check (fact_game_answer): deterministically draw a real fact (matching test_fact_game_pages.draws(REAL))
        with mock.patch.multiple(
            fact_game,
            TRIES=80,
            random=mock.Mock(wraps=fact_game.random, random=mock.Mock(return_value=0.99)),
        ):
            self.client.get(reverse("fact_game"))
        fact_row = FactGameAnswer.objects.filter(player=self.user, choice="").latest("pk")
        shown = fact_row.shown or {}
        if shown.get("style") == "mcq":
            cand = shown.get("candidate_index")
            fact_pick = f"opt:{cand}" if cand is not None else "none"
        else:
            fact_pick = "yes"
        fact_res = self.client.post(
            reverse("fact_game_answer"),
            {"id": fact_row.pk, "pick": fact_pick, "source_opened": "1", "seconds": "5"},
        )
        self.assertEqual(fact_res.status_code, 200, fact_res.content)
        fact_body = fact_res.json()
        self.assertIn("reading", fact_body)
        self.assertIn("fg-totals", fact_body["reading"])
        self.assertTrue(fact_row.fact_id)
        self.assertIn('data-testid="fg-reading-flag"', fact_body["reading"])
        for key in ("level", "level_name", "level_icon", "score", "next_at", "level_progress", "level_pct", "today", "goal", "goal_met", "streak"):
            self.assertIn(key, fact_body["progress"])


class StatsPopoverNodeRuntimeTests(SimpleTestCase):
    """Node.js DOM runtime tests verifying non-blocking open, outside-click, Escape,
    second-click close, live session & mode updates, and flagfact:submitted bubbling."""

    def _run_node(self, script: str, payload: dict) -> dict:
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")
        proc = subprocess.run(
            [node, "-e", script],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            self.fail(
                f"Node runtime test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        return json.loads(proc.stdout.strip())

    def test_shared_popover_behavior_across_orient_morph_and_fact_in_node(self):
        popover_js = _read(STATIC_JS / "game_progress_popover.js")
        script = r"""
const fs = require("fs");
const vm = require("vm");

const { popoverJs } = JSON.parse(fs.readFileSync(0, "utf8"));

function makeClassList(initial = []) {
  const set = new Set(initial);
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
    get length() { return set.size; },
    toArray() { return Array.from(set); },
  };
}

function runShell(shellName, triggerId, mode) {
  const byId = {};
  const dialogs = [];
  const storage = {};

  function makeEl(tag, opts = {}, parent = null) {
    const attrs = Object.assign({}, opts.attrs || {});
    const classes = opts.classes || [];
    const cap = {};
    const bub = {};
    let _text = opts.text || "";
    const el = {
      tagName: tag.toUpperCase(),
      id: opts.id || "",
      attrs,
      children: [],
      parentNode: parent,
      parentElement: parent,
      classList: makeClassList(classes),
      style: {},
      open: Boolean(opts.open),
      title: "",
      focused: false,
      showModalCalled: 0,
      showModal() { el.showModalCalled += 1; el.open = true; },
      close() { el.open = false; },
      focus() { el.focused = true; },
      get textContent() {
        if (el.children.length) {
          return el.children.map((c) => c.textContent).join("");
        }
        return _text;
      },
      set textContent(v) {
        _text = String(v);
        el.children = [];
      },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return k in attrs ? attrs[k] : null; },
      hasAttribute(k) { return k in attrs; },
      appendChild(child) {
        if (child.tagName === "#FRAGMENT") {
          child.children.slice().forEach((c) => el.appendChild(c));
          child.children = [];
          return child;
        }
        if (child.parentNode && child.parentNode.children) {
          child.parentNode.children = child.parentNode.children.filter((c) => c !== child);
        }
        child.parentNode = el;
        child.parentElement = el;
        el.children.push(child);
        return child;
      },
      replaceChildren(...nodes) {
        el.children = [];
        _text = "";
        nodes.forEach((n) => el.appendChild(n));
      },
      contains(other) {
        let cur = other;
        while (cur) {
          if (cur === el) return true;
          cur = cur.parentNode;
        }
        return false;
      },
      closest(sel) {
        let cur = el;
        while (cur) {
          if (sel === "dialog[open]" && cur.tagName === "DIALOG" && cur.open) return cur;
          if (sel === "[data-flag-fact-open]" && cur.hasAttribute && cur.hasAttribute("data-flag-fact-open")) return cur;
          cur = cur.parentNode;
        }
        return null;
      },
      addEventListener(type, fn, capture = false) {
        const map = capture ? cap : bub;
        (map[type] = map[type] || []).push(fn);
      },
      _cap: cap,
      _bub: bub,
    };
    if (el.id) byId[el.id] = el;
    if (el.tagName === "DIALOG") dialogs.push(el);
    if (parent) parent.appendChild(el);
    return el;
  }

  const doc = makeEl("#document");
  doc.readyState = "complete";
  doc.getElementById = (id) => byId[id] || null;
  doc.createElement = (tag) => makeEl(tag);
  doc.createTextNode = (txt) => makeEl("#text", { text: txt });
  doc.createDocumentFragment = () => makeEl("#fragment");
  doc.querySelector = (sel) => {
    if (sel === "[data-pp-trigger]") return byId[triggerId] || null;
    if (sel === "dialog[open]") return dialogs.find((d) => d.open) || null;
    return null;
  };

  function dispatch(target, type, extra = {}) {
    const path = [];
    let cur = target;
    while (cur) {
      path.unshift(cur);
      cur = cur.parentNode;
    }
    const ev = Object.assign({
      type,
      target,
      defaultPrevented: false,
      _stopped: false,
      _immStopped: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this._stopped = true; },
      stopImmediatePropagation() { this._stopped = true; this._immStopped = true; },
    }, extra);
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

  const header = makeEl("header", { id: "hdr" }, doc);
  const btn = makeEl("button", {
    id: triggerId,
    attrs: { "data-pp-trigger": "", "aria-expanded": "false", "aria-controls": "progress-pop" },
  }, header);
  const btnIcon = makeEl("i", { id: triggerId + "-icon" }, btn);
  const dot = makeEl("span", { id: "progress-dot", classes: ["pp-dot", "hidden"] }, btn);

  const pop = makeEl("div", {
    id: "progress-pop",
    classes: ["hidden", "pp-popover"],
    attrs: {
      "data-session-singular": mode === "fact" ? "answer" : "beetle",
      "data-session-plural": mode === "fact" ? "answers" : "beetles",
    },
  }, doc);
  const levelChip = makeEl("span", { id: "level-chip", classes: ["pp-level-chip"] }, pop);
  const barRow = makeEl("div", { id: "pp-bar-row", classes: ["pp-bar-row"] }, pop);
  const lvFrom = makeEl("span", { id: "pp-lv-from", text: "Level 1" }, barRow);
  const lvFill = makeEl("div", { id: "pp-lv-fill" }, barRow);
  const lvTo = makeEl("span", { id: "pp-lv-to", text: "Level 2" }, barRow);
  const sessionVal = makeEl("span", { id: "pp-session-val", text: "0" }, pop);
  const sessionUnit = makeEl("span", { id: "pp-session-unit", text: mode === "fact" ? "answers" : "beetles" }, pop);
  const todayVal = makeEl("span", { id: "pp-today-val", text: "0/20" }, pop);
  const streakVal = makeEl("span", { id: "pp-streak-val", text: "0" }, pop);
  const streakUnit = makeEl("span", { id: "pp-streak-unit", text: "days" }, pop);
  const comboEl = makeEl("span", { id: "combo", classes: ["hidden", "pp-combo"] }, pop);
  const comboText = makeEl("span", { id: "combo-text" }, comboEl);
  const achList = makeEl("ul", { id: "session-achievements-list", classes: ["hidden"] }, pop);
  const achEmpty = makeEl("p", { id: "session-achievements-empty" }, pop);
  const achCount = makeEl("span", { id: "pp-ach-count", classes: ["hidden"] }, pop);

  const modeSection = makeEl("section", { id: mode === "morph" ? "mg-stats" : (mode === "fact" ? "fg-reading" : "mode-extra") }, pop);
  const flagBtnInside = makeEl("button", {
    id: "flag-inside",
    attrs: { "data-flag-fact-open": "", "data-flag-row-id": "42" },
  }, modeSection);

  const flagDialog = makeEl("dialog", { id: "flag-fact-dialog" }, doc);
  const flagDialogRadio = makeEl("input", { id: "flag-radio" }, flagDialog);
  const outsideTarget = makeEl("div", { id: "stage-outside" }, doc);
  const stopPropCanvas = makeEl("canvas", { id: "stop-prop-canvas" }, doc);
  stopPropCanvas.addEventListener("pointerdown", (e) => e.stopPropagation());
  stopPropCanvas.addEventListener("click", (e) => e.stopPropagation());

  let flagDelegatedHits = 0;
  doc.addEventListener("click", (ev) => {
    if (ev.target && ev.target.closest && ev.target.closest("[data-flag-fact-open]")) {
      flagDelegatedHits += 1;
      flagDialog.open = true;
    }
  });

  let exitEscapeFellThrough = 0;
  const win = {
    sessionStorage: {
      getItem(k) { return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
      setItem(k, v) { storage[k] = String(v); },
      removeItem(k) { delete storage[k]; },
    },
    digitGroupsText(n) { return String(n); },
    GameSession: { since() { return Date.now(); } },
  };
  const ctx = { window: win, document: doc, Date, Math, Number, String, Array, JSON, Boolean };
  vm.createContext(ctx);
  vm.runInContext(popoverJs, ctx);

  // Add page-level bubble Escape listener after popover script (simulates page Escape -> Exit modal)
  doc.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !ev.defaultPrevented) exitEscapeFellThrough += 1;
  });

  const out = {};

  // 1. Click bar-chart button opens non-blocking popover (no showModal on any dialog)
  dispatch(btnIcon, "pointerdown");
  dispatch(btnIcon, "click");
  out.openedNonBlocking = win.GameProgressPopover.isOpen() === true
    && btn.getAttribute("aria-expanded") === "true"
    && dialogs.every((d) => d.showModalCalled === 0);

  // 2. Clicking inside popover keeps it open AND allows delegated flag-fact click to bubble!
  dispatch(flagBtnInside, "pointerdown");
  dispatch(flagBtnInside, "click");
  out.insideFlagBubbledAndOpenedDialog = flagDelegatedHits === 1 && flagDialog.open === true && win.GameProgressPopover.isOpen() === true;

  // 3. Clicking inside open flag dialog keeps popover open
  dispatch(flagDialogRadio, "pointerdown");
  dispatch(flagDialogRadio, "click");
  out.staysOpenWhileInteractingWithOpenDialog = win.GameProgressPopover.isOpen() === true;

  // 4. Escape while flag dialog is open does NOT close popover (lets dialog handle Escape)
  const escWhileDlg = dispatch(doc, "keydown", { key: "Escape" });
  out.escapeYieldsToOpenDialog = !escWhileDlg.defaultPrevented && win.GameProgressPopover.isOpen() === true;
  flagDialog.open = false;

  // 5. Escape with no open dialog closes popover and stops propagation to page Exit handler
  const beforeExitEsc = exitEscapeFellThrough;
  const escClose = dispatch(doc, "keydown", { key: "Escape" });
  out.escapeClosesPopoverCleanly = escClose.defaultPrevented
    && escClose._immStopped
    && win.GameProgressPopover.isOpen() === false
    && btn.getAttribute("aria-expanded") === "false"
    && exitEscapeFellThrough === beforeExitEsc;

  // 6. Reopen, then drag-out from inside popover stays open
  dispatch(btn, "pointerdown");
  dispatch(btn, "click");
  dispatch(modeSection, "pointerdown");
  dispatch(outsideTarget, "click");
  out.staysOpenOnDragOut = win.GameProgressPopover.isOpen() === true;

  // 7. Click outside closes popover
  dispatch(outsideTarget, "pointerdown");
  dispatch(outsideTarget, "click");
  out.outsideClickCloses = win.GameProgressPopover.isOpen() === false;

  // 8. Reopen, synthetic click-only outside closes popover
  dispatch(btn, "click");
  dispatch(outsideTarget, "click");
  out.syntheticClickOutsideCloses = win.GameProgressPopover.isOpen() === false;

  // 9. Reopen, click outside on element calling stopPropagation() still closes popover
  dispatch(btn, "click");
  dispatch(stopPropCanvas, "pointerdown");
  dispatch(stopPropCanvas, "click");
  out.outsideStopPropStillCloses = win.GameProgressPopover.isOpen() === false;

  // 10. Reopen, second click on bar-chart button closes cleanly without double-toggling
  dispatch(btnIcon, "pointerdown");
  dispatch(btnIcon, "click");
  const openFirst = win.GameProgressPopover.isOpen();
  dispatch(btnIcon, "pointerdown");
  dispatch(btnIcon, "click");
  out.secondBtnClickCloses = openFirst === true && win.GameProgressPopover.isOpen() === false;

  // 11. Reopen, game:close-overlays closes popover
  dispatch(btn, "click");
  dispatch(doc, "game:close-overlays");
  out.closeOverlaysCloses = win.GameProgressPopover.isOpen() === false;

  // 12. Live updates: chip progress, session count, combo pill, and session unlocks/badges + unread dot
  win.GameProgressPopover.update({
    level: 2,
    level_name: "Larva",
    level_icon: "fi-rr-worm",
    score: 120,
    next_at: 200,
    level_progress: 0.6,
    today: 20,
    goal: 20,
    goal_met: true,
    streak: 1,
  });
  out.levelUpdated = levelChip.textContent.includes("Level 2")
    && levelChip.textContent.includes("Larva")
    && levelChip.textContent.includes("120/200 points")
    && lvFrom.textContent === "Level 2"
    && lvTo.textContent === "Level 3"
    && lvFill.style.width === "60%"
    && todayVal.textContent === "20/20 \u2713"
    && streakVal.textContent === "1"
    && streakUnit.textContent === "day";

  win.GameProgressPopover.recordAnswer(true);
  const afterOne = sessionVal.textContent === "1" && sessionUnit.textContent === (mode === "fact" ? "answer" : "beetle") && comboEl.classList.contains("hidden");
  win.GameProgressPopover.recordAnswer(true);
  const afterTwo = sessionVal.textContent === "2" && sessionUnit.textContent === (mode === "fact" ? "answers" : "beetles") && !comboEl.classList.contains("hidden") && comboText.textContent === "2 in a row";
  win.GameProgressPopover.recordAnswer(false);
  const afterSkip = comboEl.classList.contains("hidden") && sessionVal.textContent === "2";
  out.sessionAndComboLive = afterOne && afterTwo && afterSkip;

  win.GameProgressPopover.recordEvents([
    { kind: "level", level: 2, title: "Level 2", level_name: "Larva", icon: "fi-rr-worm", colour: "#dc2626", unlocked: ["Odd One Out"] },
    { kind: "badge", title: "Goal getter", text: "Reach the daily goal", icon: "fi-rr-bullseye-arrow", colour: "#16a34a" },
  ]);
  out.unreadDotShownWhileClosed = !dot.classList.contains("hidden")
    && achList.children.length === 3
    && achCount.textContent === "3"
    && achEmpty.classList.contains("hidden");

  // Opening clears unread dot
  dispatch(btn, "click");
  out.unreadDotClearedOnOpen = dot.classList.contains("hidden");

  // Persisted to sessionStorage under bag:game-session-achievements
  const persisted = JSON.parse(storage["bag:game-session-achievements"] || "{}");
  out.persistedToSessionStorage = persisted.labelled === 2 && Array.isArray(persisted.items) && persisted.items.length === 3;

  // Reset clears count, list, and storage
  win.GameProgressPopover.resetSession();
  out.resetClearsAll = sessionVal.textContent === "0"
    && achList.children.length === 0
    && !achEmpty.classList.contains("hidden")
    && !storage["bag:game-session-achievements"];

  return out;
}

const results = {
  orient: runShell("orient", "og-progress-btn", "orient"),
  morph: runShell("morph", "mg-history-btn", "morph"),
  fact: runShell("fact", "fg-history-btn", "fact"),
};
process.stdout.write(JSON.stringify(results));
"""
        out = self._run_node(script, {"popoverJs": popover_js})
        for shell_name, checks in out.items():
            for key, val in checks.items():
                self.assertTrue(val, f"Shell {shell_name} check {key} failed: {checks}")

    def test_fact_game_flag_sync_and_exit_modal_session_reset_in_node(self):
        fact_js = _read(STATIC_JS / "fact_game.js")
        exit_js = _read(STATIC_JS / "game_exit_modal.js")
        script = r"""
const fs = require("fs");
const vm = require("vm");

const { factJs, exitJs } = JSON.parse(fs.readFileSync(0, "utf8"));

// 1. Verify fact_game.js flagfact:submitted syncs #fg-reading inside #progress-pop
const listeners = {};
let labelText = "Flag this fact for review";
const readingFlagBtn = {
  disabled: false,
  attrs: { "data-flag-row-id": "77", "data-flag-fact-open": "" },
  classes: new Set(),
  classList: {
    add(c) { readingFlagBtn.classes.add(c); },
    contains(c) { return readingFlagBtn.classes.has(c); },
  },
  getAttribute(k) { return readingFlagBtn.attrs[k] || null; },
  setAttribute(k, v) { readingFlagBtn.attrs[k] = String(v); },
  querySelector(sel) {
    if (sel === "[data-flag-fact-label]") {
      return {
        get textContent() { return labelText; },
        set textContent(v) { labelText = String(v); },
      };
    }
    return null;
  },
};
const fgReading = {
  id: "fg-reading",
  querySelectorAll(sel) { return sel === "[data-flag-fact-open]" ? [readingFlagBtn] : []; },
};
const doc1 = {
  getElementById(id) { return id === "fg-reading" ? fgReading : null; },
  addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
};
const ctx1 = { window: {}, document: doc1, performance: { now: () => 0 } };
vm.createContext(ctx1);
vm.runInContext(factJs, ctx1);
(listeners["flagfact:submitted"] || []).forEach((fn) => fn({ detail: { rowId: "77" } }));

// 2. Verify game_exit_modal.js restart() and reset() call GameProgressPopover.resetSession()
let resetCalls = 0;
const store = {};
const win2 = {
  sessionStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
    removeItem(k) { delete store[k]; },
  },
  GameProgressPopover: {
    resetSession() { resetCalls += 1; },
  },
};
const doc2 = {
  readyState: "complete",
  getElementById() { return null; },
  addEventListener() {},
};
const ctx2 = { window: win2, document: doc2, Date };
vm.createContext(ctx2);
vm.runInContext(exitJs, ctx2);
win2.GameSession.restart();
win2.GameSession.reset();

process.stdout.write(JSON.stringify({
  readingFlagDisabled: readingFlagBtn.disabled === true,
  readingFlagLabelUpdated: labelText === "Flagged for review",
  readingFlagDoneAttr: readingFlagBtn.getAttribute("data-flag-done") === "1",
  exitResetsPopoverTwice: resetCalls === 2,
}));
"""
        out = self._run_node(script, {"factJs": fact_js, "exitJs": exit_js})
        for key, val in out.items():
            self.assertTrue(val, f"Expected {key} to be True; full output={out}")

    def test_morph_game_non_escape_keydown_does_not_throw_reference_error(self):
        morph_js = _read(STATIC_JS / "morph_game.js")
        self.assertNotIn("historyDialog", morph_js)
        script = r"""
const fs = require("fs");
const vm = require("vm");

const { morphJs } = JSON.parse(fs.readFileSync(0, "utf8"));
const docListeners = {};
const stubEl = {
  id: "",
  hidden: false,
  open: false,
  dataset: {},
  style: {},
  classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  addEventListener() {},
  querySelector() { return null; },
  querySelectorAll() { return []; },
  getAttribute() { return null; },
  setAttribute() {},
  closest() { return null; },
};
const rootEl = {
  ...stubEl,
  id: "morph-game",
  dataset: { nextUrl: "/game/morphology/next/", answerUrl: "/game/morphology/answer/" },
};
const doc = {
  readyState: "complete",
  activeElement: null,
  body: stubEl,
  getElementById(id) { return id === "morph-game" ? rootEl : null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
};
const win = {
  document: doc,
  addEventListener() {},
  matchMedia() { return { matches: false, addEventListener() {} }; },
  sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  location: { pathname: "/game/morphology/", search: "", href: "http://localhost/game/morphology/" },
  history: { replaceState() {} },
};
const ctx = {
  window: win,
  document: doc,
  navigator: { userAgent: "" },
  performance: { now: () => 0 },
  setTimeout,
  clearTimeout,
  requestAnimationFrame(fn) { return setTimeout(fn, 0); },
  cancelAnimationFrame: clearTimeout,
  console,
  URL,
  URLSearchParams,
  CustomEvent: function (t, o) { this.type = t; this.detail = o && o.detail; },
};
vm.createContext(ctx);
vm.runInContext(morphJs, ctx);
let threw = null;
try {
  (docListeners["keydown"] || []).forEach((fn) => fn({
    key: "s",
    target: stubEl,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    repeat: false,
    defaultPrevented: false,
    preventDefault() {},
  }));
} catch (err) {
  threw = String(err);
}
process.stdout.write(JSON.stringify({ keydownHandlers: (docListeners["keydown"] || []).length, threw }));
"""
        out = self._run_node(script, {"morphJs": morph_js})
        self.assertGreater(out["keydownHandlers"], 0)
        self.assertIsNone(out["threw"], f"Non-Escape keydown threw in morph_game.js: {out['threw']}")

    def test_fact_today_unit_no_popover_full_report_link_and_combo_milestone_toasts(self):
        pop_tpl = _read(TEMPLATES / "includes" / "game_progress_popover.html")
        play_tpl = _read(TEMPLATES / "game_play.html")
        self.assertIn('id="pp-today-unit">{% if pp_mode == \'fact\' %}answers{% else %}beetles{% endif %}</span>', pop_tpl)
        self.assertNotIn("Full report", pop_tpl)
        self.assertNotIn("game_report", pop_tpl)
        self.assertNotIn("Full report", play_tpl)
        self.assertNotIn("url 'game_report'", play_tpl)
        pop_js = _read(STATIC_JS / "game_progress_popover.js")
        self.assertIn("window.GamePopups.show(perfEv)", pop_js)
        self.assertIn("window.GamePopups.show(milestoneEv)", pop_js)


