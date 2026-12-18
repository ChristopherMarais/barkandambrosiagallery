"""
Tests for Session "Where I lost points" modal & API across ALL 8 game modes:
1. Live exit API (POST /game/api/exit/) and Play home last-session recap aggregate losses
   across Naming, Similarity, Odd One Out, Find Them All, Orientation, Morphology Map,
   Morphology Picker, and Fact Check within the session window.
2. Fractional penalties like Orientation -4.5 pts stay exact (4.5 pts, never rounded to 0 or 4).
3. Playing ONLY Orientation / Morphology / Fact Check shows the Session summary modal and
   "Where I lost points" with accurate mode breakdown and per-item details (never "Nothing lost").
4. Clean sessions with 0 losses and 0 missed checks show the positive message; 0-penalty misses
   never falsely claim every checked item was fully correct.
5. Node.js DOM runtime test for static/js/game_exit_modal.js verifying renderLossesModal() and
   the full open() -> click #recap-learn flow.
6. Static UI invariants (HTMLParser-based, zero prose dashes, zero text-gray-400 on <button>,
   zero margin classes on <i>).
"""
from datetime import timedelta
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import (
    MorphGameAnswer,
    OrientGameAnswer,
)
from beetlesgallery.beetles_app.test_auth_and_theme_rules import _find_prose_dash_lines
from beetlesgallery.beetles_app.test_game import AFFINIS, FERR
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES_DIR = REPO_ROOT / "beetlesgallery" / "templates"
STATIC_JS_DIR = REPO_ROOT / "beetlesgallery" / "static" / "js"
EXIT_MODAL_JS = STATIC_JS_DIR / "game_exit_modal.js"
DIGIT_GROUPS_JS = STATIC_JS_DIR / "digit_groups.js"


class _VisibleTextAndStructureParser(HTMLParser):
    """Inspect visible text, button classes, and icon margin classes without regexes."""

    _MARGIN_PREFIXES = ("mt-", "mr-", "ml-", "mb-")

    def __init__(self):
        super().__init__()
        self._skip = 0
        self.text_chunks = []
        self.buttons_with_gray_400 = []
        self.icons_with_margin = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag in ("script", "style"):
            self._skip += 1
            return
        classes = (attr_map.get("class") or "").split()
        if tag == "button" and "text-gray-400" in classes:
            self.buttons_with_gray_400.append(attr_map)
        if tag == "i" and any(c.startswith(self._MARGIN_PREFIXES) for c in classes):
            self.icons_with_margin.append(classes)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data):
        if self._skip == 0:
            self.text_chunks.append(data)


class SessionLossesAllModesApiTests(ScoringCase):
    """Verify POST game_exit and Play home last_session report losses across all 8 game modes."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def _post_exit(self, since_dt, round_id=None):
        payload = {"since": int(since_dt.timestamp() * 1000)}
        if round_id is not None:
            payload["round"] = str(round_id)
        res = self.client.post(
            reverse("game_exit"),
            payload,
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        return res.json()["recap"]

    def _beacon_and_home_html(self, since_dt, round_id=None):
        form = {"beacon": "1", "since": str(int(since_dt.timestamp() * 1000))}
        if round_id is not None:
            form["round"] = str(round_id)
        res = self.client.post(reverse("game_exit"), form)
        self.assertEqual(res.status_code, 204)
        home = self.client.get(reverse("game_home"))
        self.assertEqual(home.status_code, 200)
        return home.content.decode()

    def test_two_correct_naming_plus_wrong_orientation_reports_orientation_loss(self):
        now = timezone.now()
        since = now - timedelta(minutes=2)

        # 2 fully correct Naming beetles (0 points lost)
        a1 = self.answer(self.user, self.roi(self.t_affinis), AFFINIS, when=now)
        a2 = self.answer(self.user, self.roi(self.t_ferr), FERR, when=now)
        self.points(a1)
        self.points(a2)

        # 1 wrong Orientation gold check (-4.5 pts)
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_affinis),
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal",
            choice="lateral",
            correct=False,
            points=-4.5,
            answered_at=now,
        )

        recap = self._post_exit(since, round_id=a1.round_id)
        self.assertEqual(recap["labelled"], 3)
        self.assertEqual(recap["scored"], 3)
        self.assertEqual(recap["right"], 2)

        losses = recap["losses"]
        self.assertEqual(losses["answers"], 3)
        self.assertEqual(losses["wrong"], 1)
        self.assertGreaterEqual(losses["lost"], 4.5)
        self.assertEqual(losses["lost"], 4.5)
        self.assertEqual(losses["top_loss_mode"], "Aspect")
        self.assertEqual(losses["worst_mode"]["key"], "orient")
        self.assertEqual(losses["worst_mode"]["lost"], 4.5)
        self.assertFalse(losses["has_non_beetle"])
        self.assertFalse(losses["has_rank_losses"])

        mode_names = [m["name"] for m in losses["modes"]]
        self.assertEqual(mode_names, ["Aspect", "Naming"])
        self.assertEqual(losses["modes"][0]["lost"], 4.5)
        self.assertEqual(losses["modes"][0]["wrong"], 1)
        self.assertEqual(losses["modes"][0]["bar_width_pct"], 100)
        self.assertTrue(losses["modes"][0]["is_top"])
        self.assertEqual(losses["modes"][1]["lost"], 0)
        self.assertEqual(losses["modes"][1]["checked"], 2)
        self.assertEqual(losses["modes"][1]["bar_width_pct"], 0)
        self.assertFalse(losses["modes"][1]["is_top"])

        self.assertEqual(len(losses["items"]), 1)
        self.assertEqual(losses["items"][0]["mode"], "orient")
        self.assertIn("You said Lateral", losses["items"][0]["detail"])
        self.assertIn("Validated: Dorsal", losses["items"][0]["detail"])
        self.assertEqual(losses["items"][0]["lost"], 4.5)

        # Play home last_session modal shows red horizontal bar plot for Aspect only and NEVER claims "Nothing lost"
        home_html = self._beacon_and_home_html(since, round_id=a1.round_id)
        self.assertIn('data-testid="last-session"', home_html)
        self.assertIn('data-testid="losses-by-mode"', home_html)
        self.assertIn('data-testid="loss-mode-orient"', home_html)
        self.assertIn('bg-red-700" data-testid="loss-bar-orient"', home_html)
        self.assertNotIn('data-testid="loss-mode-classify"', home_html)
        self.assertIn('data-testid="losses-info-btn"', home_html)
        self.assertEqual(home_html.count('<dialog id="losses-info-dialog"'), 1)
        self.assertIn("Aspect", home_html)
        self.assertIn("4</span>.5", home_html)
        self.assertNotIn('data-testid="losses-worst-mode"', home_html)
        self.assertNotIn('data-testid="losses-items"', home_html)
        self.assertNotIn("Nothing lost:", home_html)

    def test_only_orientation_loss_shows_recap_and_losses_never_nothing_lost(self):
        now = timezone.now()
        since = now - timedelta(minutes=2)

        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_affinis),
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal",
            choice="ventral",
            correct=False,
            points=-4.5,
            answered_at=now,
        )

        recap = self._post_exit(since)
        self.assertEqual(recap["labelled"], 1)
        self.assertAlmostEqual(recap["points"], -4.5)
        self.assertEqual(recap["scored"], 1)
        self.assertEqual(recap["right"], 0)

        losses = recap["losses"]
        self.assertEqual(losses["answers"], 1)
        self.assertEqual(losses["wrong"], 1)
        self.assertEqual(losses["lost"], 4.5)
        self.assertEqual(losses["top_loss_mode"], "Aspect")
        self.assertEqual([m["key"] for m in losses["modes"]], ["orient"])
        self.assertEqual(losses["ranks"], [])
        self.assertEqual(len(losses["items"]), 1)
        self.assertIn("Ventral", losses["items"][0]["detail"])
        self.assertIn("Dorsal", losses["items"][0]["detail"])

        home_html = self._beacon_and_home_html(since)
        self.assertIn('data-testid="last-session"', home_html)
        self.assertIn('data-testid="losses-by-mode"', home_html)
        self.assertIn('data-testid="loss-mode-orient"', home_html)
        self.assertIn('bg-red-700" data-testid="loss-bar-orient"', home_html)
        self.assertIn('data-testid="losses-info-btn"', home_html)
        self.assertIn("Aspect", home_html)
        self.assertNotIn('data-testid="losses-worst-mode"', home_html)
        self.assertNotIn('data-testid="losses-items"', home_html)
        self.assertNotIn("Nothing lost:", home_html)
        self.assertNotIn("No points were lost, well done!", home_html)

    def test_all_extra_modes_losses_appear_in_session_recap_and_respect_since_cutoff(self):
        now = timezone.now()
        since = now - timedelta(minutes=3)
        before_session = now - timedelta(minutes=30)
        roi = self.roi(self.t_affinis)

        # Classic Naming stopped early on species (-8 pts)
        ans = self.answer(self.user, roi, dict(AFFINIS, species=""), when=now)
        self.points(ans)

        # Orientation wrong check (-4.5 pts)
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_ferr),
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal",
            choice="lateral",
            correct=False,
            points=-4.5,
            answered_at=now,
        )

        # Morphology Map missed pin check (-15 pts)
        MorphGameAnswer.objects.create(
            player=self.user,
            question="sess-ml-1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            subject="species:T-1",
            body_part="pronotum",
            beetle_id=str(roi.id),
            pin_x=0.1,
            pin_y=0.1,
            pin_check=True,
            pin_hit=False,
            choice=MorphGameAnswer.Choice.MATCH,
            right=False,
            points_first=-15.0,
            points=-15.0,
            answered_at=now,
        )

        # Morphology Picker wrong beetle pick (-10 pts)
        MorphGameAnswer.objects.create(
            player=self.user,
            question="sess-mp-1",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            subject="species:T-1",
            body_part="elytra",
            beetle_id=str(roi.id),
            shown={"trait": "declivity armed"},
            choice=MorphGameAnswer.Choice.WRONG_OPT,
            right=False,
            points_first=-10.0,
            points=-10.0,
            answered_at=now,
        )

        # Fact Check failed check (-45 pts) in session
        FactGameAnswer.objects.create(
            player=self.user,
            question="sess-fc-1",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.MADE,
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id="src:1",
            shown={"name": "Xyleborus affinis"},
            choice=FactGameAnswer.Choice.YES,
            right=False,
            proof=False,
            points_first=-45.0,
            points=-45.0,
            answered_at=now,
        )

        # Older Fact Check failure BEFORE session must NOT be counted
        old_fc = FactGameAnswer.objects.create(
            player=self.user,
            question="sess-fc-old",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.MADE,
            subject="species:T-1",
            section="places",
            predicate="occurs_in",
            source_id="src:2",
            choice=FactGameAnswer.Choice.YES,
            right=False,
            proof=False,
            points_first=-45.0,
            points=-45.0,
            answered_at=before_session,
        )
        FactGameAnswer.objects.filter(pk=old_fc.pk).update(
            answered_at=before_session,
            created_at=before_session,
        )

        recap = self._post_exit(since, round_id=ans.round_id)
        self.assertEqual(recap["labelled"], 5)
        losses = recap["losses"]
        self.assertEqual(losses["answers"], 5)
        self.assertEqual(losses["lost"], 82.5)
        self.assertTrue(losses["has_non_beetle"])
        self.assertEqual(losses["top_loss_mode"], "Fact Check")
        self.assertEqual(
            [m["key"] for m in losses["modes"]],
            ["source", "morph_locate", "morph_pair", "classify", "orient"],
        )
        self.assertEqual(
            [item["mode"] for item in losses["items"]],
            ["source", "morph_locate", "morph_pair", "orient"],
        )
        self.assertIn("Xyleborus affinis", losses["items"][0]["detail"])
        self.assertIn("Pronotum", losses["items"][1]["detail"])
        self.assertIn("Elytra", losses["items"][2]["detail"])
        self.assertIn("Validated: Dorsal", losses["items"][3]["detail"])

        home_html = self._beacon_and_home_html(since, round_id=ans.round_id)
        for expected in (
            'data-testid="losses-by-mode"',
            'data-testid="loss-mode-source"',
            'data-testid="loss-mode-morph_locate"',
            'data-testid="loss-mode-morph_pair"',
            'data-testid="loss-mode-classify"',
            'data-testid="loss-mode-orient"',
            'bg-red-700" data-testid="loss-bar-source"',
            'bg-red-500" data-testid="loss-bar-morph_locate"',
            'data-testid="losses-info-btn"',
            'data-testid="losses-info-dialog"',
            "Fact Check",
            "Morphology Map",
            "Morphology Picker",
            "Aspect",
            "Naming",
            "checked item",
        ):
            self.assertIn(expected, home_html)
        self.assertEqual(home_html.count('<dialog id="losses-info-dialog"'), 1)
        for removed in (
            'data-testid="losses-worst-mode"',
            'data-testid="losses-items"',
            'data-testid="losses-odd"',
            'data-testid="losses-select"',
            "Most points lost in:",
        ):
            self.assertNotIn(removed, home_html)
        self.assertNotIn("Nothing lost:", home_html)

    def test_zero_penalty_missed_check_does_not_claim_every_item_correct(self):
        now = timezone.now()
        since = now - timedelta(minutes=2)

        # Settled orientation check miss carries 0-pt deduction but correct=False
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_affinis),
            kind=OrientGameAnswer.Kind.SETTLED,
            expected="dorsal",
            choice="lateral",
            correct=False,
            points=0.0,
            answered_at=now,
        )

        recap = self._post_exit(since)
        losses = recap["losses"]
        self.assertEqual(losses["answers"], 1)
        self.assertEqual(losses["wrong"], 1)
        self.assertEqual(losses["lost"], 0)
        self.assertIsNone(losses["top_loss_mode"])
        self.assertEqual(len(losses["items"]), 1)

        home_html = self._beacon_and_home_html(since)
        self.assertIn("No points were deducted", home_html)
        self.assertIn('data-testid="losses-info-btn"', home_html)
        self.assertIn('data-testid="losses-info-dialog"', home_html)
        self.assertNotIn('data-testid="losses-by-mode"', home_html)
        self.assertNotIn("Nothing lost: every checked beetle was fully correct.", home_html)

    def test_clean_mixed_session_reports_zero_losses_and_positive_message(self):
        now = timezone.now()
        since = now - timedelta(minutes=2)
        roi = self.roi(self.t_affinis)

        ans = self.answer(self.user, roi, AFFINIS, when=now)
        self.points(ans)
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_ferr),
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal",
            choice="dorsal",
            correct=True,
            points=2.0,
            answered_at=now,
        )
        FactGameAnswer.objects.create(
            player=self.user,
            question="clean-fc-1",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.SETTLED,
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id="src:1",
            choice=FactGameAnswer.Choice.YES,
            right=True,
            proof=True,
            points_first=45.0,
            points=45.0,
            answered_at=now,
        )

        recap = self._post_exit(since, round_id=ans.round_id)
        losses = recap["losses"]
        self.assertEqual(losses["answers"], 3)
        self.assertEqual(losses["wrong"], 0)
        self.assertEqual(losses["lost"], 0)
        self.assertIsNone(losses["top_loss_mode"])
        self.assertTrue(losses["has_non_beetle"])
        self.assertEqual(losses["items"], [])

        home_html = self._beacon_and_home_html(since, round_id=ans.round_id)
        self.assertIn("Nothing lost: every checked item was fully correct.", home_html)

    def test_open_unvalidated_extra_answers_only_shows_no_points_lost_well_done(self):
        now = timezone.now()
        since = now - timedelta(minutes=2)

        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_affinis, validated=False),
            kind=OrientGameAnswer.Kind.OPEN,
            choice="dorsal",
            correct=None,
            points=1.0,
            answered_at=now,
        )

        recap = self._post_exit(since)
        self.assertEqual(recap["labelled"], 1)
        self.assertEqual(recap["losses"]["answers"], 0)
        self.assertEqual(recap["losses"]["lost"], 0)

        home_html = self._beacon_and_home_html(since)
        self.assertIn("No points were lost, well done!", home_html)


class ExitModalLossesNodeRuntimeAndStaticTests(SimpleTestCase):
    """Node.js DOM runtime tests for game_exit_modal.js and static UI invariant guards."""

    def test_node_syntax_check_passes_on_exit_modal_js(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        res = subprocess.run([node, "--check", str(EXIT_MODAL_JS)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_render_losses_modal_runtime_across_all_modes_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeClassList(el) {
  const set = new Set();
  return {
    add(...cls) { cls.forEach((c) => { if (c) set.add(c); }); el._className = [...set].join(" "); },
    remove(...cls) { cls.forEach((c) => set.delete(c)); el._className = [...set].join(" "); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) set.delete(c); else set.add(c);
      } else if (force) set.add(c); else set.delete(c);
      el._className = [...set].join(" ");
    },
    contains(c) { return set.has(c); },
    syncFrom(str) {
      set.clear();
      String(str || "").split(/\s+/).filter(Boolean).forEach((c) => set.add(c));
      el._className = [...set].join(" ");
    },
  };
}

function createTextNode(text) {
  return { nodeType: 3, textContent: String(text) };
}

function createEl(tag) {
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: "",
    _className: "",
    _text: "",
    title: "",
    disabled: false,
    open: false,
    style: {},
    children: [],
    parentNode: null,
    attrs: {},
    listeners: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    append(...nodes) {
      nodes.forEach((n) => this.appendChild(typeof n === "string" ? createTextNode(n) : n));
    },
    replaceChildren(...nodes) {
      this.children = [];
      this._text = "";
      nodes.forEach((n) => this.appendChild(typeof n === "string" ? createTextNode(n) : n));
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    click() {
      (this.listeners.click || []).forEach((fn) => fn({ target: this, preventDefault() {} }));
    },
    showModal() { this.open = true; },
    close() { this.open = false; },
    closest() { return null; },
  };
  el.classList = makeClassList(el);
  Object.defineProperty(el, "className", {
    get() { return el._className; },
    set(v) { el.classList.syncFrom(v); },
  });
  Object.defineProperty(el, "textContent", {
    get() {
      if (el.children.length) return el.children.map((c) => c.textContent).join("");
      return el._text;
    },
    set(v) {
      el.children = [];
      el._text = String(v);
    },
  });
  return el;
}

function findByTestId(root, tid) {
  if (!root || root.nodeType !== 1) return null;
  if (root.getAttribute("data-testid") === tid) return root;
  for (const child of root.children) {
    const found = findByTestId(child, tid);
    if (found) return found;
  }
  return null;
}

function allTags(root, tag) {
  const out = [];
  if (!root || root.nodeType !== 1) return out;
  if (root.tagName === tag.toUpperCase()) out.push(root);
  for (const c of root.children) out.push(...allTags(c, tag));
  return out;
}

const byId = {};
[
  ["recap", "dialog"],
  ["recap-title", "h2"],
  ["recap-saving", "p"],
  ["recap-line", "p"],
  ["recap-stats", "div"],
  ["recap-points", "strong"],
  ["recap-points-label", "span"],
  ["recap-right", "strong"],
  ["recap-challenge", "strong"],
  ["recap-streak", "strong"],
  ["recap-badges", "div"],
  ["recap-learn", "button"],
  ["recap-home", "a"],
  ["recap-losses-dialog", "dialog"],
  ["recap-losses-body", "div"],
  ["losses-info-dialog", "dialog"],
].forEach(([id, tag]) => {
  const node = createEl(tag);
  node.id = id;
  byId[id] = node;
});
byId["recap"].setAttribute("data-exit-url", "/game/api/exit/");
byId["recap"].setAttribute("data-home-url", "/game/");
byId["recap-learn"].classList.add("hidden");
byId["recap-learn"].disabled = true;

const store = {};
let mockRecapResponse = null;

const sandbox = {
  console,
  Date,
  Math,
  Number,
  String,
  Array,
  Boolean,
  JSON,
  Promise,
  isFinite,
  parseInt,
  decodeURIComponent,
  addEventListener() {},
  FormData: function () { this.append = function () {}; },
  fetch: function () {
    return Promise.resolve({
      ok: true,
      json: () => Promise.resolve(mockRecapResponse),
    });
  },
  navigator: {},
  document: {
    readyState: "complete",
    cookie: "csrftoken=testtoken",
    getElementById(id) { return byId[id] || null; },
    querySelector() { return null; },
    createElement: createEl,
    createTextNode,
    addEventListener() {},
  },
  sessionStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
    removeItem(k) { delete store[k]; },
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sandbox);

const modal = sandbox.window.GameExitModal;
assert(modal && typeof modal.renderLossesModal === "function", "GameExitModal.renderLossesModal missing");
const body = byId["recap-losses-body"];

// Case 1: Aspect-only loss (-4.5 pts) with empty ranks -> clean red bar plot + (i) button, NEVER "Nothing lost"
modal.renderLossesModal(body, {
  answers: 1,
  wrong: 1,
  lost: 4.5,
  ranks: [],
  pair: [],
  odd: [],
  select: [],
  by_mode: [{ key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 4.5, share_pct: 100, bar_width_pct: 100, is_top: true }],
  modes: [{ key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 4.5, share_pct: 100, bar_width_pct: 100, is_top: true }],
  worst_mode: { key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 4.5, share_pct: 100, bar_width_pct: 100, is_top: true },
  top_loss_mode: "Aspect",
  has_non_beetle: false,
  items: [{ mode: "orient", mode_name: "Aspect", icon: "fi-rr-camera-viewfinder", detail: "You said Lateral \u00b7 Validated: Dorsal", lost: 4.5 }],
  tip: "In Aspect, pick Unclear whenever the beetle's aspect is ambiguous rather than guessing.",
});
const t1 = body.textContent;
assert(!t1.includes("checked beetle") && !t1.includes("this session"), "Case 1 must omit redundant subtitle: " + t1);
assert(t1.includes("Points lost by game mode"), "Case 1 chart label: " + t1);
assert(t1.includes("Aspect"), "Case 1 mode name: " + t1);
assert(t1.includes("\u22124.5 pts (100%)"), "Case 1 -4.5 pts (100%): " + t1);
assert(!t1.includes("Most points lost in"), "Case 1 must omit worst-mode banner: " + t1);
assert(!t1.includes("You said Lateral"), "Case 1 must omit item list: " + t1);
assert(!t1.includes("pick Unclear"), "Case 1 must omit tip: " + t1);
assert(!t1.includes("Nothing lost"), "Case 1 must not say Nothing lost: " + t1);
assert(!t1.includes("No points were lost"), "Case 1 must not say No points were lost: " + t1);
assert(!findByTestId(body, "losses-worst-mode"), "Case 1 must not render worst-mode banner");
assert(!findByTestId(body, "losses-items"), "Case 1 must not render items list");
assert.strictEqual(allTags(body, "table").length, 0, "Case 1 must not render tables");
assert(findByTestId(body, "losses-by-mode"), "Case 1 missing by-mode chart");
assert(findByTestId(body, "loss-mode-orient"), "Case 1 missing orient row");
const bar1 = findByTestId(body, "loss-bar-orient");
assert(bar1 && bar1.classList.contains("gem-loss-bar-fill--top"), "Case 1 top bar class");
assert.strictEqual(bar1.style.width, "100%", "Case 1 bar width");
const infoBtn1 = findByTestId(body, "losses-info-btn");
assert(infoBtn1, "Case 1 missing borderless (i) info button");
assert.strictEqual(infoBtn1.getAttribute("data-info-dialog-open"), "losses-info-dialog", "Case 1 info dialog attr");
byId["losses-info-dialog"].open = false;
infoBtn1.click();
assert.strictEqual(byId["losses-info-dialog"].open, true, "Clicking (i) button must open losses-info-dialog");

// Case 2: 2 right Naming + 1 wrong Aspect (-4.5 pts) -> shows ONLY Aspect bar (omits 0-loss Naming)
modal.renderLossesModal(body, {
  answers: 3,
  wrong: 1,
  lost: 4.5,
  ranks: [
    { rank: "subfamily", label: "Subfamily", right: 2, wrong: 0, stopped: 0, lost: 0 },
    { rank: "species", label: "Species", right: 2, wrong: 0, stopped: 0, lost: 0 },
  ],
  pair: [],
  odd: [],
  select: [],
  by_mode: [
    { key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 4.5, share_pct: 100, bar_width_pct: 100, is_top: true },
    { key: "classify", name: "Naming", icon: "fi-rr-search-alt", checked: 2, wrong: 0, lost: 0, share_pct: 0, bar_width_pct: 0, is_top: false },
  ],
  worst_mode: { key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 4.5, share_pct: 100, bar_width_pct: 100, is_top: true },
  top_loss_mode: "Aspect",
  has_non_beetle: false,
  items: [{ mode: "orient", mode_name: "Aspect", icon: "fi-rr-camera-viewfinder", detail: "You said Lateral \u00b7 Validated: Dorsal", lost: 4.5 }],
  tip: "In Aspect, pick Unclear whenever the beetle's aspect is ambiguous rather than guessing.",
});
const t2 = body.textContent;
assert(!t2.includes("checked beetles") && !t2.includes("this session"), "Case 2 must omit redundant subtitle: " + t2);
assert(t2.includes("Aspect"), "Case 2 Aspect bar: " + t2);
assert(findByTestId(body, "loss-mode-orient"), "Case 2 missing orient bar");
assert(!findByTestId(body, "loss-mode-classify"), "Case 2 must omit 0-loss Naming mode");
assert(!t2.includes("Nothing lost"), "Case 2 must not say Nothing lost: " + t2);
assert.strictEqual(allTags(body, "table").length, 0, "Case 2 must render zero tables");

// Case 3: Fact Check + Morphology Map + Morphology Picker losses -> "checked items" and proportional red bars
modal.renderLossesModal(body, {
  answers: 3,
  wrong: 3,
  lost: 70,
  ranks: [],
  pair: [],
  odd: [],
  select: [],
  by_mode: [
    { key: "source", name: "Fact Check", icon: "fi-rr-book-alt", checked: 1, wrong: 1, lost: 45, share_pct: 64, bar_width_pct: 100, is_top: true },
    { key: "morph_locate", name: "Morphology Map", icon: "fi-rr-marker", checked: 1, wrong: 1, lost: 15, share_pct: 21, bar_width_pct: 33, is_top: false },
    { key: "morph_pair", name: "Morphology Picker", icon: "fi-rr-images", checked: 1, wrong: 1, lost: 10, share_pct: 14, bar_width_pct: 22, is_top: false },
  ],
  worst_mode: { key: "source", name: "Fact Check", icon: "fi-rr-book-alt", checked: 1, wrong: 1, lost: 45, share_pct: 64, bar_width_pct: 100, is_top: true },
  top_loss_mode: "Fact Check",
  has_non_beetle: true,
  items: [
    { mode: "source", mode_name: "Fact Check", detail: "Xyleborus affinis (Host plant): decoy statement confirmed", lost: 45 },
    { mode: "morph_locate", mode_name: "Morphology Map", detail: "Pronotum: pin missed target area", lost: 15 },
    { mode: "morph_pair", mode_name: "Morphology Picker", detail: "Elytra: wrong beetle picked", lost: 10 },
  ],
  tip: "In Fact Check, confirm both the species name and the exact value in the linked publication before submitting.",
});
const t3 = body.textContent;
assert(!t3.includes("checked items") && !t3.includes("this session"), "Case 3 must omit redundant subtitle: " + t3);
assert(t3.includes("Fact Check") && t3.includes("Morphology Map") && t3.includes("Morphology Picker"), "Case 3 modes: " + t3);
assert(t3.includes("\u221245 pts (64%)"), "Case 3 Fact Check pts/share: " + t3);
assert(findByTestId(body, "loss-bar-source").classList.contains("gem-loss-bar-fill--top"), "Case 3 source is top");
assert(!findByTestId(body, "loss-bar-morph_locate").classList.contains("gem-loss-bar-fill--top"), "Case 3 morph_locate not top");
assert.strictEqual(findByTestId(body, "loss-bar-morph_locate").style.width, "33%", "Case 3 morph_locate width");
assert.strictEqual(findByTestId(body, "loss-bar-morph_pair").style.width, "22%", "Case 3 morph_pair width");
assert(!t3.includes("Most points lost in"), "Case 3 must omit worst-mode banner: " + t3);
assert(!t3.includes("Nothing lost"), "Case 3 must not say Nothing lost: " + t3);

// Case 4: 0-penalty miss (lost: 0, wrong: 1) -> honest note + (i) button, no empty bar chart
modal.renderLossesModal(body, {
  answers: 1,
  wrong: 1,
  lost: 0,
  by_mode: [{ key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 0, share_pct: 0, bar_width_pct: 0, is_top: false }],
  worst_mode: null,
  has_non_beetle: false,
  items: [{ mode: "orient", mode_name: "Aspect", detail: "You said Lateral \u00b7 Validated: Dorsal", lost: 0 }],
});
const t4 = body.textContent;
assert(t4.includes("No points were deducted"), "Case 4 note: " + t4);
assert(!t4.includes("every checked beetle was fully correct"), "Case 4 must not say fully correct: " + t4);
assert(findByTestId(body, "losses-info-btn"), "Case 4 missing (i) info button");
assert(!findByTestId(body, "losses-by-mode"), "Case 4 must not render empty bar chart");

// Case 5: Clean mixed session (lost: 0, wrong: 0) -> positive message + (i) button
modal.renderLossesModal(body, {
  answers: 3,
  wrong: 0,
  lost: 0,
  by_mode: [
    { key: "source", name: "Fact Check", icon: "fi-rr-book-alt", checked: 1, wrong: 0, lost: 0, share_pct: 0, bar_width_pct: 0, is_top: false },
    { key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 2, wrong: 0, lost: 0, share_pct: 0, bar_width_pct: 0, is_top: false },
  ],
  worst_mode: null,
  has_non_beetle: true,
});
assert(body.textContent.includes("Nothing lost: every checked item was fully correct."), "Case 5 clean: " + body.textContent);
assert(findByTestId(body, "losses-info-btn"), "Case 5 missing (i) info button");

// Case 6: No checked items at all -> "No points were lost, well done!" + (i) button
modal.renderLossesModal(body, { answers: 0, wrong: 0, lost: 0, by_mode: [] });
assert(body.textContent.includes("No points were lost, well done!"), "Case 6 empty: " + body.textContent);
assert(findByTestId(body, "losses-info-btn"), "Case 6 missing (i) info button");

// Case 7: Full open() -> POST exit -> click #recap-learn flow for Aspect-only session
mockRecapResponse = {
  url: "/game/",
  recap: {
    labelled: 1,
    points: -4.5,
    scored: 1,
    right: 0,
    accuracy_tier: "fair",
    challenge: 40,
    challenge_tier: "decent",
    streak: 1,
    level: 1,
    level_name: "Egg",
    today: 1,
    goal: 20,
    badges: [],
    losses: {
      answers: 1,
      wrong: 1,
      lost: 4.5,
      by_mode: [{ key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 4.5, share_pct: 100, bar_width_pct: 100, is_top: true }],
      worst_mode: { key: "orient", name: "Aspect", icon: "fi-rr-camera-viewfinder", checked: 1, wrong: 1, lost: 4.5, share_pct: 100, bar_width_pct: 100, is_top: true },
      top_loss_mode: "Aspect",
      has_non_beetle: false,
      items: [{ mode: "orient", mode_name: "Aspect", detail: "You said Lateral \u00b7 Validated: Dorsal", lost: 4.5 }],
      tip: "In Aspect, pick Unclear whenever the beetle's aspect is ambiguous rather than guessing.",
    },
  },
};

modal.open({});
setImmediate(() => {
  setImmediate(() => {
    assert.strictEqual(byId["recap-points"].textContent, "-4.5", "Recap points should show -4.5, got " + byId["recap-points"].textContent);
    assert.strictEqual(byId["recap-learn"].disabled, false, "Where I lost points button must be enabled");
    assert(!byId["recap-learn"].classList.contains("hidden"), "Where I lost points button must be visible");
    byId["recap-learn"].click();
    assert.strictEqual(byId["recap-losses-dialog"].open, true, "Losses dialog must open");
    assert(byId["recap-losses-body"].textContent.includes("Points lost by game mode"), "Flow chart heading");
    assert(byId["recap-losses-body"].textContent.includes("Aspect"), "Flow mode name");
    assert(byId["recap-losses-body"].textContent.includes("\u22124.5 pts (100%)"), "Flow -4.5 pts (100%)");
    assert(!byId["recap-losses-body"].textContent.includes("Nothing lost"), "Flow must not say Nothing lost");
    assert(findByTestId(byId["recap-losses-body"], "loss-bar-orient"), "Flow red bar");
    const flowInfoBtn = findByTestId(byId["recap-losses-body"], "losses-info-btn");
    assert(flowInfoBtn, "Flow (i) info button");
    byId["losses-info-dialog"].open = false;
    flowInfoBtn.click();
    assert.strictEqual(byId["losses-info-dialog"].open, true, "Flow clicking (i) must open losses-info-dialog");
    console.log(JSON.stringify({ ok: true }));
  });
});
"""
        res = subprocess.run(
            [node, "-e", harness, str(DIGIT_GROUPS_JS), str(EXIT_MODAL_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertEqual(json.loads(res.stdout.strip()), {"ok": True})

    def test_zero_prose_dashes_and_icon_button_invariants_in_touched_files(self):
        templates = [
            TEMPLATES_DIR / "beetles" / "includes" / "game_losses.html",
            TEMPLATES_DIR / "beetles" / "includes" / "game_losses_info_dialog.html",
            TEMPLATES_DIR / "beetles" / "includes" / "game_exit_modal.html",
            TEMPLATES_DIR / "beetles" / "includes" / "game_mode_summaries.html",
            TEMPLATES_DIR / "beetles" / "game_home.html",
        ]
        for path in templates:
            text = path.read_text(encoding="utf-8")
            with self.subTest(template=path.name):
                self.assertEqual(_find_prose_dash_lines(text), [])
                parser = _VisibleTextAndStructureParser()
                parser.feed(text)
                for chunk in parser.text_chunks:
                    self.assertNotIn(" - ", chunk)
                self.assertEqual(parser.buttons_with_gray_400, [])
                self.assertEqual(parser.icons_with_margin, [])

        js_text = EXIT_MODAL_JS.read_text(encoding="utf-8")
        self.assertEqual(_find_prose_dash_lines(js_text), [])
        for quote in ('"', "'"):
            self.assertNotIn(f"{quote} - {quote}", js_text)
