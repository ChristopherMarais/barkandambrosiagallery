"""Tests for unified cross-game confetti (game_confetti.js) and Naming depth-based green/red color gradation."""
import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    game_answer_review,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.areas import GAME_PLAY
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    GamePreference,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
    OrientGameAnswer,
)
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer
from beetlesgallery.beetles_app.test_game import GameCase

User = get_user_model()

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
JS_DIR = BASE / "static" / "js"

HSL_RE = re.compile(r"^hsl\(\s*(\d+)\s*,\s*(\d+)%\s*,\s*(\d+)%\s*\)$")


def _extract_naming_color_js(play_html):
    """Extract the Naming color constants and namingVerdictColor helper from game_play.html."""
    match = re.search(
        r"(const NAMING_GREEN_BY_DEPTH = \[.*?function namingVerdictColor\(review\) \{.*?\n  \})",
        play_html,
        re.S,
    )
    if not match:
        raise AssertionError("Could not find namingVerdictColor helper in game_play.html")
    return match.group(1)


def _parse_hsl(color_str):
    match = HSL_RE.match(color_str or "")
    if not match:
        raise AssertionError(f"Expected hsl(H, S%, L%) color, got {color_str!r}")
    return tuple(int(part) for part in match.groups())


class GameConfettiStaticAndRuntimeTests(SimpleTestCase):
    def test_game_confetti_script_exposes_api_guards_reduced_motion_and_cleans_up(self):
        js = (JS_DIR / "game_confetti.js").read_text(encoding="utf-8")
        self.assertIn("window.GameConfetti = api;", js)
        self.assertIn("window.gameConfetti = api;", js)
        self.assertIn("(prefers-reduced-motion: reduce)", js)
        self.assertIn("pointerEvents = \"none\"", js)
        self.assertIn("var Z_INDEX = 120;", js)
        self.assertIn("showPopover", js)
        self.assertIn("cleanupCanvas", js)
        self.assertIn("removeChild(canvas)", js)
        self.assertIn("clearRect(0, 0, canvas.width, canvas.height)", js)
        # No em-dashes, en-dashes anywhere in game_confetti.js, and no spaced hyphens in any JS string literal
        self.assertNotIn("\u2014", js)
        self.assertNotIn("\u2013", js)
        for literal in re.findall(r'"[^"\n]*"|\'[^\'\n]*\'', js):
            self.assertNotIn(" - ", literal)

    def test_all_game_controllers_wire_confetti_and_exit_modal_on_confetti(self):
        for name in ("orient_game.js", "morph_game.js", "fact_game.js"):
            js = (JS_DIR / name).read_text(encoding="utf-8")
            with self.subTest(script=name):
                self.assertIn("window.GameConfetti", js)
                self.assertIn("GameConfetti.burst(", js)
                self.assertIn("GameConfetti.celebrateForPoints(", js)
                self.assertIn("GameConfetti.forEvent(", js)
                self.assertIn("onConfetti:", js)

        exit_js = (JS_DIR / "game_exit_modal.js").read_text(encoding="utf-8")
        self.assertIn("window.GameConfetti", exit_js)
        self.assertIn("onConfetti:", exit_js)

        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        self.assertIn("js/game_confetti.js", play_html)
        self.assertIn("z-index:120", play_html)
        self.assertIn("window.GameConfetti.celebrateForPoints(", play_html)
        self.assertIn("window.GameConfetti.burst({ canvas:", play_html)

    def test_game_confetti_runtime_behavior_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        confetti_path = str((JS_DIR / "game_confetti.js").resolve())
        harness = r"""
const fs = require("fs");
const vm = require("vm");

function runScenario(reducedMotion, hasDialog) {
  const calls = [];
  const appended = [];
  const removed = [];
  const cleared = [];
  let popoverShown = 0;
  let popoverHidden = 0;
  let scheduledFn = null;

  const body = {
    appendChild(el) {
      el.isConnected = true;
      el.parentNode = body;
      appended.push(el);
      return el;
    },
    removeChild(el) {
      el.isConnected = false;
      el.parentNode = null;
      removed.push(el);
      return el;
    },
  };

  const sandbox = {
    console,
    Math,
    Number,
    Date,
    Boolean,
    Array,
    isFinite,
    setTimeout(fn) {
      scheduledFn = fn;
      return 1;
    },
    clearTimeout() {},
    document: {
      body,
      getElementById() { return null; },
      querySelector(sel) { return sel === "dialog[open]" && hasDialog ? {} : null; },
      createElement(tag) {
        const attrs = {};
        const el = {
          tagName: tag.toUpperCase(),
          id: "",
          width: 800,
          height: 600,
          style: {},
          dataset: {},
          isConnected: false,
          parentNode: null,
          setAttribute(k, v) { attrs[k] = String(v); },
          getAttribute(k) { return attrs[k] || null; },
          removeAttribute(k) { delete attrs[k]; },
          matches(sel) { return sel === ":popover-open" && popoverShown > popoverHidden; },
          showPopover() { popoverShown += 1; },
          hidePopover() { popoverHidden += 1; },
          getContext() {
            return {
              setTransform() {},
              clearRect(...args) { cleared.push(args); },
            };
          },
        };
        return el;
      },
    },
    window: null,
  };
  sandbox.window = sandbox;
  sandbox.addEventListener = () => {};
  sandbox.matchMedia = (q) => ({ matches: q.includes("prefers-reduced-motion: reduce") && reducedMotion });
  sandbox.beetleConfetti = (canvas, kind, size, accent, colour) => {
    calls.push({ kind, size, accent, colour, zIndex: canvas.style.zIndex, pointerEvents: canvas.style.pointerEvents });
  };

  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
  const api = sandbox.window.GameConfetti;

  const zeroResult = api.celebrateForPoints({ points: 0 });
  const negResult = api.celebrateForPoints({ points: -10 });
  const verifiedResult = api.celebrateForPoints({ points: 15, verified: true });
  const openResult = api.celebrateForPoints({ points: 10, verified: false });
  const playersResult = api.celebrateForPoints({ points: 10, verified: false, players: true });
  const levelResult = api.forEvent({ kind: "level", colour: "#f59e0b" });
  const badgeResult = api.forEvent({ kind: "badge", colour: "#22c55e" });
  const goalResult = api.forEvent({ kind: "goal" });
  const defaultBurst = api.burst();

  const beforeCleanupCount = appended.length - removed.length;
  if (scheduledFn) scheduledFn();
  const afterCleanupCount = appended.length - removed.length;

  return {
    aliasMatches: sandbox.window.gameConfetti === api,
    zIndexConst: api.Z_INDEX,
    size45: api.sizeForPoints(45),
    size15: api.sizeForPoints(15),
    size1: api.sizeForPoints(1),
    zeroResult,
    negResult,
    verifiedResult,
    openResult,
    playersResult,
    levelResult,
    badgeResult,
    goalResult,
    defaultBurst,
    calls,
    beforeCleanupCount,
    afterCleanupCount,
    clearedCount: cleared.length,
    popoverShown,
    popoverHidden,
  };
}

const normal = runScenario(false, false);
const withDialog = runScenario(false, true);
const reduced = runScenario(true, false);
console.log(JSON.stringify({ normal, withDialog, reduced }));
"""
        proc = subprocess.run(
            [node, "-e", harness, confetti_path],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)

        normal = data["normal"]
        self.assertTrue(normal["aliasMatches"])
        self.assertGreaterEqual(normal["zIndexConst"], 100)
        self.assertEqual(normal["size45"], 1.0)
        with mock.patch("beetlesgallery.beetles_app.game_tuning.overrides", return_value={}):
            self.assertEqual(normal["size15"], game_answer_review.confetti_size(15))
            self.assertEqual(normal["size1"], game_answer_review.confetti_size(1))
        self.assertFalse(normal["zeroResult"])
        self.assertFalse(normal["negResult"])
        self.assertTrue(normal["verifiedResult"])
        self.assertTrue(normal["openResult"])
        self.assertTrue(normal["playersResult"])
        self.assertTrue(normal["levelResult"])
        self.assertTrue(normal["badgeResult"])
        self.assertTrue(normal["goalResult"])
        self.assertTrue(normal["defaultBurst"])

        # Exact Classic rules: 7 bursts (verified +15, open +10 grey, players +10 purple, level, badge, goal, default)
        self.assertEqual(len(normal["calls"]), 7)
        self.assertEqual(normal["calls"][0]["kind"], "validated")
        self.assertEqual(normal["calls"][0]["colour"], "green")
        self.assertEqual(normal["calls"][0]["zIndex"], "120")
        self.assertEqual(normal["calls"][0]["pointerEvents"], "none")
        self.assertEqual(normal["calls"][1]["kind"], "partial")
        self.assertEqual(normal["calls"][1]["colour"], "grey")
        self.assertEqual(normal["calls"][2]["kind"], "players")
        self.assertEqual(normal["calls"][2]["colour"], "purple")
        self.assertEqual(normal["calls"][3]["kind"], "level")
        self.assertEqual(normal["calls"][3]["accent"], "#f59e0b")
        self.assertEqual(normal["calls"][4]["kind"], "level")
        self.assertEqual(normal["calls"][4]["accent"], "#22c55e")
        self.assertEqual(normal["calls"][5]["kind"], "validated")
        self.assertEqual(normal["calls"][5]["colour"], "green")
        self.assertEqual(normal["calls"][6]["kind"], "validated")
        self.assertEqual(normal["calls"][6]["colour"], "green")

        # Canvas created cleanly and removed on cleanup
        self.assertEqual(normal["beforeCleanupCount"], 1)
        self.assertEqual(normal["afterCleanupCount"], 0)
        self.assertGreaterEqual(normal["clearedCount"], 1)

        # Open <dialog> promotes canvas via popover API and hides cleanly on teardown
        with_dialog = data["withDialog"]
        self.assertGreater(with_dialog["popoverShown"], 0)
        self.assertGreater(with_dialog["popoverHidden"], 0)
        self.assertEqual(with_dialog["afterCleanupCount"], 0)

        # prefers-reduced-motion: reduce suppresses all bursts and never creates a canvas
        reduced = data["reduced"]
        self.assertEqual(reduced["calls"], [])
        self.assertEqual(reduced["beforeCleanupCount"], 0)
        self.assertFalse(reduced["verifiedResult"])
        self.assertFalse(reduced["levelResult"])
        self.assertFalse(reduced["defaultBurst"])


class NamingVerdictColorTests(SimpleTestCase):
    def test_naming_verdict_color_green_and_red_gradients_in_node(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        helper_src = _extract_naming_color_js(play_html)

        # Ensure live review and Back review both apply namingVerdictColor to dot and cell --ring
        self.assertIn("const namingColor = namingVerdictColor(r);", play_html)
        self.assertIn("dot.style.backgroundColor = namingColor;", play_html)
        self.assertIn("const namingColor = namingVerdictColor(review);", play_html)
        self.assertIn('cellEl.style.setProperty("--ring", namingColor);', play_html)
        self.assertIn('#game[data-mode="classify"] .cell.ring-partly', play_html)
        self.assertIn('#game[data-mode="classify"] .rv-verdict.partly', play_html)

        node = shutil.which("node")
        if not node:
            # Pure-Python fallback check on the declared HSL tables
            greens = re.findall(r'"(hsl\(142,\s*\d+%,\s*\d+%\))"', helper_src)
            reds = re.findall(r'"(hsl\(0,\s*\d+%,\s*\d+%\))"', helper_src)
            self.assertEqual(len(greens), 4)
            self.assertEqual(len(reds), 4)
            green_sats = [_parse_hsl(c)[1] for c in greens]
            red_sats = [_parse_hsl(c)[1] for c in reds]
            self.assertEqual(green_sats, sorted(green_sats))
            self.assertEqual(len(set(green_sats)), 4)
            self.assertEqual(red_sats, sorted(red_sats, reverse=True))
            self.assertEqual(len(set(red_sats)), 4)
            return

        script = (
            'const RANKS = ["subfamily", "tribe", "genus", "species"];\n'
            + helper_src
            + "\n"
            + r"""
function makeReview(states, verdict, mode = "classify") {
  return {
    mode,
    verdict,
    skipped: false,
    held: false,
    classify: {
      truth: { name: "Xyleborus affinis", rank: "species", tier: "Verified" },
      ranks: RANKS.map((rank, i) => ({ rank, state: states[i] })),
    },
  };
}

const out = {
  // Correct (no wrong ranks): depth 1..4
  correct_subfamily: namingVerdictColor(makeReview(["right", "stopped", "stopped", "stopped"], "partly")),
  correct_tribe: namingVerdictColor(makeReview(["right", "right", "stopped", "stopped"], "partly")),
  correct_genus: namingVerdictColor(makeReview(["right", "right", "right", "stopped"], "partly")),
  correct_species: namingVerdictColor(makeReview(["right", "right", "right", "right"], "right")),

  // Incorrect (at least one wrong rank): shallowest wrong rank 1..4
  wrong_subfamily: namingVerdictColor(makeReview(["wrong", "after", "after", "after"], "wrong")),
  wrong_tribe: namingVerdictColor(makeReview(["right", "wrong", "after", "after"], "wrong")),
  wrong_genus: namingVerdictColor(makeReview(["right", "right", "wrong", "after"], "wrong")),
  wrong_species: namingVerdictColor(makeReview(["right", "right", "right", "wrong"], "wrong")),

  // Edge cases
  missing_tribe_wrong_species: namingVerdictColor(makeReview(["right", null, "right", "wrong"], "wrong")),
  unvalidated: namingVerdictColor({
    mode: "classify",
    verdict: null,
    skipped: false,
    held: false,
    classify: {
      truth: null,
      ranks: RANKS.map((rank) => ({ rank, yours: "X", players: null, ai: null })),
    },
  }),
  skipped: namingVerdictColor({ mode: "classify", skipped: true, verdict: null }),
  pair_partly: namingVerdictColor({ mode: "pair", verdict: "partly", pair: { truth: "Same genus" } }),
  flat_ranks_wrong_genus: namingVerdictColor({
    mode: "classify",
    verdict: "wrong",
    ranks: [
      { rank: "subfamily", status: "right" },
      { rank: "tribe", status: "right" },
      { rank: "genus", status: "wrong" },
    ],
  }),
};
console.log(JSON.stringify(out));
"""
        )
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)

        # Correct depths 1..4: ALL hue 142 (green), NEVER orange, strictly increasing saturation from subfamily -> species
        correct_colors = [
            res["correct_subfamily"],
            res["correct_tribe"],
            res["correct_genus"],
            res["correct_species"],
        ]
        correct_hsl = [_parse_hsl(c) for c in correct_colors]
        for color, (h, s, _l) in zip(correct_colors, correct_hsl):
            self.assertEqual(h, 142, f"Expected green hue 142, got {color}")
            self.assertNotIn("f97316", color.lower())
        correct_sats = [s for _h, s, _l in correct_hsl]
        self.assertLess(correct_sats[0], correct_sats[1])
        self.assertLess(correct_sats[1], correct_sats[2])
        self.assertLess(correct_sats[2], correct_sats[3])

        # Wrong depths 1..4: ALL hue 0 (red), strictly decreasing saturation from subfamily -> species
        wrong_colors = [
            res["wrong_subfamily"],
            res["wrong_tribe"],
            res["wrong_genus"],
            res["wrong_species"],
        ]
        wrong_hsl = [_parse_hsl(c) for c in wrong_colors]
        for color, (h, _s, _l) in zip(wrong_colors, wrong_hsl):
            self.assertEqual(h, 0, f"Expected red hue 0, got {color}")
        wrong_sats = [s for _h, s, _l in wrong_hsl]
        self.assertGreater(wrong_sats[0], wrong_sats[1])
        self.assertGreater(wrong_sats[1], wrong_sats[2])
        self.assertGreater(wrong_sats[2], wrong_sats[3])

        # Edge cases
        self.assertEqual(res["missing_tribe_wrong_species"], res["wrong_species"])
        self.assertEqual(res["flat_ranks_wrong_genus"], res["wrong_genus"])
        self.assertIsNone(res["unvalidated"])
        self.assertIsNone(res["skipped"])
        self.assertIsNone(res["pair_partly"])


class AllGameShellsConfettiIntegrationTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        morph_game.clear_cache()
        self.client.force_login(self.user)
        GamePreference.objects.update_or_create(player=self.user, defaults={"granted_perks": ["all"]})

    def test_all_four_game_shells_load_game_confetti_and_logo(self):
        src = KnowledgeSource.objects.create(
            source_id="src:confetti-shell",
            kind="paper",
            citation="Synthetic Confetti Study (2026)",
            url="https://example.org/paper/confetti",
        )
        fact = KnowledgeFact.objects.create(
            fact_id="f:confetti-1",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-confetti",
            label="Pinus sylvestris",
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=fact, source=src, supports=True, url="https://example.org/paper/confetti",
        )
        cache.clear()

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
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 200)
                    html = resp.content.decode("utf-8")
                    self.assertIn("window.BEETLE_LOGO_URL", html)
                    self.assertIn("js/beetle_confetti.js", html)
                    self.assertIn("js/game_confetti.js", html)

    def test_celebrate_points_matches_classic_rules(self):
        self.assertIsNone(game_answer_review.celebrate_points(0))
        self.assertIsNone(game_answer_review.celebrate_points(-5))

        verified = game_answer_review.celebrate_points(15, verified=True, complete=True)
        self.assertEqual(
            verified,
            {"kind": "validated", "size": game_answer_review.confetti_size(15), "colour": "green"},
        )

        open_small = game_answer_review.celebrate_points(1, verified=False)
        self.assertEqual(
            open_small,
            {"kind": "pop", "size": game_answer_review.confetti_size(1), "colour": "grey"},
        )

        open_med = game_answer_review.celebrate_points(10, verified=False)
        self.assertEqual(
            open_med,
            {"kind": "partial", "size": game_answer_review.confetti_size(10), "colour": "grey"},
        )

        players_small = game_answer_review.celebrate_points(1, verified=False, players=True)
        self.assertEqual(
            players_small,
            {"kind": "pop", "size": game_answer_review.confetti_size(1), "colour": "purple"},
        )

        players_med = game_answer_review.celebrate_points(10, verified=False, players=True)
        self.assertEqual(
            players_med,
            {"kind": "players", "size": game_answer_review.confetti_size(10), "colour": "purple"},
        )

    def test_orient_answer_returns_celebrate_only_on_positive_points(self):
        roi_check = self.roi(self.t_affinis, validated=True)
        roi_check.aspect = "dorsal"
        roi_check.save(update_fields=["aspect"])
        row_ok = OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi_check,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal",
        )
        res_ok = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": row_ok.pk, "choice": "dorsal", "seconds": 2}),
            content_type="application/json",
        )
        self.assertEqual(res_ok.status_code, 200)
        body_ok = res_ok.json()
        self.assertGreater(body_ok["result"]["points"], 0)
        self.assertEqual(body_ok["celebrate"]["kind"], "validated")
        self.assertEqual(body_ok["celebrate"]["colour"], "green")

        roi_wrong = self.roi(self.t_ferr, validated=True)
        roi_wrong.aspect = "lateral"
        roi_wrong.save(update_fields=["aspect"])
        row_bad = OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi_wrong,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="lateral",
        )
        res_bad = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": row_bad.pk, "choice": "dorsal", "seconds": 2}),
            content_type="application/json",
        )
        self.assertEqual(res_bad.status_code, 200)
        body_bad = res_bad.json()
        self.assertLessEqual(body_bad["result"]["points"], 0)
        self.assertIsNone(body_bad["celebrate"])

        roi_open = self.roi(self.t_plat, validated=True)
        roi_open.aspect = ""
        roi_open.save(update_fields=["aspect"])
        row_open = OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi_open,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
        )
        res_open = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": row_open.pk, "choice": "dorsal", "seconds": 2}),
            content_type="application/json",
        )
        self.assertEqual(res_open.status_code, 200)
        body_open = res_open.json()
        self.assertGreater(body_open["result"]["points"], 0)
        self.assertEqual(body_open["celebrate"]["colour"], "grey")

        # Peer agrees on the same unknown aspect -> purple confetti
        peer_agree = User.objects.create_user(username="peer_agree_aspect", password="pw")
        AreaGrant.objects.get_or_create(user=peer_agree, area=GAME_PLAY, defaults={"allowed": True})
        row_agree = OrientGameAnswer.objects.create(
            player=peer_agree,
            beetle=roi_open,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
        )
        self.client.force_login(peer_agree)
        res_agree = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": row_agree.pk, "choice": "dorsal", "seconds": 2}),
            content_type="application/json",
        )
        self.assertEqual(res_agree.status_code, 200)
        body_agree = res_agree.json()
        self.assertGreater(body_agree["result"]["points"], 0)
        self.assertEqual(body_agree["celebrate"]["colour"], "purple")

        # Peer disagrees on an unknown aspect -> grey confetti (never purple)
        peer_disagree = User.objects.create_user(username="peer_disagree_aspect", password="pw")
        AreaGrant.objects.get_or_create(user=peer_disagree, area=GAME_PLAY, defaults={"allowed": True})
        row_disagree = OrientGameAnswer.objects.create(
            player=peer_disagree,
            beetle=roi_open,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
        )
        self.client.force_login(peer_disagree)
        res_disagree = self.client.post(
            reverse("orient_game_answer"),
            data=json.dumps({"id": row_disagree.pk, "choice": "ventral", "seconds": 2}),
            content_type="application/json",
        )
        self.assertEqual(res_disagree.status_code, 200)
        body_disagree = res_disagree.json()
        self.assertGreater(body_disagree["result"]["points"], 0)
        self.assertEqual(body_disagree["celebrate"]["colour"], "grey")
        self.client.force_login(self.user)

    def test_morph_answer_returns_celebrate_only_on_positive_points(self):
        roi_a = self.roi(self.t_affinis, validated=True)
        roi_b = self.roi(self.t_ferr, validated=True)
        shown_match = {
            "format": MorphGameAnswer.Format.MATCH_BEETLE,
            "target_slot": 0,
            "body_part_display": "pronotum",
            "character_label": "shape",
            "recorded_state": "rounded",
            "slots": [
                {"beetle_id": str(roi_a.id), "species_id": self.t_affinis.valid_species_id, "species_name": "Xyleborus affinis", "state": "rounded"},
                {"beetle_id": str(roi_b.id), "species_id": self.t_ferr.valid_species_id, "species_name": "Xyleborus ferrugineus", "state": "elongate"},
            ],
        }
        row_win = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-morph-win",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            body_region="pronotum",
            shown=shown_match,
        )
        res_win = self.client.post(reverse("morph_game_answer"), {"id": str(row_win.pk), "pick": "0", "seconds": "3"})
        self.assertEqual(res_win.status_code, 200)
        body_win = res_win.json()
        self.assertGreater(body_win["points"], 0)
        self.assertEqual(body_win["celebrate"]["kind"], "validated")
        self.assertEqual(body_win["celebrate"]["colour"], "green")

        row_loss = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-morph-loss",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            body_region="pronotum",
            shown=shown_match,
        )
        res_loss = self.client.post(reverse("morph_game_answer"), {"id": str(row_loss.pk), "pick": "1", "seconds": "3"})
        self.assertEqual(res_loss.status_code, 200)
        body_loss = res_loss.json()
        self.assertLessEqual(body_loss["points"], 0)
        self.assertIsNone(body_loss["celebrate"])

    def test_fact_answer_returns_celebrate_only_on_positive_points(self):
        src = KnowledgeSource.objects.create(
            source_id="src:fc-confetti",
            kind="paper",
            citation="Synthetic Fact Study (2026)",
            url="https://example.org/paper/fc-confetti",
        )
        fact = KnowledgeFact.objects.create(
            fact_id="f:fc-confetti-1",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-fc",
            label="Quercus robur",
            level="high",
            by_people=True,
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=fact, source=src, supports=True, url="https://example.org/paper/fc-confetti",
        )
        shown = {
            "name": "Xyleborus affinis",
            "citation": src.citation,
            "where": "p. 1",
            "link": src.url,
            "source_kind": "paper",
            "statement": {"label": "Quercus robur", "target": "gbif:host-fc", "group": "", "text": "Quercus robur"},
        }
        row_ok = FactGameAnswer.objects.create(
            player=self.user,
            question="q-fc-ok",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.SETTLED,
            fact_id=fact.fact_id,
            subject=fact.subject,
            section="hosts",
            predicate="has_host",
            source_id=src.source_id,
            shown=shown,
        )
        res_ok = self.client.post(reverse("fact_game_answer"), {"id": str(row_ok.pk), "pick": "yes", "seconds": "4"})
        self.assertEqual(res_ok.status_code, 200)
        body_ok = res_ok.json()
        self.assertGreater(body_ok["points"], 0)
        self.assertEqual(body_ok["celebrate"]["kind"], "validated")
        self.assertEqual(body_ok["celebrate"]["colour"], "green")

        row_fail = FactGameAnswer.objects.create(
            player=self.user,
            question="q-fc-fail",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.MADE,
            fact_id="",
            subject=fact.subject,
            section="hosts",
            predicate="has_host",
            source_id=src.source_id,
            shown={
                **shown,
                "statement": {"label": "Fagus sylvatica", "target": "gbif:host-made", "group": "", "text": "Fagus sylvatica"},
            },
        )
        res_fail = self.client.post(reverse("fact_game_answer"), {"id": str(row_fail.pk), "pick": "yes", "seconds": "4"})
        self.assertEqual(res_fail.status_code, 200)
        body_fail = res_fail.json()
        self.assertLessEqual(body_fail["points"], 0)
        self.assertIsNone(body_fail["celebrate"])
