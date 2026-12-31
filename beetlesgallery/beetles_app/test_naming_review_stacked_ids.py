"""Tests for stacked AI vs Player ID disagreements and aligned confidence columns on review photo overlays."""
import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from django.test import SimpleTestCase

GAME_PLAY = Path(__file__).resolve().parent.parent / "templates" / "beetles" / "game_play.html"


class _ScriptCollector(HTMLParser):
    """Collect text inside <script> elements without using HTML regexes."""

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


def _extract_names_label_js(html):
    """Extract the review overlay DOM helpers from the game_play.html inline script."""
    parser = _ScriptCollector()
    parser.feed(html)
    script = max(parser.scripts, key=len)

    node_start = script.index("function node(")
    node_end = script.index("const pts = ", node_start)
    dot_start = script.index("const SOURCE_DOT = ")
    dot_end = script.index("const playersDot = ", dot_start)
    names_start = script.index("const ID_COLUMN = ")
    names_end = script.index("const SURE_BY = ", names_start)

    return "\n".join([
        script[node_start:node_end],
        script[dot_start:dot_end],
        script[names_start:names_end],
    ])


def _run_names_label_probe(payload_js):
    """Execute namesLabel() from game_play.html in Node.js with a minimal DOM shim."""
    node = shutil.which("node")
    if not node:
        return None
    html = GAME_PLAY.read_text(encoding="utf-8")
    extracted = _extract_names_label_js(html)
    probe = r"""
    function makeNode(tag) {
      const el = {
        tagName: tag.toUpperCase(),
        className: "",
        attrs: {},
        dataset: {},
        title: "",
        children: [],
        style: {
          props: {},
          setProperty(k, v) { this.props[k] = String(v); },
        },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        append(...kids) {
          for (const k of kids) {
            if (k === null || k === undefined || k === "") continue;
            if (typeof k === "string" || typeof k === "number") {
              this.children.push({ nodeType: 3, textContent: String(k) });
            } else {
              this.children.push(k);
            }
          }
        },
      };
      return el;
    }
    const document = { createElement: (tag) => makeNode(tag) };
    function textOf(el) {
      if (!el) return "";
      if (el.nodeType === 3) return el.textContent;
      return (el.children || []).map(textOf).join("");
    }
    function findAll(el, pred, out = []) {
      if (!el || el.nodeType === 3) return out;
      if (pred(el)) out.push(el);
      for (const c of el.children || []) findAll(c, pred, out);
      return out;
    }
    function hasClass(el, cls) {
      return Boolean(el && el.className && el.className.split(/\s+/).includes(cls));
    }
    function summarizeBox(box) {
      const rows = box.children.map((row) => {
        const lead = row.children.find((c) => hasClass(c, "lead"));
        const rk = row.children.find((c) => hasClass(c, "rka") || hasClass(c, "rk"));
        const nm = row.children.find((c) => hasClass(c, "nm"));
        const idl = row.children.find((c) => hasClass(c, "idl"));
        const cols = row.children.find((c) => hasClass(c, "cols"));
        const ai = cols ? cols.children.find((c) => hasClass(c, "ai")) : null;
        const pl = cols ? cols.children.find((c) => hasClass(c, "players")) : null;
        const nmTag = nm && nm.children[0] && nm.children[0].tagName ? nm.children[0].tagName : "";
        return {
          rowClass: row.className,
          dots: lead ? lead.children.map((d) => d.className) : [],
          rkClass: rk ? rk.className : "",
          rkText: rk ? textOf(rk) : "",
          rkAriaHidden: rk ? (rk.attrs["aria-hidden"] || "") : "",
          nmClass: nm ? nm.className : "",
          nmText: nm ? textOf(nm) : "",
          nmTitle: nm ? nm.title : "",
          nmTag,
          idlText: idl ? textOf(idl) : "",
          aiText: ai ? textOf(ai) : "",
          plText: pl ? textOf(pl) : "",
        };
      });
      const altNodes = findAll(box, (el) => hasClass(el, "alt"));
      return {
        boxClass: box.className,
        testid: box.dataset.testid || "",
        plWidth: box.style.props["--pl-w"] || "",
        altCount: altNodes.length,
        rows,
      };
    }
    """ + "\n" + extracted + "\n" + payload_js
    res = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
    return json.loads(res.stdout)


class NamingReviewStackedIdsTests(SimpleTestCase):
    def setUp(self):
        self.html = GAME_PLAY.read_text(encoding="utf-8")

    def test_stacked_disagreement_and_aligned_columns_css(self):
        self.assertIn("font-variant-numeric: tabular-nums;", self.html)
        self.assertIn("min-width: calc(3.75rem * var(--col-scale, 1));", self.html)
        # The players' column: a min-width with a percentage in it is not counted when the two columns are measured together, and the
        # votes then stood outside the photo.
        self.assertIn(":is(.rv-names, .lb-names) .c.players { flex: 0 1 auto; width: calc(var(--pl-w, 7.5rem) * var(--col-scale, 1)); min-width: max-content; }", self.html)
        self.assertNotRegex(self.html, r"\.c\.players \{[^}]*min-width:[^;}]*%")
        self.assertIn(":is(.rv-names, .lb-names) > span.rv-split-sub { margin-top: -0.125rem; }", self.html)
        self.assertIn(":is(.rv-names, .lb-names) .nm.nm-ai { color: #bfdbfe;", self.html)
        self.assertIn(":is(.rv-names, .lb-names) .nm.nm-players { color: #e9d5ff;", self.html)
        self.assertIn("#game:is([data-mode=\"classify\"], [data-mode=\"pair\"]) #photos .rv-names > span { max-width: 38rem; }", self.html)
        self.assertNotIn(":is(.rv-names, .lb-names) .c .alt", self.html)

    def test_chris_case_players_above_ai_at_genus_with_aligned_columns(self):
        out = _run_names_label_probe(r"""
        const beetle = {
          validated: false,
          columns: ["ai", "players"],
          ranks: [
            {
              rank: "subfamily",
              name: "Platypodinae",
              source: "players",
              dots: ["ai", "expert"],
              label: "AI ID · Player ID",
              columns: {
                ai: { name: "Platypodinae", sure: 100 },
                players: { name: "Platypodinae", sure: 100, votes: 2, experts: 1 },
              },
            },
            {
              rank: "tribe",
              name: "Platypodini",
              source: "players",
              dots: ["ai", "players"],
              label: "AI ID · Player ID",
              columns: {
                ai: { name: "Platypodini", sure: 99 },
                players: { name: "Platypodini", sure: 100, votes: 1, experts: 0 },
              },
            },
            {
              rank: "genus",
              name: "Crossotarsus",
              source: "players",
              dots: ["players"],
              label: "Player ID",
              columns: {
                ai: { name: "Treptoplatypus", sure: 43 },
                players: { name: "Crossotarsus", sure: 100, votes: 1, experts: 0 },
              },
            },
            {
              rank: "species",
              name: "Treptoplatypus solidus",
              source: "ai",
              dots: ["ai"],
              label: "AI ID",
              columns: {
                ai: { name: "Treptoplatypus solidus", sure: 43 },
                players: null,
              },
            },
          ],
        };
        process.stdout.write(JSON.stringify(summarizeBox(namesLabel(beetle, {}, false))));
        """)
        if out is None:
            self.skipTest("node is not available in this environment")

        self.assertEqual(out["boxClass"], "rv-names")
        self.assertEqual(out["testid"], "beetle-names")
        self.assertEqual(out["altCount"], 0)
        self.assertEqual(out["plWidth"], "13.25rem")

        rows = out["rows"]
        # Header + SF + T + G (top) + G (sub) + S = 6 rows
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["rowClass"], "hdr")
        self.assertEqual(rows[0]["aiText"], "AI ID")
        self.assertEqual(rows[0]["plText"], "Player ID")

        # SF agreed row
        self.assertEqual(rows[1]["rowClass"], "")
        self.assertEqual(rows[1]["dots"], ["rv-dot ai", "rv-dot expert"])
        self.assertEqual(rows[1]["rkText"], "SF")
        self.assertEqual(rows[1]["nmClass"], "nm")
        self.assertEqual(rows[1]["nmText"], "Platypodinae")
        self.assertEqual(rows[1]["aiText"], "100%")
        self.assertEqual(rows[1]["plText"], "2 votes · 100% · 1 expert")

        # T agreed row
        self.assertEqual(rows[2]["rowClass"], "")
        self.assertEqual(rows[2]["rkText"], "T")
        self.assertEqual(rows[2]["nmClass"], "nm")
        self.assertEqual(rows[2]["nmText"], "Platypodini")
        self.assertEqual(rows[2]["aiText"], "99%")
        self.assertEqual(rows[2]["plText"], "1 vote · 100%")

        # G top row: Player ID Crossotarsus in purple, italic, blank AI cell
        self.assertEqual(rows[3]["rowClass"], "rv-split-top")
        self.assertEqual(rows[3]["dots"], ["rv-dot players"])
        self.assertEqual(rows[3]["rkClass"], "rka")
        self.assertEqual(rows[3]["rkText"], "G")
        self.assertEqual(rows[3]["nmClass"], "nm nm-players")
        self.assertEqual(rows[3]["nmText"], "Crossotarsus")
        self.assertEqual(rows[3]["nmTag"], "EM")
        self.assertEqual(rows[3]["aiText"], "")
        self.assertEqual(rows[3]["plText"], "1 vote · 100%")

        # G bottom row: AI ID Treptoplatypus in blue, italic, empty rank spacer, blank Player cell
        self.assertEqual(rows[4]["rowClass"], "rv-split-sub")
        self.assertEqual(rows[4]["dots"], ["rv-dot ai"])
        self.assertEqual(rows[4]["rkClass"], "rka")
        self.assertEqual(rows[4]["rkText"], "")
        self.assertEqual(rows[4]["rkAriaHidden"], "true")
        self.assertEqual(rows[4]["nmClass"], "nm nm-ai")
        self.assertEqual(rows[4]["nmText"], "Treptoplatypus")
        self.assertEqual(rows[4]["nmTag"], "EM")
        self.assertEqual(rows[4]["aiText"], "43%")
        self.assertEqual(rows[4]["plText"], "")

        # S AI-only row
        self.assertEqual(rows[5]["rowClass"], "")
        self.assertEqual(rows[5]["dots"], ["rv-dot ai"])
        self.assertEqual(rows[5]["rkText"], "S")
        self.assertEqual(rows[5]["nmClass"], "nm")
        self.assertEqual(rows[5]["nmText"], "Treptoplatypus solidus")
        self.assertEqual(rows[5]["nmTag"], "EM")
        self.assertEqual(rows[5]["aiText"], "43%")
        self.assertEqual(rows[5]["plText"], "")

    def test_reverse_disagreement_ai_more_confident_sits_above_players(self):
        out = _run_names_label_probe(r"""
        const beetle = {
          validated: false,
          columns: ["ai", "players"],
          ranks: [
            {
              rank: "genus",
              name: "Xyleborus",
              source: "ai",
              dots: ["ai"],
              label: "AI ID",
              columns: {
                ai: { name: "Xyleborus", sure: 92 },
                players: { name: "Ambrosiodmus", sure: 60, votes: 2, experts: 1 },
              },
            },
          ],
        };
        process.stdout.write(JSON.stringify(summarizeBox(namesLabel(beetle, {}, false))));
        """)
        if out is None:
            self.skipTest("node is not available in this environment")

        self.assertEqual(out["altCount"], 0)
        rows = out["rows"]
        self.assertEqual(len(rows), 3)

        # Top row: AI in blue
        self.assertEqual(rows[1]["rowClass"], "rv-split-top")
        self.assertEqual(rows[1]["dots"], ["rv-dot ai"])
        self.assertEqual(rows[1]["rkText"], "G")
        self.assertEqual(rows[1]["nmClass"], "nm nm-ai")
        self.assertEqual(rows[1]["nmText"], "Xyleborus")
        self.assertEqual(rows[1]["nmTag"], "EM")
        self.assertEqual(rows[1]["aiText"], "92%")
        self.assertEqual(rows[1]["plText"], "")

        # Bottom row: Players in purple with glowing expert dot
        self.assertEqual(rows[2]["rowClass"], "rv-split-sub")
        self.assertEqual(rows[2]["dots"], ["rv-dot expert"])
        self.assertEqual(rows[2]["rkClass"], "rka")
        self.assertEqual(rows[2]["rkText"], "")
        self.assertEqual(rows[2]["rkAriaHidden"], "true")
        self.assertEqual(rows[2]["nmClass"], "nm nm-players")
        self.assertEqual(rows[2]["nmText"], "Ambrosiodmus")
        self.assertEqual(rows[2]["nmTag"], "EM")
        self.assertEqual(rows[2]["aiText"], "")
        self.assertEqual(rows[2]["plText"], "2 votes · 60% · 1 expert")

    def test_lightbox_full_and_validated_and_similarity_shared_rank(self):
        out = _run_names_label_probe(r"""
        const splitBeetle = {
          validated: false,
          columns: ["ai", "players"],
          ranks: [
            {
              rank: "genus",
              name: "Crossotarsus",
              source: "players",
              dots: ["players"],
              label: "Player ID",
              columns: {
                ai: { name: "Treptoplatypus", sure: 43 },
                players: { name: "Crossotarsus", sure: 100, votes: 1, experts: 0 },
              },
            },
          ],
        };
        const partner = {
          validated: true,
          columns: [],
          ranks: [
            {
              rank: "genus",
              name: "Crossotarsus",
              source: "truth",
              dots: ["truth"],
              label: "Validated ID",
              columns: { ai: null, players: null },
            },
          ],
        };
        const review = { pair: { shared: "genus" }, beetles: [splitBeetle, partner] };
        process.stdout.write(JSON.stringify({
          lightbox: summarizeBox(namesLabel(splitBeetle, review, true)),
          validated: summarizeBox(namesLabel(partner, {}, false)),
        }));
        """)
        if out is None:
            self.skipTest("node is not available in this environment")

        lb = out["lightbox"]
        self.assertEqual(lb["boxClass"], "lb-names")
        self.assertEqual(lb["testid"], "photo-names")
        self.assertEqual(lb["altCount"], 0)
        self.assertTrue(lb["plWidth"].endswith("rem"))
        self.assertEqual(lb["rows"][1]["rowClass"], "rv-split-top")
        self.assertEqual(lb["rows"][1]["rkClass"], "rk")
        self.assertEqual(lb["rows"][1]["rkText"], "genus")
        self.assertEqual(lb["rows"][1]["nmClass"], "nm nm-players shared")
        self.assertEqual(lb["rows"][2]["rowClass"], "rv-split-sub")
        self.assertEqual(lb["rows"][2]["rkClass"], "rk")
        self.assertEqual(lb["rows"][2]["rkText"], "")
        self.assertEqual(lb["rows"][2]["rkAriaHidden"], "true")
        self.assertEqual(lb["rows"][2]["nmClass"], "nm nm-ai")

        val = out["validated"]
        self.assertEqual(val["boxClass"], "rv-names")
        self.assertEqual(val["plWidth"], "")
        self.assertEqual(len(val["rows"]), 1)
        self.assertEqual(val["rows"][0]["rowClass"], "")
        self.assertEqual(val["rows"][0]["dots"], ["rv-dot truth"])
        self.assertEqual(val["rows"][0]["nmClass"], "nm")
        self.assertEqual(val["rows"][0]["idlText"], "Validated ID")
        self.assertEqual(val["rows"][0]["aiText"], "")
        self.assertEqual(val["rows"][0]["plText"], "")
