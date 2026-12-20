"""Regression tests for game lightbox parity, Morphology Map/Picker standardization, and UI copy cleanup."""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from . import morph_game_views

APP_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = APP_ROOT / "templates" / "beetles"
STATIC_CSS = APP_ROOT / "static" / "css"
STATIC_JS = APP_ROOT / "static" / "js"

PROSE_DASH_RE = re.compile(r"\u2014|\u2013| - ")


def _strip_comments(text):
    return re.sub(
        r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|<!--.*?-->|/\*.*?\*/",
        "",
        text,
        flags=re.S,
    )


class GameModeTitleAndPhotoControlStandardizationTests(SimpleTestCase):
    """No mode title eyebrows, no photo-control <kbd> caps, consistent icon placement, no Seen before or Click hint."""

    def test_no_mode_title_eyebrows_across_game_templates(self):
        mg_q = _strip_comments((TEMPLATES / "includes" / "morph_game_question.html").read_text(encoding="utf-8"))
        mg_r = _strip_comments((TEMPLATES / "includes" / "morph_game_result.html").read_text(encoding="utf-8"))
        og_q = _strip_comments((TEMPLATES / "includes" / "orient_game_question.html").read_text(encoding="utf-8"))
        og_r = _strip_comments((TEMPLATES / "includes" / "orient_game_result.html").read_text(encoding="utf-8"))
        play = _strip_comments((TEMPLATES / "game_play.html").read_text(encoding="utf-8"))

        for label in ("Morphology Map", "Morphology Picker", "card-label"):
            self.assertNotIn(label, mg_q)
            self.assertNotIn(label, mg_r)
        self.assertNotIn("og-mode-label", og_q)
        self.assertNotIn("og-mode-label", og_r)
        self.assertNotIn("card-label", og_r)
        self.assertNotIn("REVIEW_MODE_LABELS", play)
        self.assertNotIn("rv-mode-label", play)

    def test_no_shortcut_kbd_badges_on_photo_controls_and_no_class_collision(self):
        for rel in (
            "game_play.html",
            "orient_game.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
            "includes/morph_game_dialogs.html",
        ):
            src = _strip_comments((TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                for cap in (
                    '<kbd class="kbd" aria-hidden="true">Q</kbd>',
                    '<kbd class="kbd" aria-hidden="true">R</kbd>',
                    '<kbd class="kbd" aria-hidden="true">L</kbd>',
                    "<kbd>Q</kbd>",
                    "<kbd>R</kbd>",
                    "<kbd>L</kbd>",
                ):
                    self.assertNotIn(cap, src)

        # Morphology photo flag uses .mg-photo-flag-btn so it never collides with fact flag .mg-flag-btn
        mg_css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")
        self.assertIn(".mg-photo-flag-btn {", mg_css)
        self.assertIn(".mg-flag-btn { display: inline-flex; align-items: center; gap: 0.45rem; }", mg_css)
        mg_q = (TEMPLATES / "includes" / "morph_game_question.html").read_text(encoding="utf-8")
        mg_r = (TEMPLATES / "includes" / "morph_game_result.html").read_text(encoding="utf-8")
        mg_d = (TEMPLATES / "includes" / "morph_game_dialogs.html").read_text(encoding="utf-8")
        for src in (mg_q, mg_r, mg_d):
            self.assertIn("mg-photo-flag-btn", src)
        self.assertIn('class="btn-secondary mg-tap mg-flag-btn"', mg_r)

    def test_click_taxonomy_hint_seen_before_and_verbose_in_review_copy_removed(self):
        for rel in (
            "game_play.html",
            "game_how.html",
            "includes/orient_game_result.html",
            "includes/morph_game_result.html",
        ):
            src = _strip_comments((TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                self.assertNotIn("Click image to inspect taxonomy.", src)
                self.assertNotIn("Click an image to inspect taxonomy.", src)
                self.assertNotIn("Seen before", src)

        play = _strip_comments((TEMPLATES / "game_play.html").read_text(encoding="utf-8"))
        self.assertNotIn("function seenMark", play)
        self.assertNotIn(".rv-seen", play)
        self.assertIn('" picks are on beetles in review."', play)
        self.assertIn('"1 pick is on a beetle in review."', play)
        self.assertNotIn("they earn as stronger players or the AI agree", play)

    def test_morph_map_and_picker_template_standardization_and_location_wording(self):
        # 1. Morphology Map open result: "Submitted for review", no 0 pts, no mg-unpaid, no inline species, no solo legend
        map_open_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            {
                "answer_id": 101,
                "format": "check_photo",
                "verdict": "open",
                "verdict_text": "Submitted for review",
                "points": 0,
                "paid": False,
                "is_pin_only": True,
                "is_pin_review": False,
                "species_name": "Xyleborus bolivianus",
                "species_url": "/taxonomy/?species=2064#kg-traits",
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "crop_small": "/s.jpg",
                "crop_large": "/l.jpg",
                "photo": {"small": "/s.jpg", "large": "/l.jpg"},
                "photos": [],
                "match_photos": [],
                "user_pin": {"x": 0.4, "y": 0.5},
                "areas": {"game_flag": True},
            },
        )
        self.assertIn("Submitted for review", map_open_html)
        self.assertNotIn("Recorded. Pin saved.", map_open_html)
        self.assertNotIn("Recorded. Choice saved.", map_open_html)
        self.assertNotIn('data-testid="mg-points"', map_open_html)
        self.assertNotIn('data-testid="mg-unpaid"', map_open_html)
        self.assertNotIn("mg-species-link", map_open_html)
        self.assertNotIn("Xyleborus bolivianus", re.sub(r"<[^>]+>", " ", map_open_html))
        self.assertNotIn('data-testid="mg-pin-legend"', map_open_html)
        self.assertNotIn("Your pick", map_open_html)
        self.assertNotIn("Your pin", map_open_html)
        self.assertIn("mg-photo-frame mg-photo-frame--result", map_open_html)
        self.assertIn("mg-photo-flag-btn", map_open_html)
        self.assertIn("mg-light-btn", map_open_html)

        # 2. Morphology Picker question & result: clean prompt, no eye-crossed button, no More photos, Find-Them-All result
        picker_q_html = render_to_string(
            "beetles/includes/morph_game_question.html",
            {
                "q": {
                    "id": 99,
                    "format": "match_beetle",
                    "body_part": "elytra",
                    "body_part_display": "elytra",
                    "trait_title": "Elytra punctures size (female): coarse",
                    "photos": [
                        {"slot": 0, "small": "/a.jpg", "large": "/al.jpg", "crop_small": "/a.jpg", "crop_large": "/al.jpg"},
                        {"slot": 1, "small": "/b.jpg", "large": "/bl.jpg", "crop_small": "/b.jpg", "crop_large": "/bl.jpg"},
                    ],
                },
                "areas": {"game_flag": True},
            },
        )
        self.assertIn("Which of these beetle images show this description?", picker_q_html)
        self.assertIn("Pick all that match, or none.", picker_q_html)
        self.assertNotIn("fi-rr-eye-crossed", picker_q_html)
        self.assertNotIn("data-mg-tile-nv", picker_q_html)
        self.assertNotIn("more-photos", picker_q_html)
        # Lighting toolbar sits after the grid / none-match control
        self.assertGreater(
            picker_q_html.index('class="mg-match-toolbar"'),
            picker_q_html.index('data-testid="mg-none-match-wrap"'),
        )

        picker_r_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            {
                "answer_id": 102,
                "format": "match_beetle",
                "verdict": "right",
                "verdict_text": "Correct. You found all 2 matching beetles.",
                "points": 0,
                "paid": False,
                "body_part": "elytra",
                "body_part_display": "elytra",
                "crop_small": "",
                "crop_large": "",
                "photo": {"small": "", "large": ""},
                "photos": [],
                "trait_title": "Elytra punctures size (female): coarse",
                "match_photos": [
                    {
                        "slot": 0,
                        "small": "/a.jpg",
                        "large": "/al.jpg",
                        "crop_small": "/a.jpg",
                        "crop_large": "/al.jpg",
                        "status_ring": "right",
                        "is_target": True,
                        "is_mine": True,
                        "is_missed": False,
                        "recorded_state": "coarse",
                        "state": "coarse",
                        "state_display": "coarse",
                        "species_name": "Pityophthorus pulicarius",
                    },
                    {
                        "slot": 1,
                        "small": "/b.jpg",
                        "large": "/bl.jpg",
                        "crop_small": "/b.jpg",
                        "crop_large": "/bl.jpg",
                        "status_ring": "missed",
                        "is_target": True,
                        "is_mine": False,
                        "is_missed": True,
                        "recorded_state": "coarse",
                        "state": "coarse",
                        "state_display": "coarse",
                        "species_name": "Pityophthorus subcribratus",
                    },
                ],
                "areas": {"game_flag": True},
            },
        )
        self.assertIn("Elytra punctures size (female): coarse", picker_r_html)
        self.assertIn("Correct. You found all 2 matching beetles.", picker_r_html)
        self.assertNotIn('data-testid="mg-points"', picker_r_html)
        self.assertNotIn('data-testid="mg-unpaid"', picker_r_html)
        self.assertNotIn('data-testid="mg-result-summary"', picker_r_html)
        self.assertIn("mg-pill--num", picker_r_html)
        self.assertIn("Image </span>#1", picker_r_html)
        self.assertIn("Image </span>#2", picker_r_html)
        self.assertIn("mg-pill--missed", picker_r_html)
        # Trait prompt appears before verdict just like Find Them All
        self.assertLess(
            picker_r_html.index("Elytra punctures size (female): coarse"),
            picker_r_html.index('data-testid="mg-verdict"'),
        )

        # 3. Allowlist and help/tour wording use "location(s)" instead of "point(s)"
        self.assertIn("Please pick one of the numbered locations on the photo.", morph_game_views._SAFE_REFUSED_MESSAGES)
        self.assertIn("Please pick 1 or 2 of the numbered locations on the photo.", morph_game_views._SAFE_REFUSED_MESSAGES)
        self.assertIn("Please pick at most 2 locations.", morph_game_views._SAFE_REFUSED_MESSAGES)
        how_html = (TEMPLATES / "includes" / "morph_game_how.html").read_text(encoding="utf-8")
        self.assertIn("every beetle image that shows the description", how_html)
        self.assertNotIn("Not visible on any tile", how_html)
        morph_page = (TEMPLATES / "morph_game.html").read_text(encoding="utf-8")
        self.assertIn("numbered-location", morph_page)
        tour_js = (STATIC_JS / "game_tour.js").read_text(encoding="utf-8")
        self.assertIn("numbered location", tour_js)

    def test_zero_prose_dashes_in_all_standardized_templates(self):
        paths = [
            TEMPLATES / "orient_game.html",
            TEMPLATES / "morph_game.html",
            TEMPLATES / "includes" / "morph_game_dialogs.html",
            TEMPLATES / "includes" / "morph_game_question.html",
            TEMPLATES / "includes" / "morph_game_result.html",
            TEMPLATES / "includes" / "orient_game_result.html",
        ]
        for path in paths:
            cleaned = _strip_comments(path.read_text(encoding="utf-8"))
            with self.subTest(path=path.name):
                self.assertIsNone(PROSE_DASH_RE.search(cleaned))


class UnifiedDarkLightboxParityTests(SimpleTestCase):
    """Morphology (#mg-lightbox) and Aspect (#og-lightbox) match Classic (#lightbox) dark overlay & .lb-names DOM."""

    def test_lightbox_templates_and_css_use_classic_dark_overlay_without_modal_card_chrome(self):
        mg_d = _strip_comments((TEMPLATES / "includes" / "morph_game_dialogs.html").read_text(encoding="utf-8"))
        og_h = _strip_comments((TEMPLATES / "orient_game.html").read_text(encoding="utf-8"))
        gtax_css = (STATIC_CSS / "game_taxonomy.css").read_text(encoding="utf-8")
        mg_css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")

        # No white card header/footer chrome inside lightboxes
        self.assertNotIn("mg-lightbox-head", mg_d)
        self.assertNotIn("mg-lightbox-foot", mg_d)
        self.assertNotIn("og-lightbox-head", og_h)
        self.assertNotIn("og-lightbox-foot", og_h)

        # Full-screen dark backdrop matching game_play.html #lightbox
        self.assertIn("background: rgba(0, 0, 0, 0.9);", mg_css)
        self.assertIn("background: rgba(0, 0, 0, 0.9);", og_css)
        self.assertIn(".grv-lb-taxonomy .lb-names {", gtax_css)
        self.assertIn(".grv-lb-taxonomy .lb-names .rk {", gtax_css)
        self.assertIn(".grv-lb-taxonomy .lb-names .nm {", gtax_css)
        self.assertIn(".grv-lb-taxonomy .lb-names .idl {", gtax_css)

    def test_morph_and_orient_lightbox_taxonomy_renderers_produce_identical_lb_names_dom(self):
        mg_js = (STATIC_JS / "morph_game.js").read_text(encoding="utf-8")
        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const { mgJs, ogJs } = JSON.parse(fs.readFileSync(0, "utf8"));

function makeEl(tag, attrs, parent) {
  const dataset = {};
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase());
        dataset[camel] = String(v);
      }
    }
  }
  const el = {
    tagName: tag.toUpperCase(),
    id: (attrs && attrs.id) || "",
    attrs: Object.assign({}, attrs || {}),
    dataset,
    className: (attrs && attrs.class) || "",
    href: "",
    target: "",
    rel: "",
    title: "",
    textContent: (attrs && attrs.textContent) || "",
    hidden: Boolean(attrs && attrs.hidden),
    disabled: false,
    open: false,
    src: "",
    alt: "",
    value: "100",
    children: [],
    parentNode: null,
    parentElement: null,
    style: { _p: {}, setProperty(k, v) { this._p[k] = v; }, removeProperty(k) { delete this._p[k]; } },
    _classes: new Set(((attrs && attrs.class) || "").split(/\s+/).filter(Boolean)),
    _listeners: {},
    getAttribute(k) { return k === "id" ? (this.id || null) : (k in this.attrs ? String(this.attrs[k]) : null); },
    setAttribute(k, v) { this.attrs[k] = String(v); if (k === "id") this.id = String(v); if (k === "class") { this.className = String(v); this._classes = new Set(String(v).split(/\s+/).filter(Boolean)); } },
    removeAttribute(k) { delete this.attrs[k]; },
    hasAttribute(k) { return k in this.attrs; },
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || this;
      let cur = this;
      while (cur) {
        for (const fn of (cur._listeners[ev.type] || [])) fn(ev);
        if (ev._stopped) break;
        cur = cur.parentNode;
      }
    },
    click() { this.dispatchEvent({ type: "click", target: this, preventDefault() {}, stopPropagation() { this._stopped = true; } }); },
    showModal() { this.open = true; },
    close() { this.open = false; },
    focus() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 300 }; },
    contains(o) { let c = o; while (c) { if (c === this) return true; c = c.parentNode; } return false; },
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((p) => {
        if (!p) return false;
        if (p.startsWith("#")) return this.id === p.slice(1);
        if (p.startsWith(".")) return this._classes.has(p.slice(1)) || this.className.split(/\s+/).includes(p.slice(1));
        if (p.startsWith("[") && p.endsWith("]")) {
          const inner = p.slice(1, -1);
          const eq = inner.indexOf("=");
          if (eq === -1) return inner in this.attrs;
          const k = inner.slice(0, eq);
          const v = inner.slice(eq + 1).replace(/^['"]|['"]$/g, "");
          return String(this.attrs[k] || "") === v;
        }
        return this.tagName.toLowerCase() === p.toLowerCase();
      });
    },
    closest(sel) { let c = this; while (c) { if (c.matches(sel)) return c; c = c.parentNode; } return null; },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      const parts = sel.split(",").map((s) => s.trim());
      function walk(n) {
        for (const ch of n.children) {
          for (const p of parts) {
            if (p.includes(" ")) {
              const [a, d] = p.split(/\s+/);
              if (ch.matches(d) && ch.parentNode && ch.parentNode.closest(a)) { out.push(ch); break; }
            } else if (ch.matches(p)) { out.push(ch); break; }
          }
          walk(ch);
        }
      }
      walk(this);
      return out;
    },
    appendChild(ch) { ch.parentNode = this; ch.parentElement = this; this.children.push(ch); return ch; },
  };
  el.classList = {
    add(...cs) { cs.forEach((c) => el._classes.add(c)); },
    remove(...cs) { cs.forEach((c) => el._classes.delete(c)); },
    toggle(c, f) { if (f === undefined) { if (el._classes.has(c)) el._classes.delete(c); else el._classes.add(c); } else if (f) el._classes.add(c); else el._classes.delete(c); },
    contains(c) { return el._classes.has(c); },
  };
  if (parent) parent.appendChild(el);
  return el;
}

function serialize(el) {
  return {
    tag: el.tagName.toLowerCase(),
    cls: el.className,
    testid: el.attrs["data-testid"] || "",
    rank: el.attrs["data-tax-rank"] || "",
    href: el.href || "",
    text: el.textContent,
    children: el.children.map(serialize),
  };
}

const sampleTax = {
  validated: false,
  has_any: true,
  source: "ai",
  source_label: "AI ID",
  dots: ["ai"],
  species_url: "/taxonomy/?species=2064",
  ranks: [
    { rank: "subfamily", name: "Scolytinae", italic: false, url: "/taxonomy/?subfamily=Scolytinae", source: "ai", dots: ["ai"], sure: 94 },
    { rank: "tribe", name: "Xyleborini", italic: false, url: "/taxonomy/?tribe=Xyleborini", source: "players", dots: ["players"], sure: 80 },
    { rank: "genus", name: "Xyleborus", italic: true, url: "/taxonomy/?genus=Xyleborus", source: "ai", dots: ["ai"], sure: 91 },
    { rank: "species", name: "Xyleborus bolivianus", italic: true, url: "/taxonomy/?species=2064", source: "expert", dots: ["expert"], sure: 96 },
  ],
};

// 1. Morphology standalone lightbox
function runMorph() {
  const byId = {};
  const root = makeEl("div", { id: "morph-game" });
  const cardEl = makeEl("div", { id: "mg-card" }, root);
  const mgCard = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "41" }, cardEl);
  const taxHolder = makeEl("div", { "data-mg-taxonomy-json": "", hidden: true }, mgCard);
  makeEl("script", { id: "mg-card-taxonomy", textContent: JSON.stringify({ "0": sampleTax }) }, taxHolder);
  const wrap = makeEl("div", { class: "mg-photo-wrap", "data-mg": "photo-wrap" }, mgCard);
  const zoomBtn = makeEl("button", { "data-mg": "zoom-open", "data-zoom-src": "/l.jpg", "data-zoom-slot": "0", "data-zoom-label": "Specimen" }, wrap);
  const lb = makeEl("dialog", { id: "mg-lightbox", class: "mg-dialog mg-lightbox" }, root);
  const lbTax = makeEl("div", { id: "mg-lb-taxonomy", class: "grv-lb-taxonomy", hidden: true }, lb);
  const lbTitle = makeEl("h2", { id: "mg-lightbox-title" }, lb);
  const lbVp = makeEl("div", { id: "mg-lightbox-viewport" }, lb);
  const lbCanv = makeEl("div", { id: "mg-lightbox-canvas" }, lbVp);
  const lbImg = makeEl("img", { id: "mg-lightbox-img" }, lbCanv);
  [root, cardEl, lb, lbTax, lbTitle, lbVp, lbCanv, lbImg].forEach((e) => { if (e.id) byId[e.id] = e; });
  const document = {
    body: makeEl("body", {}),
    cookie: "",
    getElementById: (id) => byId[id] || null,
    querySelector: (s) => root.querySelector(s),
    querySelectorAll: (s) => root.querySelectorAll(s),
    createElement: (t) => makeEl(t, {}),
    addEventListener() {},
  };
  const window = {
    location: { href: "http://testserver/game/morphology/", origin: "http://testserver", pathname: "/game/morphology/" },
    matchMedia: () => ({ matches: true }),
    addEventListener() {},
  };
  class FakeImage { set src(_v) { if (this.onload) this.onload(); } }
  vm.runInNewContext(mgJs, { window, document, URL, Image: FakeImage, requestAnimationFrame: (fn) => fn() });
  zoomBtn.click();
  return {
    open: lb.open,
    withNames: lb.classList.contains("with-names"),
    taxHidden: lbTax.hidden,
    tree: serialize(lbTax.children[0]),
  };
}

// 2. Aspect standalone lightbox
function runOrient() {
  const byId = {};
  const shell = makeEl("div", { id: "og-shell", "data-answer-url": "/a/", "data-next-url": "/n/", "data-report-url": "/r/" });
  const card = makeEl("div", { id: "og-card" }, shell);
  const stage = makeEl("div", { class: "og-stage", "data-og-phase": "result", "data-row-id": "52", "data-crop-small": "/s.jpg", "data-crop-large": "/l.jpg" }, card);
  const taxHolder = makeEl("div", { "data-og-taxonomy-json": "", hidden: true }, stage);
  makeEl("script", { id: "og-card-taxonomy", textContent: JSON.stringify(sampleTax) }, taxHolder);
  const expandBtn = makeEl("button", { "data-og-expand": "" }, stage);
  const lb = makeEl("dialog", { id: "og-lightbox", class: "og-dialog og-lightbox" }, shell);
  const lbTax = makeEl("div", { id: "og-lb-taxonomy", class: "grv-lb-taxonomy", hidden: true }, lb);
  const lbImg = makeEl("img", { id: "og-lightbox-img" }, lb);
  [shell, card, lb, lbTax, lbImg].forEach((e) => { if (e.id) byId[e.id] = e; });
  const document = {
    body: makeEl("body", {}),
    cookie: "",
    getElementById: (id) => byId[id] || null,
    querySelector: (s) => shell.querySelector(s),
    querySelectorAll: (s) => shell.querySelectorAll(s),
    createElement: (t) => makeEl(t, {}),
    addEventListener() {},
  };
  const window = {
    location: { href: "http://testserver/game/orientation/", origin: "http://testserver", pathname: "/game/orientation/" },
    matchMedia: () => ({ matches: true }),
    addEventListener() {},
  };
  class FakeImage { set src(_v) { if (this.onload) this.onload(); } }
  vm.runInNewContext(ogJs, { window, document, URL, Image: FakeImage, requestAnimationFrame: (fn) => fn() });
  expandBtn.click();
  return {
    open: lb.open,
    withNames: lb.classList.contains("with-names"),
    taxHidden: lbTax.hidden,
    tree: serialize(lbTax.children[0]),
  };
}

console.log(JSON.stringify({ morph: runMorph(), orient: runOrient() }));
"""
        # Pass payload via stdin using a tiny wrapper
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary not available")
        with tempfile.NamedTemporaryFile("w", suffix=".cjs", delete=False, encoding="utf-8") as fh:
            fh.write(harness)
            path = fh.name
        try:
            proc = subprocess.run(
                [node, path],
                input=json.dumps({"mgJs": mg_js, "ogJs": og_js}),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode != 0:
                raise AssertionError(
                    f"Node lightbox parity test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
                )
            res = json.loads(proc.stdout.strip())
        finally:
            Path(path).unlink(missing_ok=True)

        for key in ("morph", "orient"):
            with self.subTest(shell=key):
                self.assertTrue(res[key]["open"])
                self.assertTrue(res[key]["withNames"])
                self.assertFalse(res[key]["taxHidden"])
                tree = res[key]["tree"]
                self.assertEqual(tree["cls"], "lb-names")
                self.assertEqual(tree["testid"], "photo-names")
                self.assertEqual([c["rank"] for c in tree["children"]], ["subfamily", "tribe", "genus", "species"])

        # Morphology and Aspect lightboxes render byte-for-byte identical .lb-names DOM trees
        self.assertEqual(res["morph"]["tree"], res["orient"]["tree"])
