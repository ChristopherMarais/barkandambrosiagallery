"""
Tests for Find Them All mother-taxa lineage display across:
1. Backend helper ``game.select_lineage`` (strict anti-leak + blank intermediate rank handling).
2. Active item payload (``game_start`` / ``_item_payload``), live & past review (``game_answer_review``),
   and History round review (``game_feedback`` + ``game_round_review``).
3. Frontend DOM & interactive taxonomy popover behavior in ``game_play.html`` (active round + Last review)
   and ``game_round_review.html`` (History review), verified via Node.js execution.
"""
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import game, game_answer_review, game_feedback, game_views
from beetlesgallery.beetles_app.models import GameAnswer, GameRound
from beetlesgallery.beetles_app.test_game_select_all import SelectCase
from beetlesgallery.beetles_app.testing import make_taxon

TEMPLATES = Path(__file__).resolve().parent.parent / "templates" / "beetles"
GAME_PLAY = TEMPLATES / "game_play.html"
ROUND_REVIEW = TEMPLATES / "game_round_review.html"
PROSE_DASH_RE = re.compile(r"[\u2014\u2013]|&mdash;| - ")


class _ScriptCollector(HTMLParser):
    """Collect text inside <script> elements without HTML regexes."""

    def __init__(self):
        super().__init__()
        self._in_script = False
        self._buf = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self._in_script = True
            self._buf = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_script:
            self.scripts.append("".join(self._buf))
            self._in_script = False
            self._buf = []

    def handle_data(self, data):
        if self._in_script:
            self._buf.append(data)


def _largest_script(path):
    parser = _ScriptCollector()
    parser.feed(path.read_text(encoding="utf-8"))
    return max(parser.scripts, key=len)


class SelectLineageHelperTests(SimpleTestCase):
    """Unit tests for ``game.select_lineage`` covering all ranks, anti-leak, and blank intermediates."""

    FULL_GROUP = {
        "subfamily": "Scolytinae",
        "tribe": "Ipini",
        "genus": "Ips",
        "species": "Ips typographus",
    }

    def test_caps_strictly_at_rank_and_never_leaks_deeper_ranks(self):
        self.assertEqual(
            game.select_lineage(self.FULL_GROUP, "subfamily"),
            [{"rank": "subfamily", "name": "Scolytinae"}],
        )
        self.assertEqual(
            game.select_lineage(self.FULL_GROUP, "tribe"),
            [
                {"rank": "subfamily", "name": "Scolytinae"},
                {"rank": "tribe", "name": "Ipini"},
            ],
        )
        self.assertEqual(
            game.select_lineage(self.FULL_GROUP, "genus"),
            [
                {"rank": "subfamily", "name": "Scolytinae"},
                {"rank": "tribe", "name": "Ipini"},
                {"rank": "genus", "name": "Ips"},
            ],
        )
        self.assertEqual(
            game.select_lineage(self.FULL_GROUP, "species"),
            [
                {"rank": "subfamily", "name": "Scolytinae"},
                {"rank": "tribe", "name": "Ipini"},
                {"rank": "genus", "name": "Ips"},
                {"rank": "species", "name": "Ips typographus"},
            ],
        )

    def test_skips_missing_or_blank_intermediate_ranks_cleanly(self):
        blank_tribe = {"subfamily": "Scolytinae", "tribe": "   ", "genus": "Ips", "species": "Ips typographus"}
        self.assertEqual(
            game.select_lineage(blank_tribe, "genus"),
            [
                {"rank": "subfamily", "name": "Scolytinae"},
                {"rank": "genus", "name": "Ips"},
            ],
        )
        missing_tribe = {"subfamily": "Scolytinae", "genus": "Ips", "species": "Ips typographus"}
        self.assertEqual(
            game.select_lineage(missing_tribe, "species"),
            [
                {"rank": "subfamily", "name": "Scolytinae"},
                {"rank": "genus", "name": "Ips"},
                {"rank": "species", "name": "Ips typographus"},
            ],
        )

    def test_handles_invalid_inputs_defensively(self):
        self.assertEqual(game.select_lineage(None, "genus"), [])
        self.assertEqual(game.select_lineage({}, "genus"), [])
        self.assertEqual(game.select_lineage(self.FULL_GROUP, "family"), [])
        self.assertEqual(game.select_lineage(self.FULL_GROUP, ""), [])


class SelectPayloadAndReviewTests(SelectCase):
    """End-to-end backend payload checks across active play, Last review, and History review."""

    def test_active_payload_includes_mother_taxa_up_to_rank_for_all_ranks(self):
        for rank in game.RANKS:
            with self.subTest(rank=rank):
                cache.clear()
                GameRound.objects.all().delete()
                self.at(rank)
                with override_settings(GAME_ROUND_SIZE=1):
                    rnd, item = self.play("select")
                expected_ranks = list(game.RANKS[: game.RANKS.index(rank) + 1])
                self.assertEqual([entry["rank"] for entry in item["lineage"]], expected_ranks)
                self.assertEqual(item["lineage"][-1], {"rank": rank, "name": item["target"]})
                # Deeper ranks must never appear in the serialized item payload
                deeper = set(game.RANKS[game.RANKS.index(rank) + 1 :])
                self.assertTrue(deeper.isdisjoint({entry["rank"] for entry in item["lineage"]}))

    def test_active_payload_never_leaks_deeper_keys_even_if_stored_group_has_extras(self):
        tiles = self.rois["affinis"][:2] + self.rois["plat" if "plat" in self.rois else "cylindrus"][:2]
        polluted_group = {
            "subfamily": "Scolytinae",
            "tribe": "Xyleborini",
            "genus": "Xyleborus",
            "species": "Xyleborus affinis",
        }
        rnd = GameRound.objects.create(
            player=self.user,
            mode="select",
            items=[{
                "a": str(tiles[0].id),
                "b": None,
                "check": True,
                "mode": "select",
                "tiles": [str(t.id) for t in tiles],
                "rank": "genus",
                "group": polluted_group,
                "size": len(tiles),
            }],
        )
        payload = game_views._item_payload(rnd, 0)
        self.assertEqual(
            payload["lineage"],
            [
                {"rank": "subfamily", "name": "Scolytinae"},
                {"rank": "tribe", "name": "Xyleborini"},
                {"rank": "genus", "name": "Xyleborus"},
            ],
        )
        self.assertNotIn("affinis", json.dumps(payload))

    def test_active_payload_handles_blank_tribe_gracefully(self):
        no_tribe_taxon = make_taxon(
            subfamily="Scolytinae",
            tribe="",
            genus="Ambrosiophilus",
            species="atratus",
            scientific_name="Ambrosiophilus atratus",
        )
        tiles = [self.roi(no_tribe_taxon), self.roi(no_tribe_taxon), self.rois["cylindrus"][0], self.rois["cylindrus"][1]]
        rnd = GameRound.objects.create(
            player=self.user,
            mode="select",
            items=[{
                "a": str(tiles[0].id),
                "b": None,
                "check": True,
                "mode": "select",
                "tiles": [str(t.id) for t in tiles],
                "rank": "genus",
                "group": {"subfamily": "Scolytinae", "tribe": "", "genus": "Ambrosiophilus"},
                "size": len(tiles),
            }],
        )
        payload = game_views._item_payload(rnd, 0)
        self.assertEqual(
            payload["lineage"],
            [
                {"rank": "subfamily", "name": "Scolytinae"},
                {"rank": "genus", "name": "Ambrosiophilus"},
            ],
        )

    def test_odd_one_out_payload_never_includes_lineage_or_target(self):
        tiles = [self.rois["affinis"][0], self.rois["affinis"][1], self.rois["affinis"][2], self.rois["cylindrus"][0]]
        rnd = GameRound.objects.create(
            player=self.user,
            mode="odd",
            items=[{
                "a": str(tiles[3].id),
                "b": None,
                "check": True,
                "mode": "odd",
                "tiles": [str(t.id) for t in tiles],
                "rank": "genus",
                "group": game.lineage(self.t_affinis, "genus"),
                "size": len(tiles),
            }],
        )
        payload = game_views._item_payload(rnd, 0)
        self.assertNotIn("lineage", payload)
        self.assertNotIn("target", payload)

    def test_live_review_past_review_and_history_review_carry_lineage_without_leaks(self):
        rnd, item = self.grid("genus")
        members = self.members(rnd, item)
        answer_data = self.answer(rnd, item, picks=members).json()
        expected = item["lineage"]

        # Live review payload (returned by game_answer)
        self.assertEqual(answer_data["review"]["grid"]["lineage"], expected)
        self.assertEqual([e["rank"] for e in answer_data["review"]["grid"]["lineage"]], ["subfamily", "tribe", "genus"])

        # Past review payload (used by Last after page reload)
        past_res = self.client.get(reverse("game_past_review", args=[rnd.id, item["index"]]))
        self.assertEqual(past_res.status_code, 200)
        self.assertEqual(past_res.json()["review"]["grid"]["lineage"], expected)

        # History round review payload & rendered page
        game.finish_round(rnd)
        fb = game_feedback.round_feedback(rnd)["items"][0]
        self.assertEqual(fb["truth_select"]["lineage"], expected)
        review_page = self.client.get(reverse("game_round_review", args=[rnd.id]))
        self.assertEqual(review_page.status_code, 200)
        html = review_page.content.decode()
        self.assertIn("rv-select-lineage", html)
        self.assertIn(expected[0]["name"], html)

    def test_skipped_select_review_does_not_leak_grid_lineage(self):
        rnd, item = self.grid("genus")
        data = self.answer(rnd, item, skipped=True).json()
        self.assertNotIn("grid", data["review"])

    def test_history_and_past_review_handle_blank_tribe_gracefully(self):
        no_tribe = make_taxon(
            subfamily="Scolytinae",
            tribe="",
            genus="Ambrosiophilus",
            species="atratus",
            scientific_name="Ambrosiophilus atratus",
        )
        tiles = [self.roi(no_tribe), self.roi(no_tribe), self.rois["cylindrus"][0], self.rois["cylindrus"][1]]
        group = {"subfamily": "Scolytinae", "tribe": "", "genus": "Ambrosiophilus", "species": "Ambrosiophilus atratus"}
        rnd = GameRound.objects.create(player=self.user, mode="select", items=[{
            "a": str(tiles[0].id),
            "b": None,
            "check": True,
            "mode": "select",
            "tiles": [str(t.id) for t in tiles],
            "rank": "genus",
            "group": group,
            "size": 4,
        }])
        GameAnswer.objects.create(
            round=rnd,
            player=self.user,
            mode="select",
            index=0,
            roi=tiles[0],
            is_check=True,
            picks=[0, 1],
            tiles=[str(t.id) for t in tiles],
            grid_rank="genus",
            grid_group=group,
        )
        past = game_answer_review.past(rnd, 0)
        expected = [
            {"rank": "subfamily", "name": "Scolytinae"},
            {"rank": "genus", "name": "Ambrosiophilus"},
        ]
        self.assertEqual(past["grid"]["lineage"], expected)
        game.finish_round(rnd)
        fb = game_feedback.round_feedback(rnd)["items"][0]
        self.assertEqual(fb["truth_select"]["lineage"], expected)


class FrontendMotherTaxaBehaviorTests(SimpleTestCase):
    """Static markup/hygiene checks plus Node.js execution of real inline JS from both templates."""

    def test_templates_contain_expected_markers_and_no_prose_dashes_in_new_code(self):
        play_html = GAME_PLAY.read_text(encoding="utf-8")
        for marker in (
            'id="select-lineage"',
            'data-testid="select-lineage"',
            'id="select-taxonomy-dialog"',
            'data-testid="select-taxonomy-dialog"',
            'id="select-taxonomy-list"',
            'data-testid="select-taxonomy-list"',
            "function renderSelectPrompt(",
            "function buildReviewSelectPrompt(",
            "Taxonomy from subfamily",
        ):
            self.assertIn(marker, play_html)
        self.assertNotIn('id="select-taxonomy-pop"', play_html)
        self.assertNotIn("select-target-chev", play_html)

        # Check new JS helper block in game_play.html for prose dashes
        js_block = play_html[
            play_html.index("// Find Them All mother-taxa lineage:") : play_html.index("// Lay the tiles (#602):")
        ]
        self.assertIsNone(PROSE_DASH_RE.search(js_block), "New game_play.html JS must not contain prose dashes")

        review_html = ROUND_REVIEW.read_text(encoding="utf-8")
        for marker in (
            "function normalizeSelectLineage(",
            'data-testid="rv-select-lineage"',
            'data-testid="rv-select-target-btn"',
            'id="rv-select-taxonomy-dialog"',
            'data-testid="rv-select-taxonomy-dialog"',
            'id="rv-select-taxonomy-list"',
            "data-rv-tax-toggle",
        ):
            self.assertIn(marker, review_html)
        self.assertNotIn('data-testid="rv-select-taxonomy-pop"', review_html)
        self.assertNotIn("rv-select-target-chev", review_html)

        review_css_block = review_html[
            review_html.index("/* Find Them All mother-taxa prompt and taxonomy card */") : review_html.index("/* A computer (lg")
        ]
        self.assertIsNone(PROSE_DASH_RE.search(review_css_block), "New game_round_review.html CSS must not contain prose dashes")

    def test_game_play_js_renders_mother_taxa_italics_popover_and_anti_leak_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        script = _largest_script(GAME_PLAY)
        start = script.index("// Find Them All mother-taxa lineage:")
        end = script.index("// Lay the tiles (#602):", start)
        extracted = script[start:end]

        harness = r"""
const RANKS = ["subfamily", "tribe", "genus", "species"];
const byId = new Map();
const docListeners = {};

function makeEl(tag, id) {
  const classes = new Set();
  const listeners = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: id || "",
    get className() { return Array.from(classes).join(" "); },
    set className(v) {
      classes.clear();
      String(v || "").split(/\s+/).filter(Boolean).forEach((c) => classes.add(c));
    },
    title: "",
    type: "",
    attrs: {},
    dataset: {},
    children: [],
    parentNode: null,
    _text: "",
    classList: {
      add(...cs) { cs.forEach((c) => { if (c) classes.add(c); }); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      toggle(c, force) {
        const on = force === undefined ? !classes.has(c) : Boolean(force);
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
      contains(c) { return classes.has(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    click() {
      const ev = { target: this, stopPropagation() {}, preventDefault() {} };
      (listeners.click || []).forEach((fn) => fn(ev));
    },
    append(...kids) {
      for (const k of kids) {
        if (k === null || k === undefined || k === "") continue;
        if (typeof k === "string" || typeof k === "number") {
          this.children.push({ nodeType: 3, textContent: String(k) });
        } else {
          k.parentNode = this;
          this.children.push(k);
        }
      }
    },
    replaceChildren(...kids) {
      this.children = [];
      this.append(...kids);
    },
    contains(other) {
      if (other === this) return true;
      for (const c of this.children) {
        if (c && typeof c.contains === "function" && c.contains(other)) return true;
      }
      return false;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children || []) {
          if (!c || c.nodeType === 3) continue;
          let match = false;
          if (sel === "[data-select-tax-toggle]") match = Boolean(c.dataset && c.dataset.selectTaxToggle);
          else if (sel === ".select-tax-pop") match = c.className.split(/\s+/).includes("select-tax-pop") || c.classList.contains("select-tax-pop");
          else if (sel === ".select-tax-pop:not(.hidden)") match = (c.className.split(/\s+/).includes("select-tax-pop") || c.classList.contains("select-tax-pop")) && !c.classList.contains("hidden");
          else if (sel === "em") match = c.tagName === "EM";
          else if (sel === ".select-lineage-sep") match = c.className.split(/\s+/).includes("select-lineage-sep");
          else if (sel === ".select-tax-row") match = c.className.split(/\s+/).includes("select-tax-row");
          else if (sel === "a") match = c.tagName === "A";
          if (match) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    get textContent() {
      if (this.children.length) return this.children.map((c) => c.textContent).join("");
      return this._text;
    },
    set textContent(v) {
      this.children = [];
      this._text = String(v);
    },
  };
  if (id) byId.set(id, el);
  return el;
}

const document = {
  createElement: (tag) => makeEl(tag),
  addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
};
const $ = (id) => byId.get(id) || null;
const root = makeEl("div", "game");
const selectBox = makeEl("div", "select");
const selectLineage = makeEl("div", "select-lineage");
selectLineage.classList.add("hidden");
const selectPrompt = makeEl("p", "select-prompt");
const selectDlg = makeEl("dialog", "select-taxonomy-dialog");
selectDlg.open = false;
selectDlg.showModal = function () { this.open = true; };
selectDlg.close = function () { this.open = false; };
const selectList = makeEl("dl", "select-taxonomy-list");
const selectClose = makeEl("button", "select-taxonomy-close");
const selectCloseBtn = makeEl("button", "select-taxonomy-close-btn");
selectDlg.append(selectList, selectClose, selectCloseBtn);
selectBox.append(selectLineage, selectPrompt);
const previousReview = makeEl("div", "previous-review");
const outsideNode = makeEl("div", "outside");
root.append(selectBox, previousReview, selectDlg, outsideNode);
""" + extracted + r"""

// 1. Subfamily round: concise prompt, no mother taxa breadcrumb, no modal trigger, strict anti-leak
const subName = renderSelectPrompt("Scolytinae", "subfamily", [
  { rank: "subfamily", name: "Scolytinae" },
  { rank: "tribe", name: "LeakedTribe" },
  { rank: "genus", name: "LeakedGenus" },
]);
selectPrompt.replaceChildren("Select every ", subName);
const subfamilyOut = {
  promptText: selectPrompt.textContent,
  targetTag: subName.tagName,
  lineageHidden: selectLineage.classList.contains("hidden"),
  hasLineageClass: selectBox.classList.contains("has-lineage"),
  rootHasClass: root.classList.contains("has-select-lineage"),
  popText: selectList.textContent,
  links: selectBox.querySelectorAll("a").length,
};

// 2. Tribe round: Subfamily mother taxon shown upright, target opens modal dialog, backdrop click closes it
const tribeName = renderSelectPrompt("Ipini", "tribe", [
  { rank: "subfamily", name: "Scolytinae" },
  { rank: "tribe", name: "Ipini" },
  { rank: "genus", name: "SecretGenus" },
]);
selectPrompt.replaceChildren("Select every ", tribeName);
const tribeBeforeOpen = selectTaxPopOpen();
tribeName.click();
const tribeAfterOpen = selectTaxPopOpen();
const tribeHasPopup = tribeName.getAttribute("aria-haspopup");
const tribeControls = tribeName.getAttribute("aria-controls");
const tribeRows = selectList.querySelectorAll(".select-tax-row").map((r) => ({ rank: r.dataset.rank, text: r.textContent }));
// Backdrop click closes modal
selectDlg.click();
const tribeAfterOutside = selectTaxPopOpen();
// Re-open via lineage button and close via Close button
selectLineage.querySelector("[data-select-tax-toggle]").click();
const tribeReopened = selectTaxPopOpen();
selectCloseBtn.click();
const tribeAfterCloseBtn = selectTaxPopOpen();
const tribeOut = {
  lineageText: selectLineage.textContent,
  lineageHidden: selectLineage.classList.contains("hidden"),
  lineageSeps: selectLineage.querySelectorAll(".select-lineage-sep").length,
  promptText: selectPrompt.textContent,
  targetTag: tribeName.tagName,
  targetItalics: tribeName.querySelectorAll("em").length,
  beforeOpen: tribeBeforeOpen,
  afterOpen: tribeAfterOpen,
  hasPopup: tribeHasPopup,
  controls: tribeControls,
  afterOutside: tribeAfterOutside,
  reopened: tribeReopened,
  afterCloseBtn: tribeAfterCloseBtn,
  rows: tribeRows,
  links: selectBox.querySelectorAll("a").length,
};

// 3. Genus round: Subfamily › Tribe above, italicized genus target, no species leak
const genusName = renderSelectPrompt("Ips", "genus", [
  { rank: "subfamily", name: "Scolytinae" },
  { rank: "tribe", name: "Ipini" },
  { rank: "genus", name: "Ips" },
  { rank: "species", name: "Ips secretus" },
]);
selectPrompt.replaceChildren("Select every ", genusName);
const genusOut = {
  lineageText: selectLineage.textContent,
  lineageSeps: selectLineage.querySelectorAll(".select-lineage-sep").length,
  promptText: selectPrompt.textContent,
  targetItalics: genusName.querySelectorAll("em").map((e) => e.textContent),
  popText: selectList.textContent,
  rows: selectList.querySelectorAll(".select-tax-row").map((r) => ({ rank: r.dataset.rank, isTarget: r.className.includes("is-target") })),
};

// 4. Genus round with blank tribe: no dangling separator, only 2 rows
const noTribeName = renderSelectPrompt("Ambrosiophilus", "genus", [
  { rank: "subfamily", name: "Scolytinae" },
  { rank: "tribe", name: "   " },
  { rank: "genus", name: "Ambrosiophilus" },
]);
selectPrompt.replaceChildren("Select every ", noTribeName);
const noTribeOut = {
  lineageText: selectLineage.textContent,
  lineageSeps: selectLineage.querySelectorAll(".select-lineage-sep").length,
  rows: selectList.querySelectorAll(".select-tax-row").map((r) => r.dataset.rank),
};

// 5. Species round: Subfamily › Tribe › *Genus* above, *Species* italicized in prompt
const spName = renderSelectPrompt("Ips typographus", "species", [
  { rank: "subfamily", name: "Scolytinae" },
  { rank: "tribe", name: "Ipini" },
  { rank: "genus", name: "Ips" },
  { rank: "species", name: "Ips typographus" },
]);
selectPrompt.replaceChildren("Select every ", spName);
const speciesOut = {
  lineageText: selectLineage.textContent,
  lineageSeps: selectLineage.querySelectorAll(".select-lineage-sep").length,
  lineageItalics: selectLineage.querySelectorAll("em").map((e) => e.textContent),
  targetItalics: spName.querySelectorAll("em").map((e) => e.textContent),
  rows: selectList.querySelectorAll(".select-tax-row").map((r) => r.dataset.rank),
};

// 6. Previous round review prompt: opens the shared taxonomy modal dialog cleanly
const prevWrap = buildReviewSelectPrompt({
  rank: "genus",
  target: "Ips",
  lineage: [
    { rank: "subfamily", name: "Scolytinae" },
    { rank: "tribe", name: "Ipini" },
    { rank: "genus", name: "Ips" },
    { rank: "species", name: "Ips leak" },
  ],
});
previousReview.replaceChildren(prevWrap);
const prevBtn = prevWrap.querySelector("[data-select-tax-toggle]");
const prevBefore = selectTaxPopOpen();
prevBtn.click();
const prevAfterClick = selectTaxPopOpen();
const prevModalRows = selectList.querySelectorAll(".select-tax-row").map((r) => r.dataset.rank);
toggleSelectTaxPop(false);
const prevAfterClose = selectTaxPopOpen();
const prevOut = {
  text: prevWrap.textContent,
  italics: prevWrap.querySelectorAll("em").map((e) => e.textContent),
  rows: prevModalRows,
  before: prevBefore,
  afterClick: prevAfterClick,
  afterClose: prevAfterClose,
};

// 7. XSS safety: angle brackets stay literal textContent, zero anchor links
const xssName = renderSelectPrompt("<img src=x onerror=alert(1)>", "genus", [
  { rank: "subfamily", name: "<b>Sub</b>" },
  { rank: "genus", name: "<img src=x onerror=alert(1)>" },
]);
const xssOut = {
  lineageText: selectLineage.textContent,
  targetText: xssName.textContent,
  links: selectBox.querySelectorAll("a").length,
};

process.stdout.write(JSON.stringify({ subfamilyOut, tribeOut, genusOut, noTribeOut, speciesOut, prevOut, xssOut }));
"""
        res = subprocess.run([node, "-e", harness], capture_output=True, text=True, check=True)
        out = json.loads(res.stdout)

        # Subfamily
        sub = out["subfamilyOut"]
        self.assertEqual(sub["promptText"], "Select every Scolytinae")
        self.assertEqual(sub["targetTag"], "SPAN")
        self.assertTrue(sub["lineageHidden"])
        self.assertFalse(sub["hasLineageClass"])
        self.assertFalse(sub["rootHasClass"])
        self.assertNotIn("Leaked", sub["popText"])
        self.assertEqual(sub["links"], 0)

        # Tribe
        tr = out["tribeOut"]
        self.assertFalse(tr["lineageHidden"])
        self.assertEqual(tr["lineageText"], "Scolytinae")
        self.assertEqual(tr["lineageSeps"], 0)
        self.assertEqual(tr["promptText"], "Select every Ipini")
        self.assertEqual(tr["targetTag"], "BUTTON")
        self.assertEqual(tr["targetItalics"], 0)
        self.assertFalse(tr["beforeOpen"])
        self.assertTrue(tr["afterOpen"])
        self.assertEqual(tr["hasPopup"], "dialog")
        self.assertEqual(tr["controls"], "select-taxonomy-dialog")
        self.assertFalse(tr["afterOutside"])
        self.assertTrue(tr["reopened"])
        self.assertFalse(tr["afterCloseBtn"])
        self.assertEqual([r["rank"] for r in tr["rows"]], ["subfamily", "tribe"])
        self.assertNotIn("SecretGenus", json.dumps(tr["rows"]))
        self.assertEqual(tr["links"], 0)

        # Genus
        gn = out["genusOut"]
        self.assertEqual(gn["lineageText"], "Scolytinae\u203AIpini")
        self.assertEqual(gn["lineageSeps"], 1)
        self.assertEqual(gn["promptText"], "Select every Ips")
        self.assertEqual(gn["targetItalics"], ["Ips"])
        self.assertNotIn("secretus", gn["popText"])
        self.assertEqual(
            gn["rows"],
            [
                {"rank": "subfamily", "isTarget": False},
                {"rank": "tribe", "isTarget": False},
                {"rank": "genus", "isTarget": True},
            ],
        )

        # Blank tribe
        nt = out["noTribeOut"]
        self.assertEqual(nt["lineageText"], "Scolytinae")
        self.assertEqual(nt["lineageSeps"], 0)
        self.assertEqual(nt["rows"], ["subfamily", "genus"])

        # Species
        sp = out["speciesOut"]
        self.assertEqual(sp["lineageText"], "Scolytinae\u203AIpini\u203AIps")
        self.assertEqual(sp["lineageSeps"], 2)
        self.assertEqual(sp["lineageItalics"], ["Ips"])
        self.assertEqual(sp["targetItalics"], ["Ips typographus"])
        self.assertEqual(sp["rows"], ["subfamily", "tribe", "genus", "species"])

        # Previous round (Last)
        pv = out["prevOut"]
        self.assertIn("Scolytinae", pv["text"])
        self.assertIn("Ipini", pv["text"])
        self.assertIn("Select every Ips", pv["text"])
        self.assertNotIn("leak", pv["text"])
        self.assertEqual(pv["rows"], ["subfamily", "tribe", "genus"])
        self.assertIn("Ips", pv["italics"])
        self.assertFalse(pv["before"])
        self.assertTrue(pv["afterClick"])
        self.assertFalse(pv["afterClose"])

        # XSS safety
        self.assertEqual(out["xssOut"]["lineageText"], "<b>Sub</b>")
        self.assertEqual(out["xssOut"]["targetText"], "<img src=x onerror=alert(1)>")
        self.assertEqual(out["xssOut"]["links"], 0)

    def test_game_round_review_js_renders_mother_taxa_and_escapes_html_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        script = _largest_script(ROUND_REVIEW)
        start = script.index("const RANK_TITLE = ")
        end = script.index("function roiToCropPct(", start)
        extracted = script[start:end]

        harness = r"""
const RANKS = ["subfamily", "tribe", "genus", "species"];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const dbName = () => "<span>Beetle</span>";
const sideStatus = () => "";
const reportControl = () => "";
""" + extracted + r"""

const subHtml = selectBody({
  index: 0,
  skipped: false,
  sides: [],
  truth_select: {
    rank: "subfamily",
    target: "Scolytinae",
    lineage: [{ rank: "subfamily", name: "Scolytinae" }, { rank: "tribe", name: "LeakTribe" }],
    right: 2, wrong: 0, members: 2,
  },
});

const genusHtml = selectBody({
  index: 1,
  skipped: false,
  sides: [],
  truth_select: {
    rank: "genus",
    target: "Ips",
    lineage: [
      { rank: "subfamily", name: "Scolytinae" },
      { rank: "tribe", name: "Ipini" },
      { rank: "genus", name: "Ips" },
      { rank: "species", name: "Ips secretus" },
    ],
    right: 2, wrong: 0, members: 2,
  },
});

const noTribeHtml = selectBody({
  index: 2,
  skipped: false,
  sides: [],
  truth_select: {
    rank: "genus",
    target: "Ambrosiophilus",
    lineage: [
      { rank: "subfamily", name: "Scolytinae" },
      { rank: "tribe", name: "" },
      { rank: "genus", name: "Ambrosiophilus" },
    ],
    right: 1, wrong: 0, members: 1,
  },
});

const speciesHtml = selectBody({
  index: 3,
  skipped: false,
  sides: [],
  truth_select: {
    rank: "species",
    target: "Ips typographus",
    lineage: [
      { rank: "subfamily", name: "Scolytinae" },
      { rank: "tribe", name: "Ipini" },
      { rank: "genus", name: "Ips" },
      { rank: "species", name: "Ips typographus" },
    ],
    right: 3, wrong: 0, members: 3,
  },
});

const xssHtml = selectBody({
  index: 4,
  skipped: false,
  sides: [],
  truth_select: {
    rank: "genus",
    target: "<script>alert(1)</script>",
    lineage: [
      { rank: "subfamily", name: "Scolytinae" },
      { rank: "genus", name: "<script>alert(1)</script>" },
    ],
    right: 1, wrong: 0, members: 1,
  },
});

process.stdout.write(JSON.stringify({ subHtml, genusHtml, noTribeHtml, speciesHtml, xssHtml }));
"""
        res = subprocess.run([node, "-e", harness], capture_output=True, text=True, check=True)
        out = json.loads(res.stdout)

        # Subfamily: concise, no mother taxa, no leak
        self.assertIn("Select every <span class=\"font-semibold\">Scolytinae</span>", out["subHtml"])
        self.assertNotIn("rv-select-lineage", out["subHtml"])
        self.assertNotIn("rv-select-target-btn", out["subHtml"])
        self.assertNotIn("LeakTribe", out["subHtml"])

        # Genus: mother taxa trail + italicized target opening the taxonomy modal (no inline dropdown)
        self.assertIn('data-testid="rv-select-lineage"', out["genusHtml"])
        self.assertIn("Scolytinae", out["genusHtml"])
        self.assertIn("&rsaquo;", out["genusHtml"])
        self.assertIn("Ipini", out["genusHtml"])
        self.assertIn('data-testid="rv-select-target-btn"', out["genusHtml"])
        self.assertIn('aria-haspopup="dialog"', out["genusHtml"])
        self.assertIn('aria-controls="rv-select-taxonomy-dialog"', out["genusHtml"])
        self.assertIn("<em>Ips</em>", out["genusHtml"])
        self.assertNotIn('data-testid="rv-select-taxonomy-pop"', out["genusHtml"])
        self.assertNotIn("secretus", out["genusHtml"])

        # Blank tribe: single parent, no dangling separator
        self.assertIn('data-testid="rv-select-lineage"', out["noTribeHtml"])
        self.assertNotIn("&rsaquo;", out["noTribeHtml"])
        self.assertIn("<em>Ambrosiophilus</em>", out["noTribeHtml"])

        # Species: genus italicized in breadcrumb + species italicized in target
        self.assertIn("<em>Ips</em>", out["speciesHtml"])
        self.assertIn("<em>Ips typographus</em>", out["speciesHtml"])
        self.assertEqual(out["speciesHtml"].count("&rsaquo;"), 2)

        # XSS escaping
        self.assertNotIn("<script>", out["xssHtml"])
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", out["xssHtml"])
