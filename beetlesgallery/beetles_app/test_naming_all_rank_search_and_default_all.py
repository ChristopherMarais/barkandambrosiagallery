"""Tests for:
1. Defaulting every new game session to All unlocked modes while keeping mid-session picker choices intact.
2. Searching and selecting at every unlocked rank in Naming (Subfamily, Tribe, Genus, Species) with parent auto-fill
   and genus disambiguation for homonym epithets.
3. Brief conservative-over-guessing instruction placed above Naming controls and Submit.
"""
from datetime import timedelta
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    fact_game,
    game,
    game_levels,
    game_taxa,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.models import GameAnswer, GamePreference, GameRound, PlayerScore
from beetlesgallery.beetles_app.test_game import AFFINIS, GameCase
from beetlesgallery.beetles_app.testing import make_taxon

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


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
        raise AssertionError(
            f"Node harness failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout.strip())


class NewSessionDefaultAllModesTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        self.client.force_login(self.user)
        GamePreference.objects.update_or_create(
            player=self.user,
            defaults={"granted_perks": ["all"], "play_mode": "both", "selected_modes": []},
        )
        PlayerScore.objects.update_or_create(
            player=self.user,
            defaults={"score": 6000.0, "rating": 0.9, "accuracy": 0.9, "judged": 100},
        )
        for taxon in (self.t_affinis, self.t_ferr, self.t_plat):
            for _ in range(4):
                self.roi(taxon, validated=True)

    def test_game_home_play_cta_resets_subset_to_all_unlocked_and_redirects_clean(self):
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            # Narrow selection in a previous sitting and start a mixed round under that subset
            self.assertEqual(self.post("game_prefs", {"selected_modes": ["pair"]}).status_code, 200)
            old_start = self.post("game_start", {"mode": "mixed", "fresh": True}).json()
            old_round = GameRound.objects.get(id=old_start["round"])
            self.assertEqual(old_start["prefs"]["selected_modes"], ["pair"])
            self.assertEqual(old_start["prefs"]["active_label"], "Similarity")

            # Game Home main Play CTA carries ?new_session=1, while individual mode cards stay direct
            home = self.client.get(reverse("game_home")).content.decode()
            self.assertIn(f'href="{reverse("game_play", args=["mixed"])}?new_session=1" data-testid="play"', home)
            self.assertIn(f'href="{reverse("game_play", args=["classify"])}"', home)
            self.assertNotIn(f'{reverse("game_play", args=["classify"])}?new_session=1', home)

            # Clicking Play resets selection to All unlocked and redirects cleanly to /game/play/mixed/
            resp = self.client.get(f'{reverse("game_play", args=["mixed"])}?new_session=1')
            self.assertRedirects(resp, reverse("game_play", args=["mixed"]), fetch_redirect_response=False)

            pref = GamePreference.objects.get(player=self.user)
            self.assertEqual(pref.selected_modes, [])
            self.assertEqual(pref.play_mode, GamePreference.PlayMode.BOTH)
            old_round.refresh_from_db()
            self.assertIsNotNone(old_round.finished_at)

            # Rendered play page and game_start both report Games (All) with all unlocked checked
            play_html = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
            self.assertIn('data-testid="gmp-label">Games (All)</span>', play_html)
            for key in game_levels.ALL_GAME_MODE_KEYS:
                item_start = play_html.index(f'data-testid="gmp-item-{key}"')
                item_end = play_html.index("</li>", item_start)
                self.assertIn("checked", play_html[item_start:item_end], key)

            fresh_start = self.post("game_start", {"mode": "mixed"}).json()
            self.assertTrue(fresh_start["prefs"]["all_selected"])
            self.assertEqual(fresh_start["prefs"]["active_label"], "Games (All)")
            self.assertEqual(fresh_start["prefs"]["selected_modes"], list(game_levels.ALL_GAME_MODE_KEYS))

    def test_new_session_preserves_other_query_params(self):
        self.post("game_prefs", {"selected_modes": ["pair", "odd"]})
        resp = self.client.get(f'{reverse("game_play", args=["mixed"])}?new_session=1&tour=1')
        self.assertRedirects(resp, f'{reverse("game_play", args=["mixed"])}?tour=1', fetch_redirect_response=False)
        pref = GamePreference.objects.get(player=self.user)
        self.assertEqual(pref.selected_modes, [])
        self.assertEqual(pref.play_mode, GamePreference.PlayMode.BOTH)

    def test_mid_session_picker_changes_persist_across_reloads_and_mode_switches(self):
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            # Start fresh session -> All unlocked
            self.client.get(f'{reverse("game_play", args=["mixed"])}?new_session=1')

            # Mid-session: narrow to Similarity + Odd One Out
            res = self.post("game_prefs", {"selected_modes": ["pair", "odd"]})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["prefs"]["selected_modes"], ["pair", "odd"])
            self.assertEqual(res.json()["prefs"]["active_label"], "2 games")

            # Reloading /game/play/mixed/ (with pagehide reload beacon without until) preserves mid-session subset
            self.assertEqual(self.client.post(reverse("game_exit"), {"beacon": "1"}).status_code, 204)
            reloaded = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
            self.assertIn('data-testid="gmp-label">2 games</span>', reloaded)
            pref = GamePreference.objects.get(player=self.user)
            self.assertEqual(pref.selected_modes, ["pair", "odd"])

            # Switching to a single classic mode mid-session persists across reload too
            self.assertEqual(self.post("game_prefs", {"selected_modes": ["classify"]}).status_code, 200)
            reloaded_single = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
            self.assertIn('data-testid="gmp-label">Naming</span>', reloaded_single)
            pref.refresh_from_db()
            self.assertEqual(pref.selected_modes, ["classify"])
            self.assertEqual(pref.play_mode, "classify")

    def test_exit_and_idle_timeout_reset_selected_modes_for_next_session(self):
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            # 1. Explicit exit resets both selected_modes and legacy play_mode
            self.post("game_prefs", {"selected_modes": ["pair"]})
            pref = GamePreference.objects.get(player=self.user)
            self.assertEqual((pref.selected_modes, pref.play_mode), (["pair"], "pair"))

            exit_res = self.post("game_exit", {})
            self.assertEqual(exit_res.status_code, 200)
            pref.refresh_from_db()
            self.assertEqual((pref.selected_modes, pref.play_mode), ([], GamePreference.PlayMode.BOTH))

            play_html = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
            self.assertIn('data-testid="gmp-label">Games (All)</span>', play_html)

            # 2. Idle timeout beacon (beacon=1 with until) resets selection
            self.post("game_prefs", {"selected_modes": ["orient", "morph_locate"]})
            now_ms = int(timezone.now().timestamp() * 1000)
            self.assertEqual(
                self.client.post(
                    reverse("game_exit"),
                    {"beacon": "1", "since": str(now_ms - 60000), "until": str(now_ms)},
                ).status_code,
                204,
            )
            pref.refresh_from_db()
            self.assertEqual((pref.selected_modes, pref.play_mode), ([], GamePreference.PlayMode.BOTH))

            # 3. Idle round closed on game_home resets selection
            rnd, item = self.play("classify")
            self.post("game_answer", dict(AFFINIS, index=item["index"]), rnd.id)
            self.post("game_prefs", {"selected_modes": ["odd", "select"]})
            old = timezone.now() - timedelta(minutes=game.IDLE_MINUTES + 5)
            GameRound.objects.filter(id=rnd.id).update(started_at=old - timedelta(minutes=2), finished_at=None)
            GameAnswer.objects.filter(round=rnd).update(answered_at=old)
            self.client.get(reverse("game_home"))
            pref.refresh_from_db()
            self.assertEqual((pref.selected_modes, pref.play_mode), ([], GamePreference.PlayMode.BOTH))


class NamingAllRankTaxaAndInstructionTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        # Add homonym species epithet across two genera + a second tribe + a genus without a tribe
        self.t_plat_affinis = make_taxon(
            subfamily="Platypodinae", tribe="Platypodini", genus="Platypus", species="affinis",
            scientific_name="Platypus affinis",
        )
        self.t_chramesus = make_taxon(
            subfamily="Scolytinae", tribe="Phloeosinini", genus="Chramesus", species="dentatus",
            scientific_name="Chramesus dentatus",
        )
        self.t_xylosandrus = make_taxon(
            subfamily="Scolytinae", tribe="", genus="Xylosandrus", species="crassiusculus",
            scientific_name="Xylosandrus crassiusculus",
        )
        cache.delete(game_taxa.CACHE_KEY)
        self.client.force_login(self.user)
        GamePreference.objects.update_or_create(player=self.user, defaults={"granted_perks": ["all"]})

    def test_taxa_api_supports_searching_all_ranks_and_returns_parent_metadata(self):
        url = reverse("game_taxa")

        tribes = self.client.get(url, {"rank": "tribe"}).json()["options"]
        self.assertEqual(
            tribes,
            [
                {"value": "Phloeosinini", "subfamily": "Scolytinae"},
                {"value": "Platypodini", "subfamily": "Platypodinae"},
                {"value": "Xyleborini", "subfamily": "Scolytinae"},
            ],
        )

        all_species = self.client.get(url, {"rank": "species"}).json()["options"]
        self.assertIn(
            {"value": "affinis", "genus": "Platypus", "tribe": "Platypodini", "subfamily": "Platypodinae"},
            all_species,
        )
        self.assertIn(
            {"value": "affinis", "genus": "Xyleborus", "tribe": "Xyleborini", "subfamily": "Scolytinae"},
            all_species,
        )
        self.assertIn(
            {"value": "crassiusculus", "genus": "Xylosandrus", "tribe": "", "subfamily": "Scolytinae"},
            all_species,
        )

        # Filtering species by higher rank (subfamily or tribe) narrows cleanly
        scol_species = self.client.get(url, {"rank": "species", "subfamily": "Scolytinae"}).json()["options"]
        self.assertTrue(all(o["subfamily"] == "Scolytinae" for o in scol_species))
        self.assertNotIn("Platypus", {o["genus"] for o in scol_species})
        self.assertIn(("Xyleborus", "affinis"), {(o["genus"], o["value"]) for o in scol_species})
        self.assertIn(("Chramesus", "dentatus"), {(o["genus"], o["value"]) for o in scol_species})

        tribe_species = self.client.get(url, {"rank": "species", "tribe": "Phloeosinini"}).json()["options"]
        self.assertEqual(
            tribe_species,
            [{"value": "dentatus", "genus": "Chramesus", "tribe": "Phloeosinini", "subfamily": "Scolytinae"}],
        )

    def test_naming_conservative_instruction_renders_above_controls_and_submit_without_dashes(self):
        for mode in ("classify", "mixed"):
            with self.subTest(mode=mode):
                html = self.client.get(reverse("game_play", args=[mode])).content.decode()
                ranks_start = html.index('id="ranks"')
                instr_pos = html.index('data-testid="naming-instruction"')
                first_row_pos = html.index('data-row="subfamily"')
                actions_pos = html.index('<div id="actions">')
                submit_pos = html.index('id="submit"')
                self.assertLess(ranks_start, instr_pos)
                self.assertLess(instr_pos, first_row_pos)
                self.assertLess(first_row_pos, actions_pos)
                self.assertLess(actions_pos, submit_pos)

                instr_end = html.index("</p>", instr_pos)
                instr_text = html[html.index(">", instr_pos) + 1 : instr_end]
                self.assertEqual(instr_text, "Stop at the rank you are sure of. Being sure beats guessing.")
                self.assertIsNone(PROSE_DASH_RE.search(instr_text))


class NamingAllRankSearchRuntimeTests(SimpleTestCase):
    """Execute game_play.html's real inline JS in Node.js to verify all-rank search, parent auto-fill,
    homonym disambiguation, higher-rank filtering, keyboard navigation, and rank locking."""

    def test_all_four_ranks_search_autofill_homonyms_keyboard_and_locking(self):
        taxa_tree = {
            "subfamilies": ["Platypodinae", "Scolytinae"],
            "tribes": {
                "Phloeosinini": "Scolytinae",
                "Platypodini": "Platypodinae",
                "Xyleborini": "Scolytinae",
            },
            "genera": {
                "Chramesus": ("Scolytinae", "Phloeosinini"),
                "Platypus": ("Platypodinae", "Platypodini"),
                "Xyleborus": ("Scolytinae", "Xyleborini"),
                "Xylosandrus": ("Scolytinae", ""),
            },
            "species": {
                "Chramesus": ["dentatus"],
                "Platypus": ["affinis", "parallelus"],
                "Xyleborus": ["affinis", "ferrugineus"],
                "Xylosandrus": ["crassiusculus"],
            },
        }
        play_path = str(TEMPLATES / "game_play.html")

        harness = r"""
const fs = require("fs");
const vm = require("vm");

const playHtml = fs.readFileSync(process.argv[1], "utf8");
const TAXA = JSON.parse(process.argv[2]);
const scripts = [...playHtml.matchAll(/<script>([\s\S]*?)<\/script>/g)];
const inlineJs = scripts[scripts.length - 1][1];

function makeClassList(el) {
  const set = new Set();
  return {
    add(...cls) { cls.forEach((c) => { if (c) set.add(c); }); },
    remove(...cls) { cls.forEach((c) => set.delete(c)); },
    toggle(c, force) {
      if (force === undefined) { if (set.has(c)) { set.delete(c); return false; } set.add(c); return true; }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains(c) { return set.has(c); },
    [Symbol.iterator]() { return set[Symbol.iterator](); },
  };
}

let activeElement = null;
const byId = new Map();

function makeEl(tag, attrs = {}, parent = null) {
  const el = {
    tagName: tag.toUpperCase(),
    id: attrs.id || "",
    className: "",
    classList: makeClassList(),
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
    children: [],
    parentElement: parent,
    attributes: new Map(),
    listeners: new Map(),
    disabled: Boolean(attrs.disabled),
    hidden: Boolean(attrs.hidden),
    _value: attrs.value || "",
    _text: attrs.text || "",
    get value() {
      if (this.tagName === "SELECT") {
        const has = this.options.some((o) => o.value === this._value);
        return has ? this._value : (this.options[0] ? this.options[0].value : "");
      }
      return this._value;
    },
    set value(v) {
      this._value = String(v == null ? "" : v);
    },
    get options() {
      return this.children.filter((c) => c.tagName === "OPTION");
    },
    get selectedIndex() {
      return this.options.findIndex((o) => o.value === this.value);
    },
    set selectedIndex(idx) {
      const opt = this.options[idx];
      if (opt) this._value = opt.value;
    },
    get textContent() {
      if (this.children.length) return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join("");
      return this._text;
    },
    set textContent(v) { this.children = []; this._text = String(v == null ? "" : v); },
    get innerHTML() { return this.textContent; },
    set innerHTML(v) { this.children = []; this._text = String(v || ""); },
    get childNodes() { return this.children; },
    get isConnected() { return true; },
    setAttribute(k, v) {
      this.attributes.set(k, String(v));
      if (k === "id") { this.id = String(v); byId.set(this.id, this); }
      if (k === "class") { String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c)); }
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = String(v);
      }
    },
    getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; },
    removeAttribute(k) { this.attributes.delete(k); },
    hasAttribute(k) { return this.attributes.has(k); },
    appendChild(child) {
      if (child && child._isFrag) {
        child.children.forEach((c) => this.appendChild(c));
        child.children = [];
        return child;
      }
      if (typeof child === "string") {
        this.children.push({ tagName: "#TEXT", textContent: child, children: [], classList: makeClassList() });
        return child;
      }
      if (child.parentElement) child.remove();
      child.parentElement = this;
      this.children.push(child);
      return child;
    },
    append(...items) { items.forEach((it) => { if (it != null) this.appendChild(it); }); },
    prepend(...items) { items.reverse().forEach((it) => { if (it != null) { if (it.parentElement) it.remove(); it.parentElement = this; this.children.unshift(it); } }); },
    replaceChildren(...items) { this.children = []; this._text = ""; this.append(...items); },
    remove() {
      if (!this.parentElement) return;
      const idx = this.parentElement.children.indexOf(this);
      if (idx >= 0) this.parentElement.children.splice(idx, 1);
      this.parentElement = null;
    },
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    },
    dispatchEvent(ev) {
      const e = Object.assign({
        target: this,
        currentTarget: this,
        defaultPrevented: false,
        _stopped: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this._stopped = true; },
        stopImmediatePropagation() { this._stopped = true; },
      }, ev);
      let node = this;
      while (node) {
        e.currentTarget = node;
        for (const fn of (node.listeners.get(e.type) || []).slice()) {
          fn.call(node, e);
          if (e._stopped) break;
        }
        if (e._stopped || !e.bubbles) break;
        node = node.parentElement;
      }
      return !e.defaultPrevented;
    },
    click() {
      if (this.disabled) return;
      this.dispatchEvent({ type: "click", bubbles: true });
    },
    focus() { activeElement = this; },
    blur() { if (activeElement === this) activeElement = null; },
    scrollIntoView() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 300 }; },
    getClientRects() { return [{}]; },
    getContext() { return { fillRect() {}, drawImage() {}, beginPath() {}, rect() {}, roundRect() {}, stroke() {} }; },
    contains(other) {
      let cur = other;
      while (cur) { if (cur === this) return true; cur = cur.parentElement; }
      return false;
    },
    closest(sel) {
      let cur = this;
      while (cur) { if (matches(cur, sel)) return cur; cur = cur.parentElement; }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children || []) {
          if (c.tagName === "#TEXT") continue;
          if (matches(c, sel)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };
  Object.entries(attrs).forEach(([k, v]) => {
    if (k === "text" || k === "disabled" || k === "hidden" || k === "value") return;
    el.setAttribute(k, v);
  });
  return el;
}

function matches(el, sel) {
  if (!el || el.tagName === "#TEXT") return false;
  return sel.split(",").some((part) => matchesSimple(el, part.trim()));
}

function matchesSimple(el, s) {
  if (!s) return false;
  if (s.includes(" ")) {
    const parts = s.split(/\s+/);
    const last = parts.pop();
    if (!matchesSimple(el, last)) return false;
    let cur = el.parentElement;
    while (cur) {
      if (matchesSimple(cur, parts.join(" "))) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  const tagMatch = s.match(/^[a-z0-9_-]+/i);
  if (tagMatch && el.tagName !== tagMatch[0].toUpperCase()) return false;
  for (const m of s.matchAll(/\.([a-z0-9_-]+)/gi)) {
    if (!el.classList.contains(m[1])) return false;
  }
  for (const m of s.matchAll(/#([a-z0-9_-]+)/gi)) {
    if (el.id !== m[1]) return false;
  }
  for (const m of s.matchAll(/\[([^\]=]+)(?:="([^"]*)")?\]/g)) {
    const attr = m[1], val = m[2];
    if (val === undefined) { if (!el.hasAttribute(attr)) return false; }
    else if (el.getAttribute(attr) !== val) return false;
  }
  return true;
}

const body = makeEl("body");
const csrfMeta = makeEl("meta", { name: "csrf-token", content: "tok" }, body);
body.appendChild(csrfMeta);

const root = makeEl("div", {
  id: "game",
  "data-mode": "classify",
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
  "data-orient-on": "0",
  "data-orient-in-mixed": "0",
}, body);
body.appendChild(root);

const ids = [
  "exit", "game-title", "focus-line", "chip", "chip-flame", "chip-text", "chip-check",
  "progress-btn", "progress-dot", "progress-pop", "level-chip", "pp-bar-row", "pp-lv-from",
  "pp-lv-fill", "pp-lv-to", "pp-session-val", "pp-session-unit", "pp-today-val",
  "pp-streak-val", "pp-streak-unit", "combo", "combo-text", "session-achievements",
  "session-achievements-count", "session-achievements-list", "session-achievements-empty",
  "level-bar", "toolbar", "focus-btn", "focus-icon", "focus-label", "error", "loading",
  "loading-line", "loading-bar", "stage", "mixed-extra", "mixed-extra-inner", "photo-area",
  "odd", "odd-prompt", "select", "select-lineage", "select-prompt", "select-taxonomy-dialog", "select-taxonomy-list",
  "photos", "light-btn", "light-panel", "light-brightness", "light-contrast", "light-reset",
  "wait-bar", "panel", "break-nudge", "break-title", "break-text", "break-done", "break-more",
  "review", "ranks", "ladder", "orient-panel", "orient-choices", "orient-tilted-summary",
  "rank-lock", "rank-lock-text", "submit-hint", "actions", "caughtup", "caughtup-text",
  "caughtup-focus", "sum-round", "sum-total", "sum-accuracy", "review-link", "help-sheet",
  "open-help", "close-help", "previous", "close-previous", "previous-photos",
  "previous-review", "previous-done", "focus-sheet", "close-focus", "focus-ranks",
  "focus-value", "focus-clear", "focus-save", "toasts", "confetti", "lightbox", "lb-photo",
  "lb-frame", "lb-zoom", "lightbox-img", "lb-soft", "lb-soft-img", "lb-primary",
  "lightbox-box", "report-cog", "lb-names", "lb-light", "lb-prev", "lb-next", "lb-count",
];
ids.forEach((id) => {
  const tag = id.includes("brightness") || id.includes("contrast") ? "input"
    : id === "focus-value" ? "select"
    : id === "confetti" ? "canvas"
    : id.endsWith("-btn") || id === "exit" ? "button"
    : "div";
  const el = makeEl(tag, { id }, root);
  if (id === "light-brightness" || id === "light-contrast") el.value = "100";
  if (["loading-bar", "wait-bar", "lightbox", "previous", "light-panel", "progress-pop", "focus-sheet", "help-sheet"].includes(id)) {
    el.classList.add("hidden");
  }
  root.appendChild(el);
});
byId.get("photo-area").appendChild(byId.get("light-panel"));
byId.get("mixed-extra").appendChild(byId.get("mixed-extra-inner"));

const ranksEl = byId.get("ranks");
ranksEl.appendChild(makeEl("p", {
  id: "naming-instruction",
  "data-testid": "naming-instruction",
  text: "Stop at the rank you are sure of. Being sure beats guessing.",
}, ranksEl));
for (const r of ["subfamily", "tribe", "genus", "species"]) {
  const row = makeEl("div", { class: "rank-row relative", "data-row": r }, ranksEl);
  const sel = makeEl("select", { id: "pick-" + r, "data-rank": r }, row);
  const finder = makeEl("div", { class: "finder" }, row);
  const inp = makeEl("input", { type: "text", id: "find-input-" + r, "data-find": r }, finder);
  finder.appendChild(inp);
  const btn = makeEl("button", { type: "button", class: "find", id: "find-btn-" + r, "data-open-find": r }, row);
  row.append(sel, finder, btn);
  const ul = makeEl("ul", { id: "find-" + r, class: "find-list hidden", role: "listbox" }, ranksEl);
  ranksEl.append(row, ul);
}

const actionsEl = byId.get("actions");
const skipBtn = makeEl("button", { id: "skip", type: "button" }, actionsEl);
skipBtn.append(makeEl("span", { id: "skip-text", text: "Skip" }, skipBtn), makeEl("span", { id: "skip-spin", class: "hidden" }, skipBtn));
const backBtn = makeEl("button", { id: "back", type: "button", "aria-disabled": "true" }, actionsEl);
const submitBtn = makeEl("button", { id: "submit", type: "button", disabled: true }, actionsEl);
submitBtn.append(makeEl("span", { id: "submit-text", text: "Submit" }, submitBtn), makeEl("span", { id: "submit-spin", class: "hidden" }, submitBtn));
actionsEl.append(skipBtn, backBtn, submitBtn);
byId.get("panel").append(ranksEl, byId.get("submit-hint"), actionsEl);

function taxaOptions(urlStr) {
  const u = new URL(urlStr, "http://localhost");
  const rank = u.searchParams.get("rank");
  const sf = (u.searchParams.get("subfamily") || "").toLowerCase();
  const tr = (u.searchParams.get("tribe") || "").toLowerCase();
  const ge = (u.searchParams.get("genus") || "").toLowerCase();
  if (rank === "subfamily") return TAXA.subfamilies.map((s) => ({ value: s }));
  if (rank === "tribe") {
    return Object.entries(TAXA.tribes).sort(([a], [b]) => a.localeCompare(b))
      .filter(([, parentSf]) => !sf || parentSf.toLowerCase() === sf)
      .map(([t, parentSf]) => ({ value: t, subfamily: parentSf }));
  }
  if (rank === "genus") {
    return Object.entries(TAXA.genera).sort(([a], [b]) => a.localeCompare(b))
      .filter(([, [gSf, gTr]]) => (!sf || gSf.toLowerCase() === sf) && (!tr || gTr.toLowerCase() === tr))
      .map(([g, [gSf, gTr]]) => ({ value: g, subfamily: gSf, tribe: gTr }));
  }
  if (rank === "species") {
    const out = [];
    for (const [g, epithets] of Object.entries(TAXA.species).sort(([a], [b]) => a.localeCompare(b))) {
      if (ge && g.toLowerCase() !== ge) continue;
      const [gSf, gTr] = TAXA.genera[g] || ["", ""];
      if (sf && gSf.toLowerCase() !== sf) continue;
      if (tr && gTr.toLowerCase() !== tr) continue;
      for (const ep of epithets) out.push({ value: ep, genus: g, tribe: gTr, subfamily: gSf });
    }
    return out;
  }
  return [];
}

let submittedAnswer = null;
let rankCapFromServer = "species";

async function mockFetch(url, opts) {
  if (url.startsWith("/game/api/taxa/")) {
    return { ok: true, status: 200, json: async () => ({ options: taxaOptions(url) }) };
  }
  if (url === "/game/api/start/") {
    return {
      ok: true,
      status: 200,
      json: async () => ({
        round: "11111111-1111-1111-1111-111111111111",
        item: { index: 0, mode: "classify", images: [{ url: "/img/1.jpg", small: "/img/1s.jpg", large: "/img/1l.jpg", box: [0, 0, 1, 1], ar: 1.33 }], prefetch: [] },
        chip: { today: 1, goal: 20, goal_met: false, streak: 1, level: 4, level_name: "Teneral", score: 500, next_at: 800, level_progress: 0.25, rank: rankCapFromServer, rank_next: null, level_icon: "fi-rr-bug" },
        focus: "",
        prefs: { level: 4, play_mode: "both", selected_modes: ["classify"], all_selected: false, active_label: "Naming", active_icon: "fi-rr-search-alt", mode_catalog: [], games: [], choose_game: true, light: true, choose_game_level: 2, focus: null, focus_ranks: [{ rank: "subfamily", unlocked: true, level: 3 }] },
        notice: "",
      }),
    };
  }
  if (url.includes("/answer/")) {
    submittedAnswer = JSON.parse(opts.body);
    return {
      ok: true,
      status: 200,
      json: async () => ({
        review: { mode: "classify", headline: "Correct", verdict: "right", classify: { truth: true, ranks: [] }, beetles: [] },
        events: [],
        chip: { today: 2, goal: 20, goal_met: false, streak: 1, level: 4, level_name: "Teneral", score: 510, next_at: 800, level_progress: 0.3, rank: "tribe", rank_next: { rank: "genus", at: 15, needed: 10 }, level_icon: "fi-rr-bug" },
        item: { index: 1, mode: "classify", images: [{ url: "/img/2.jpg", small: "/img/2s.jpg", large: "/img/2l.jpg", box: [0, 0, 1, 1], ar: 1.33 }], prefetch: [] },
      }),
    };
  }
  return { ok: true, status: 200, json: async () => ({ items: [] }) };
}

class FakeImage {
  set src(v) {
    this._src = v;
    this.naturalWidth = 100;
    this.naturalHeight = 100;
    setImmediate(() => { if (this.onload) this.onload(); });
  }
  decode() { return Promise.resolve(); }
}

let nowMs = 10000;
const docListeners = {};
const doc = {
  body,
  documentElement: { style: { setProperty() {} } },
  get activeElement() { return activeElement; },
  createElement: (tag) => makeEl(tag),
  createTextNode: (t) => String(t),
  createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { this.children.push(c); } }),
  getElementById: (id) => byId.get(id) || null,
  querySelector: (sel) => body.querySelector(sel),
  querySelectorAll: (sel) => body.querySelectorAll(sel),
  addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
  dispatchEvent() {},
};

const win = {
  document: doc,
  location: { href: "http://localhost/game/play/classify/", origin: "http://localhost" },
  innerWidth: 1200,
  innerHeight: 800,
  matchMedia: () => ({ matches: true, addEventListener() {} }),
  addEventListener() {},
  getComputedStyle: () => ({ gridTemplateColumns: "1fr 1fr", visibility: "visible" }),
  history: { state: null, pushState() {} },
  sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  navigator: {},
  onLongPress() {},
  digitGroupsText: (n) => String(n),
  fetch: mockFetch,
};

vm.runInNewContext(inlineJs, {
  window: win,
  document: doc,
  location: win.location,
  innerWidth: 1200,
  innerHeight: 800,
  history: win.history,
  sessionStorage: win.sessionStorage,
  localStorage: win.localStorage,
  navigator: win.navigator,
  getComputedStyle: win.getComputedStyle,
  digitGroupsText: win.digitGroupsText,
  fetch: mockFetch,
  Image: FakeImage,
  URL,
  URLSearchParams,
  FormData: class { append() {} },
  Event: class { constructor(t, o) { this.type = t; this.bubbles = Boolean(o && o.bubbles); } },
  CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
  performance: { now: () => nowMs, mark() {}, measure() {}, clearMarks() {}, getEntriesByName: () => [] },
  Date: { now: () => nowMs },
  setTimeout: (fn) => 1,
  clearTimeout() {},
  setInterval: () => 1,
  clearInterval() {},
  requestAnimationFrame: (fn) => { fn(); return 1; },
  cancelAnimationFrame() {},
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise,
});

const flush = () => new Promise((r) => setImmediate(() => setImmediate(() => setImmediate(r))));

(async () => {
  await flush();
  await flush();

  const stateOf = () => ({
    subfamily: byId.get("pick-subfamily").value,
    tribe: byId.get("pick-tribe").value,
    genus: byId.get("pick-genus").value,
    species: byId.get("pick-species").value,
    submitDisabled: byId.get("submit").disabled,
    submitHint: byId.get("submit-hint").textContent,
  });

  // 1. All 4 ranks are enabled and findable right away when higher ranks are blank
  const initialFindable = {};
  const initialDisabled = {};
  for (const r of ["subfamily", "tribe", "genus", "species"]) {
    initialFindable[r] = byId.get("pick-" + r).closest(".rank-row").classList.contains("findable");
    initialDisabled[r] = byId.get("pick-" + r).disabled;
  }
  const initialHint = byId.get("submit-hint").textContent;

  // 2. Species search with blank higher ranks: homonym disambiguation + keyboard ArrowDown + Enter
  byId.get("find-btn-species").click();
  const spInput = byId.get("find-input-species");
  spInput.value = "affinis";
  spInput.dispatchEvent({ type: "input", bubbles: true });
  const homonymLabels = byId.get("find-species").querySelectorAll("button").map((b) => b.textContent);
  // Move down from index 0 (Platypus affinis) to index 1 (Xyleborus affinis) and hit Enter
  spInput.dispatchEvent({ type: "keydown", key: "ArrowDown", bubbles: true });
  spInput.dispatchEvent({ type: "keydown", key: "Enter", bubbles: true });
  await flush();
  const afterXyleborusAffinis = stateOf();

  // Clear Subfamily -> clears all and restores full global species list
  byId.get("pick-subfamily").value = "";
  byId.get("pick-subfamily").dispatchEvent({ type: "change", bubbles: true });
  await flush();
  byId.get("find-btn-species").click();
  spInput.value = "affinis";
  spInput.dispatchEvent({ type: "input", bubbles: true });
  // Click first match (Platypus affinis)
  byId.get("find-species").querySelectorAll("button")[0].click();
  await flush();
  const afterPlatypusAffinis = stateOf();

  // Pick species whose genus has empty tribe (Xylosandrus crassiusculus)
  byId.get("pick-subfamily").value = "";
  byId.get("pick-subfamily").dispatchEvent({ type: "change", bubbles: true });
  await flush();
  byId.get("find-btn-species").click();
  spInput.value = "crassiusculus";
  spInput.dispatchEvent({ type: "input", bubbles: true });
  byId.get("find-species").querySelectorAll("button")[0].click();
  await flush();
  const afterNoTribeSpecies = stateOf();

  // 3. Tribe search with blank Subfamily auto-fills Subfamily
  byId.get("pick-subfamily").value = "";
  byId.get("pick-subfamily").dispatchEvent({ type: "change", bubbles: true });
  await flush();
  byId.get("find-btn-tribe").click();
  const trInput = byId.get("find-input-tribe");
  trInput.value = "phlo";
  trInput.dispatchEvent({ type: "input", bubbles: true });
  trInput.dispatchEvent({ type: "keydown", key: "Enter", bubbles: true });
  await flush();
  const afterTribePick = stateOf();

  // 4. Genus search with blank Subfamily & Tribe auto-fills both
  byId.get("pick-subfamily").value = "";
  byId.get("pick-subfamily").dispatchEvent({ type: "change", bubbles: true });
  await flush();
  byId.get("find-btn-genus").click();
  const geInput = byId.get("find-input-genus");
  geInput.value = "xyleb";
  geInput.dispatchEvent({ type: "input", bubbles: true });
  geInput.dispatchEvent({ type: "keydown", key: "Enter", bubbles: true });
  await flush();
  const afterGenusPick = stateOf();

  // 5. Higher-rank filtering: pick Subfamily Scolytinae -> Species search excludes Platypus
  byId.get("pick-subfamily").value = "Scolytinae";
  byId.get("pick-subfamily").dispatchEvent({ type: "change", bubbles: true });
  await flush();
  byId.get("find-btn-species").click();
  const scolSpeciesLabels = byId.get("find-species").querySelectorAll("button").map((b) => b.textContent);

  // 6. Keyboard Escape clears text first, then closes finder
  spInput.value = "aff";
  spInput.dispatchEvent({ type: "input", bubbles: true });
  spInput.dispatchEvent({ type: "keydown", key: "Escape", bubbles: true });
  const afterFirstEsc = { val: spInput.value, open: byId.get("pick-species").closest(".rank-row").classList.contains("finding") };
  spInput.dispatchEvent({ type: "keydown", key: "Escape", bubbles: true });
  const afterSecondEsc = { open: byId.get("pick-species").closest(".rank-row").classList.contains("finding") };

  // 7. Typing a letter on focused select opens finder with that letter
  byId.get("pick-species").dispatchEvent({ type: "keydown", key: "d", bubbles: true });
  const typeToOpenLabels = byId.get("find-species").querySelectorAll("button").map((b) => b.textContent);
  spInput.dispatchEvent({ type: "keydown", key: "Escape", bubbles: true });
  spInput.dispatchEvent({ type: "keydown", key: "Escape", bubbles: true });

  // 8. Submit answer (which returns chip.rank = "tribe") -> Genus & Species become locked and cannot open finder
  byId.get("pick-subfamily").value = "";
  byId.get("pick-subfamily").dispatchEvent({ type: "change", bubbles: true });
  await flush();
  byId.get("find-btn-species").click();
  spInput.value = "ferrugineus";
  spInput.dispatchEvent({ type: "input", bubbles: true });
  spInput.dispatchEvent({ type: "keydown", key: "Enter", bubbles: true });
  await flush();
  nowMs += 1000;
  byId.get("submit").click();
  await flush();
  // Click Next to load item 1 under chip.rank = "tribe"
  nowMs += 1000;
  byId.get("submit").click();
  await flush();
  await flush();
  const lockedState = {
    genusLocked: byId.get("pick-genus").closest(".rank-row").classList.contains("locked"),
    speciesLocked: byId.get("pick-species").closest(".rank-row").classList.contains("locked"),
    tribeLocked: byId.get("pick-tribe").closest(".rank-row").classList.contains("locked"),
  };
  byId.get("find-btn-species").click();
  const lockedSpeciesOpened = byId.get("pick-species").closest(".rank-row").classList.contains("finding");
  byId.get("find-btn-tribe").click();
  const unlockedTribeOpened = byId.get("pick-tribe").closest(".rank-row").classList.contains("finding");

  console.log(JSON.stringify({
    initialFindable,
    initialDisabled,
    initialHint,
    homonymLabels,
    afterXyleborusAffinis,
    afterPlatypusAffinis,
    afterNoTribeSpecies,
    afterTribePick,
    afterGenusPick,
    scolSpeciesLabels,
    afterFirstEsc,
    afterSecondEsc,
    typeToOpenLabels,
    submittedAnswer,
    lockedState,
    lockedSpeciesOpened,
    unlockedTribeOpened,
  }));
})();
"""
        out = _run_node(harness, play_path, json.dumps(taxa_tree))

        # 1. All 4 ranks enabled & searchable from the start
        self.assertEqual(out["initialFindable"], {"subfamily": True, "tribe": True, "genus": True, "species": True})
        self.assertEqual(out["initialDisabled"], {"subfamily": False, "tribe": False, "genus": False, "species": False})
        self.assertEqual(out["initialHint"], "Pick any rank.")

        # 2. Species homonyms show genus & picking unambiguously auto-fills all parent ranks
        self.assertEqual(out["homonymLabels"], ["Platypus affinis", "Xyleborus affinis"])
        self.assertEqual(
            out["afterXyleborusAffinis"],
            {
                "subfamily": "Scolytinae",
                "tribe": "Xyleborini",
                "genus": "Xyleborus",
                "species": "affinis",
                "submitDisabled": False,
                "submitHint": "Pick any rank.",
            },
        )
        self.assertEqual(out["afterPlatypusAffinis"]["subfamily"], "Platypodinae")
        self.assertEqual(out["afterPlatypusAffinis"]["tribe"], "Platypodini")
        self.assertEqual(out["afterPlatypusAffinis"]["genus"], "Platypus")
        self.assertEqual(out["afterPlatypusAffinis"]["species"], "affinis")
        self.assertEqual(out["afterNoTribeSpecies"]["subfamily"], "Scolytinae")
        self.assertEqual(out["afterNoTribeSpecies"]["tribe"], "")
        self.assertEqual(out["afterNoTribeSpecies"]["genus"], "Xylosandrus")
        self.assertEqual(out["afterNoTribeSpecies"]["species"], "crassiusculus")

        # 3 & 4. Tribe and Genus searches auto-fill parent ranks
        self.assertEqual(out["afterTribePick"]["subfamily"], "Scolytinae")
        self.assertEqual(out["afterTribePick"]["tribe"], "Phloeosinini")
        self.assertEqual(out["afterTribePick"]["genus"], "")
        self.assertEqual(out["afterGenusPick"]["subfamily"], "Scolytinae")
        self.assertEqual(out["afterGenusPick"]["tribe"], "Xyleborini")
        self.assertEqual(out["afterGenusPick"]["genus"], "Xyleborus")

        # 5. Higher-rank filtering works on Species
        self.assertIn("Xyleborus affinis", out["scolSpeciesLabels"])
        self.assertIn("Chramesus dentatus", out["scolSpeciesLabels"])
        self.assertNotIn("Platypus affinis", out["scolSpeciesLabels"])

        # 6 & 7. Keyboard Escape & type-to-open work cleanly (epithet prefix match ranks first)
        self.assertEqual(out["afterFirstEsc"], {"val": "", "open": True})
        self.assertEqual(out["afterSecondEsc"], {"open": False})
        self.assertEqual(out["typeToOpenLabels"][0], "Chramesus dentatus")

        # 8. Submitted payload carries auto-filled parent ranks, and locked ranks stay locked
        self.assertEqual(out["submittedAnswer"]["subfamily"], "Scolytinae")
        self.assertEqual(out["submittedAnswer"]["tribe"], "Xyleborini")
        self.assertEqual(out["submittedAnswer"]["genus"], "Xyleborus")
        self.assertEqual(out["submittedAnswer"]["species"], "ferrugineus")
        self.assertEqual(out["lockedState"], {"genusLocked": True, "speciesLocked": True, "tribeLocked": False})
        self.assertFalse(out["lockedSpeciesOpened"])
        self.assertTrue(out["unlockedTribeOpened"])
