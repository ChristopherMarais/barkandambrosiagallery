"""Tests for:
1. Session stats popover (#progress-pop) and lighting popover outside-click dismissal in game_play.html.
2. Merging Keyboard shortcuts into each game's Info / How to play modal and removing the separate
   (?) Keyboard shortcuts button across all 4 game pages (game_play, orient_game, morph_game, fact_game).
3. Standardizing Morphology Map & subgame selection button greys in morph_game.css to match the site's
   neutral selection grey (#6b7280 / hover #4b5563).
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
from beetlesgallery.beetles_app.knowledge_models import (
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
)
from beetlesgallery.beetles_app.models import GamePreference
from beetlesgallery.beetles_app.test_game import GameCase

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
STATIC_JS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js"
STATIC_CSS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "css"
PROSE_DASH_RE = re.compile(r"[\u2014\u2013]|&mdash;| - ")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _extract_css_block(css: str, selector: str) -> str:
    pattern = re.compile(re.escape(selector) + r"\s*\{([^}]*)\}", re.S)
    match = pattern.search(css)
    assert match is not None, f"CSS block not found for selector: {selector}"
    return match.group(1)


class ShortcutsAndMorphGreyStaticTests(SimpleTestCase):
    """Static verification of merged shortcuts assets, clean copy, and Morphology grey palette."""

    def test_obsolete_shortcuts_templates_removed_and_shared_content_clean(self):
        self.assertFalse((TEMPLATES / "includes" / "game_shortcuts_button.html").exists())
        self.assertFalse((TEMPLATES / "includes" / "game_shortcuts_modal.html").exists())

        content_path = TEMPLATES / "includes" / "game_shortcuts_content.html"
        self.assertTrue(content_path.is_file())
        content = _read(content_path)
        self.assertIn('data-testid="game-shortcuts-content"', content)
        self.assertIn('data-testid="game-shortcuts-table"', content)
        self.assertIn('data-testid="game-shortcuts-extras"', content)
        self.assertIn("Open or close How to play and shortcuts", content)
        self.assertNotIn("Previous / Next", content)
        self.assertIsNone(PROSE_DASH_RE.search(content))

        css = _read(STATIC_CSS / "game_shortcuts.css")
        self.assertIn(".gks-content kbd", css)
        self.assertIn(".gks-help-section", css)
        self.assertNotIn(".gks-btn", css)
        self.assertNotIn(".gks-dialog", css)

        js = _read(STATIC_JS / "game_shortcuts.js")
        self.assertNotIn("MutationObserver", js)
        for modal_id in ("help-sheet", "og-info-dialog", "mg-info-dialog", "fg-info-dialog"):
            self.assertIn(f'"{modal_id}"', js)
        self.assertIn("game:close-overlays", js)
        self.assertIn("window.GameShortcutsModal", js)

    def test_morph_game_selection_buttons_use_standard_selection_grey(self):
        morph_css = _read(STATIC_CSS / "morph_game.css")
        play_html = _read(TEMPLATES / "game_play.html")

        # Similarity (.rung.selected) uses the unified neutral selected card ring (#f3f4f6 bg + #4b5563 border)
        self.assertIn(".rung.selected { background: #f3f4f6; border-color: #4b5563; box-shadow: 0 0 0 1px #4b5563; color: #111827; font-weight: 600; }", play_html)

        choice_selected = _extract_css_block(morph_css, ".mg-review-choice.is-selected")
        self.assertIn("background: #f3f4f6;", choice_selected)
        self.assertIn("border-color: #4b5563;", choice_selected)
        self.assertIn("box-shadow: 0 0 0 1px #4b5563;", choice_selected)
        self.assertIn("color: #111827;", choice_selected)

        choice_selected_hover = _extract_css_block(morph_css, ".mg-review-choice.is-selected:hover")
        self.assertIn("background: #e5e7eb;", choice_selected_hover)
        self.assertIn("border-color: #374151;", choice_selected_hover)
        self.assertNotIn("#1f2937", choice_selected_hover)

        choice_badge_selected = _extract_css_block(
            morph_css, ".mg-review-choice.is-selected .mg-review-choice-badge",
        )
        self.assertIn("background: #4b5563;", choice_badge_selected)
        self.assertIn("color: #fff;", choice_badge_selected)

        pin_selected = _extract_css_block(morph_css, ".mg-review-pin.is-selected")
        self.assertIn("background: #6b7280;", pin_selected)
        self.assertIn("border-color: #4b5563;", pin_selected)
        self.assertNotIn("#374151", pin_selected)
        self.assertNotIn("#111827", pin_selected)

        tile_nv_active = _extract_css_block(morph_css, ".mg-tile-nv.is-active")
        self.assertIn("background: #6b7280;", tile_nv_active)
        self.assertIn("border-color: #6b7280;", tile_nv_active)

        rank_active = _extract_css_block(morph_css, ".mg-rank-btn.mg-rank-active")
        self.assertIn("background: #6b7280;", rank_active)
        self.assertIn("border-color: #6b7280;", rank_active)

        match_check = _extract_css_block(morph_css, "\n.mg-match-check")
        self.assertIn("background: #374151;", match_check)

    def test_no_mutation_observer_introduced_in_modified_game_scripts(self):
        for rel in ("game_shortcuts.js", "orient_game.js", "morph_game.js"):
            self.assertNotIn("MutationObserver", _read(STATIC_JS / rel), rel)


class MergedShortcutsRenderedTests(GameCase):
    """Live rendered verification across all 4 game shells."""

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
            source_id="src:ux-merge-1",
            kind="paper",
            citation="Synthetic Merged Info Study (2026)",
            url="https://example.org/ux/1",
        )
        for idx, host in enumerate(("Host one", "Host two"), start=1):
            fact = KnowledgeFact.objects.create(
                fact_id=f"f:ux-host-{idx}",
                subject=f"species:{self.t_affinis.valid_species_id}",
                section="hosts",
                predicate="has_host",
                target=f"gbif:ux-{idx}",
                label=host,
                in_release=True,
            )
            KnowledgeEvidence.objects.create(
                fact=fact,
                source=src,
                supports=True,
                url="https://example.org/ux/1",
            )
        KnowledgeFact.objects.create(
            fact_id="f:ux-morph-1",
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

    def test_all_four_pages_remove_shortcuts_button_and_embed_table_in_info_modal(self):
        self._seed_synthetic()
        self.client.force_login(self.user)

        shells = [
            ("game_play", reverse("game_play", args=["mixed"]), 'id="open-help"', 'id="help-sheet"', 'id="previous"'),
            ("orient_game", reverse("orient_game"), 'id="og-info-btn"', 'id="og-info-dialog"', "</dialog>"),
            ("morph_game", reverse("morph_game"), 'id="mg-info-btn"', 'id="mg-info-dialog"', "</dialog>"),
            ("fact_game", reverse("fact_game"), 'id="fg-info-btn"', 'id="fg-info-dialog"', "</dialog>"),
        ]
        rendered_tables = []

        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            for name, url, info_btn, modal_start_marker, modal_end_marker in shells:
                with self.subTest(shell=name):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 200)
                    html = resp.content.decode("utf-8")

                    self.assertNotIn('data-testid="game-shortcuts-btn"', html)
                    self.assertNotIn('id="game-shortcuts-btn"', html)
                    self.assertNotIn('id="game-shortcuts-dialog"', html)
                    self.assertNotIn('data-testid="game-shortcuts-dialog"', html)
                    self.assertIn(info_btn, html)

                    start = html.index(modal_start_marker)
                    end = html.index(modal_end_marker, start)
                    modal_html = html[start:end]
                    self.assertIn('data-testid="game-shortcuts-content"', modal_html)
                    self.assertIn('data-testid="game-shortcuts-table"', modal_html)
                    self.assertIn('data-testid="game-shortcuts-extras"', modal_html)
                    self.assertIn("Open or close How to play and shortcuts", modal_html)
                    self.assertIsNone(PROSE_DASH_RE.search(modal_html))

                    m = re.search(
                        r'<table class="gks-table" data-testid="game-shortcuts-table">.*?</table>',
                        modal_html,
                        flags=re.S,
                    )
                    self.assertIsNotNone(m)
                    rendered_tables.append(m.group(0))

        self.assertEqual(len(set(rendered_tables)), 1)


class PopoverAndShortcutsNodeRuntimeTests(SimpleTestCase):
    """Node.js DOM runtime tests for #progress-pop outside-click and game_shortcuts.js modal toggling."""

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
            self.fail(f"Node runtime test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return json.loads(proc.stdout.strip())

    def test_progress_pop_and_light_panel_outside_click_in_node(self):
        play_html = _read(TEMPLATES / "game_play.html")

        # Extract the real #progress-pop handler block from game_play.html
        p_start = play_html.index("function toggleProgress(open) {")
        p_end = play_html.index('document.addEventListener("game:close-overlays", () => toggleProgress(false));', p_start)
        progress_snippet = play_html[p_start:p_end + len('document.addEventListener("game:close-overlays", () => toggleProgress(false));')]

        # Extract the real #light-panel handler block from game_play.html
        l_start = play_html.index("function toggleLight(open) {")
        l_end = play_html.index('document.addEventListener("game:close-overlays", () => toggleLight(false));', l_start)
        light_snippet = play_html[l_start:l_end + len('document.addEventListener("game:close-overlays", () => toggleLight(false));')]

        script = r"""
const fs = require("fs");
const vm = require("vm");

const payload = JSON.parse(fs.readFileSync(0, "utf8"));

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add(...cs) { cs.forEach((c) => set.add(c)); },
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
  };
}

function makeNode(id, initialClasses = [], parent = null) {
  const attrs = {};
  const captureListeners = {};
  const bubbleListeners = {};
  const node = {
    id,
    attrs,
    children: [],
    parentNode: parent,
    parentElement: parent,
    classList: makeClassList(initialClasses),
    focused: false,
    focus() { node.focused = true; },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : null; },
    appendChild(child) {
      if (child.parentNode) {
        child.parentNode.children = child.parentNode.children.filter((c) => c !== child);
      }
      child.parentNode = node;
      child.parentElement = node;
      node.children.push(child);
      return child;
    },
    contains(other) {
      let cur = other;
      while (cur) {
        if (cur === node) return true;
        cur = cur.parentNode;
      }
      return false;
    },
    addEventListener(type, fn, capture = false) {
      const map = capture ? captureListeners : bubbleListeners;
      (map[type] = map[type] || []).push(fn);
    },
    _captureListeners: captureListeners,
    _bubbleListeners: bubbleListeners,
  };
  if (parent) parent.appendChild(node);
  return node;
}

const doc = makeNode("#document");
const byId = {};
function reg(id, classes = [], parent = doc) {
  const n = makeNode(id, classes, parent);
  byId[id] = n;
  return n;
}

const header = reg("header", [], doc);
const progressBtn = reg("progress-btn", [], header);
const progressIcon = reg("progress-btn-icon", [], progressBtn);
const progressPop = reg("progress-pop", ["hidden"], doc);
const progressChild = reg("progress-child", [], progressPop);
const progressDot = reg("progress-dot", [], progressBtn);
const combo = reg("combo", [], progressPop);
const levelChip = reg("level-chip", [], progressPop);
const outsideBtn = reg("outside-btn", [], doc);
const stopPropCanvas = reg("stop-prop-canvas", [], doc);
stopPropCanvas.addEventListener("pointerdown", (e) => e.stopPropagation());
stopPropCanvas.addEventListener("click", (e) => e.stopPropagation());

const photoArea = reg("photo-area", [], doc);
const lightbox = reg("lightbox", ["hidden"], doc);
const lightBtn = reg("light-btn", [], photoArea);
const lbLight = reg("lb-light", [], lightbox);
const lightPanel = reg("light-panel", ["hidden"], photoArea);
const lightBrightness = reg("light-brightness", [], lightPanel);
const lightContrast = reg("light-contrast", [], lightPanel);
const lightReset = reg("light-reset", [], lightPanel);

function dispatchOn(target, type) {
  const path = [];
  let cur = target;
  while (cur) {
    path.unshift(cur);
    cur = cur.parentNode;
  }
  const event = {
    type,
    target,
    _stopped: false,
    _immStopped: false,
    stopPropagation() { this._stopped = true; },
    stopImmediatePropagation() { this._stopped = true; this._immStopped = true; },
    preventDefault() {},
  };
  for (const el of path) {
    if (event._stopped) break;
    const fns = (el._captureListeners[type] || []).slice();
    for (const fn of fns) {
      fn(event);
      if (event._immStopped) break;
    }
  }
  for (let i = path.length - 1; i >= 0; i -= 1) {
    if (event._stopped) break;
    const fns = (path[i]._bubbleListeners[type] || []).slice();
    for (const fn of fns) {
      fn(event);
      if (event._immStopped) break;
    }
  }
}

const ctx = {
  document: doc,
  $: (id) => byId[id] || null,
  unreadAchievements: 1,
  sessionAchievements: [],
  lightHome: photoArea,
  applyLight() {},
  resetLight() {},
};
vm.createContext(ctx);
vm.runInContext(payload.progressSnippet + "\n" + payload.lightSnippet, ctx);

const results = {};

// 1. Open #progress-pop by clicking #progress-btn (pointerdown + click)
dispatchOn(progressIcon, "pointerdown");
dispatchOn(progressIcon, "click");
results.openedByBtn = !progressPop.classList.contains("hidden") && progressBtn.getAttribute("aria-expanded") === "true";

// 2. Clicking inside #progress-pop keeps it open
dispatchOn(progressChild, "pointerdown");
dispatchOn(progressChild, "click");
results.staysOpenOnInsideClick = !progressPop.classList.contains("hidden");

// 3. Pointerdown inside #progress-pop + click drifting outside keeps it open
dispatchOn(progressChild, "pointerdown");
dispatchOn(outsideBtn, "click");
results.staysOpenOnDragOut = !progressPop.classList.contains("hidden");

// 4. Clicking outside #progress-pop closes it
dispatchOn(outsideBtn, "pointerdown");
dispatchOn(outsideBtn, "click");
results.closedByOutsideClick = progressPop.classList.contains("hidden") && progressBtn.getAttribute("aria-expanded") === "false";

// 5. Reopen and verify click-only outside (synthetic click without pointerdown) closes it
dispatchOn(progressBtn, "click");
results.reopened = !progressPop.classList.contains("hidden");
dispatchOn(outsideBtn, "click");
results.closedBySyntheticClickOnly = progressPop.classList.contains("hidden");

// 6. Reopen and verify clicking an outside element that calls stopPropagation() STILL closes it
dispatchOn(progressBtn, "click");
dispatchOn(stopPropCanvas, "pointerdown");
dispatchOn(stopPropCanvas, "click");
results.closedEvenWhenTargetStopsPropagation = progressPop.classList.contains("hidden");

// 7. Reopen and click #progress-btn again -> closes cleanly without double-toggling
dispatchOn(progressBtn, "pointerdown");
dispatchOn(progressBtn, "click");
results.openBeforeSecondBtnClick = !progressPop.classList.contains("hidden");
dispatchOn(progressIcon, "pointerdown");
dispatchOn(progressIcon, "click");
results.closedBySecondBtnClick = progressPop.classList.contains("hidden");

// 8. Lighting popover also closes on outside click and stays open on inside click
dispatchOn(lightBtn, "pointerdown");
dispatchOn(lightBtn, "click");
results.lightOpened = !lightPanel.classList.contains("hidden");
dispatchOn(lightBrightness, "pointerdown");
dispatchOn(lightBrightness, "click");
results.lightStaysOpenInside = !lightPanel.classList.contains("hidden");
dispatchOn(outsideBtn, "pointerdown");
dispatchOn(outsideBtn, "click");
results.lightClosedOutside = lightPanel.classList.contains("hidden") && lightBtn.getAttribute("aria-expanded") === "false";

process.stdout.write(JSON.stringify(results));
"""
        out = self._run_node(
            script,
            {"progressSnippet": progress_snippet, "lightSnippet": light_snippet},
        )
        for key, val in out.items():
            self.assertTrue(val, f"Expected {key} to be True; full output={out}")

    def test_game_shortcuts_js_toggles_help_sheet_and_native_info_dialogs_in_node(self):
        shortcuts_js = _read(STATIC_JS / "game_shortcuts.js")
        script = r"""
const fs = require("fs");
const vm = require("vm");

const { shortcutsJs } = JSON.parse(fs.readFileSync(0, "utf8"));

function runScenario(mode, dialogId) {
  const listeners = {};
  const byId = {};
  let closeOverlaysFired = 0;

  function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
      add(...cs) { cs.forEach((c) => set.add(c)); },
      remove(...cs) { cs.forEach((c) => set.delete(c)); },
      contains(c) { return set.has(c); },
    };
  }

  const allDialogs = [];
  function makeDialog(id) {
    const d = {
      id,
      tagName: "DIALOG",
      open: false,
      showModal() { d.open = true; },
      close() { d.open = false; },
      setAttribute(k) { if (k === "open") d.open = true; },
      removeAttribute(k) { if (k === "open") d.open = false; },
    };
    byId[id] = d;
    allDialogs.push(d);
    return d;
  }

  let modal;
  if (mode === "div") {
    modal = {
      id: dialogId,
      tagName: "DIV",
      classList: makeClassList(["hidden"]),
    };
    byId[dialogId] = modal;
    byId["lightbox"] = { id: "lightbox", tagName: "DIV", classList: makeClassList(["hidden"]) };
    byId["focus-sheet"] = { id: "focus-sheet", tagName: "DIV", classList: makeClassList(["hidden"]) };
    byId["previous"] = { id: "previous", tagName: "DIV", classList: makeClassList(["hidden"]) };
  } else {
    modal = makeDialog(dialogId);
  }
  const otherDialog = makeDialog("game-exit-modal");
  const modePicker = { id: "game-mode-picker", open: false };
  byId["game-mode-picker"] = modePicker;

  const doc = {
    readyState: "complete",
    getElementById(id) { return byId[id] || null; },
    querySelector(sel) {
      if (sel === "dialog[open]") {
        return allDialogs.find((d) => d.open) || null;
      }
      return null;
    },
    addEventListener(type, fn) {
      (listeners[type] = listeners[type] || []).push(fn);
    },
    dispatchEvent(ev) {
      if (ev && ev.type === "game:close-overlays") closeOverlaysFired += 1;
      (listeners[ev.type] || []).forEach((fn) => fn(ev));
    },
  };

  const win = {};
  function CustomEvent(type, opts) {
    this.type = type;
    this.detail = opts ? opts.detail : null;
  }

  const ctx = { window: win, document: doc, CustomEvent };
  vm.createContext(ctx);
  vm.runInContext(shortcutsJs, ctx);

  function pressKey(key, extra = {}) {
    let prevented = false;
    let immStopped = false;
    const ev = Object.assign({
      key,
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      repeat: false,
      defaultPrevented: false,
      target: { tagName: "BODY" },
      preventDefault() { prevented = true; ev.defaultPrevented = true; },
      stopImmediatePropagation() { immStopped = true; },
    }, extra);
    (listeners.keydown || []).forEach((fn) => fn(ev));
    return { prevented, immStopped };
  }

  const out = {};
  out.initialClosed = win.GameShortcutsModal.isOpen() === false;

  // `?` opens modal and fires game:close-overlays
  const openRes = pressKey("?");
  out.openedByQuestionMark = openRes.prevented && win.GameShortcutsModal.isOpen() === true;
  out.dispatchedCloseOverlays = closeOverlaysFired === 1;
  if (mode === "div") {
    out.divHasFlex = !modal.classList.contains("hidden") && modal.classList.contains("flex");
  }

  // `?` again closes modal
  const closeRes = pressKey("?");
  out.closedByQuestionMark = closeRes.prevented && win.GameShortcutsModal.isOpen() === false;
  if (mode === "div") {
    out.divHiddenAgain = modal.classList.contains("hidden") && !modal.classList.contains("flex");
  }

  // `?` opens, Escape closes and stops immediate propagation
  pressKey("?");
  const escRes = pressKey("Escape");
  out.closedByEscape = escRes.prevented && escRes.immStopped && win.GameShortcutsModal.isOpen() === false;

  // Typing in text input does not open modal
  pressKey("?", { target: { tagName: "INPUT", type: "text" } });
  out.ignoredWhileTyping = win.GameShortcutsModal.isOpen() === false;

  // When another dialog is open, `?` does not open modal
  otherDialog.open = true;
  pressKey("?");
  out.ignoredWhenOtherDialogOpen = win.GameShortcutsModal.isOpen() === false;
  otherDialog.open = false;

  // When mode picker is open, `?` does not open modal
  modePicker.open = true;
  pressKey("?");
  out.ignoredWhenModePickerOpen = win.GameShortcutsModal.isOpen() === false;
  modePicker.open = false;

  // Programmatic API works
  win.GameShortcutsModal.open();
  out.apiOpen = win.GameShortcutsModal.isOpen() === true;
  win.GameShortcutsModal.close();
  out.apiClose = win.GameShortcutsModal.isOpen() === false;

  return out;
}

const results = {
  helpSheet: runScenario("div", "help-sheet"),
  orientDialog: runScenario("dialog", "og-info-dialog"),
  morphDialog: runScenario("dialog", "mg-info-dialog"),
  factDialog: runScenario("dialog", "fg-info-dialog"),
};
process.stdout.write(JSON.stringify(results));
"""
        out = self._run_node(script, {"shortcutsJs": shortcuts_js})
        for scenario, checks in out.items():
            for key, val in checks.items():
                self.assertTrue(val, f"Scenario {scenario} check {key} failed: {checks}")
