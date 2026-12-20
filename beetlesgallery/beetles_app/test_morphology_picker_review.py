"""
Regression tests for Morphology Picker review UI, #mg-previous-dialog layout & interactions,
and Mixed mode Back history:
- Bug A: #mg-previous-dialog desktop collapse & 2-column crush (CSS overrides after @media (min-width: 64rem))
- Bug B: Live .mg-match-canvas 1400px blowout & 6/9-tile result grid clipping/scrolling
- Bug C: Live Morphology Picker result sidebar summary, Missed badge, Lighting toolbar, and Flag this fact for review
- Bug D: #mg-previous-dialog Zoom, Flag photo, and Morphology terms scoped to the previous round in standalone & Mixed mode
- Bug E: game_play.html Mixed mode updateBack/showPrevious pass { onResult: phase === "review" }
"""
import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import morph_game
from beetlesgallery.beetles_app.models import KnowledgeComment, KnowledgeOpenGroup, KnowledgeVote
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_CSS = REPO_ROOT / "static" / "css"
STATIC_JS = REPO_ROOT / "static" / "js"
TEMPLATES = REPO_ROOT / "templates" / "beetles"


class _TagAuditParser(HTMLParser):
    """Inspect HTML element attributes without regexes."""

    def __init__(self):
        super().__init__()
        self.buttons = []
        self.icons = []
        self.by_testid = {}
        self.text_parts = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == "script":
            self._in_script = True
        if tag == "button":
            self.buttons.append(attr_map)
        elif tag == "i":
            self.icons.append(attr_map)
        testid = attr_map.get("data-testid")
        if testid:
            self.by_testid.setdefault(testid, []).append((tag, attr_map))

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if not self._in_script:
            self.text_parts.append(data)


class MorphologyPickerReviewServerTests(MorphGameBase):
    def _seed_two_target_picker(self):
        specs = [
            {"id": "RV-1", "name": "Revus alpha", "state": "acuminate"},
            {"id": "RV-2", "name": "Revus beta", "state": "acuminate"},
            {"id": "RV-3", "name": "Alterus gamma", "tribe": "Alterini", "genus": "Alterus", "state": "rounded"},
            {"id": "RV-4", "name": "Alterus delta", "tribe": "Alterini", "genus": "Alterus", "state": "truncate"},
        ]
        KnowledgeOpenGroup.objects.get_or_create(subject="genus:Testus")
        KnowledgeOpenGroup.objects.get_or_create(subject="genus:Alterus")
        out = {}
        for idx, spec in enumerate(specs, start=1):
            sid = spec["id"]
            tx, img, b = self._make_species_with_specimen(
                sid,
                spec["name"],
                tribe=spec.get("tribe", "Testini"),
                genus=spec.get("genus", "Testus"),
                aspect="dorsal",
            )
            fact = self._add_trait(
                f"rv-{sid}-{idx}",
                sid,
                target="elytral_apex.shape",
                label=spec["state"],
                group="elytral apex",
                region="elytra",
                aspect="shape",
            )
            out[sid] = {"taxon": tx, "image": img, "beetle": b, "fact": fact}
        morph_game.clear_cache()
        return out

    def test_picker_result_renders_summary_missed_badge_lighting_and_flag_button(self):
        self._seed_two_target_picker()
        self.client.force_login(self.player)

        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: b):
            row = morph_game.next_question(self.player, submode="match", region="elytra", group="species:RV-1")
        self.assertIsNotNone(row)
        self.assertEqual(len(row.shown["target_slots"]), 2)

        t0, t1 = row.shown["target_slots"]
        distractors = [i for i in range(4) if i not in (t0, t1)]
        nv_slot = distractors[0]

        # Pick 1 of 2 matching beetles and mark 1 distractor not visible -> t1 is missed
        resp = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row.pk), "pick_slots": [str(t0)], "not_visible_slots": str(nv_slot)},
        )
        self.assertEqual(resp.status_code, 200)
        card_html = resp.json()["card"]

        row.refresh_from_db()
        ctx = morph_game.look(row)
        summary = ctx["match_summary"]
        self.assertIsNotNone(summary)
        self.assertEqual(summary["picked_count"], 1)
        self.assertEqual(summary["target_count"], 2)
        self.assertEqual(summary["matched_count"], 1)
        self.assertEqual(summary["wrong_count"], 0)
        self.assertEqual(summary["not_visible_count"], 1)
        self.assertFalse(summary["none_match"])
        self.assertEqual(summary["picked_names"], [row.shown["slots"][t0]["species_name"]])
        self.assertEqual(
            summary["target_names"],
            [row.shown["slots"][t0]["species_name"], row.shown["slots"][t1]["species_name"]],
        )
        self.assertEqual(summary["not_visible_names"], [row.shown["slots"][nv_slot]["species_name"]])

        photos_by_slot = {p["slot"]: p for p in ctx["match_photos"]}
        self.assertFalse(photos_by_slot[t0]["is_missed"])
        self.assertTrue(photos_by_slot[t1]["is_missed"])
        self.assertFalse(photos_by_slot[nv_slot]["is_missed"])
        self.assertFalse(photos_by_slot[distractors[1]]["is_missed"])

        # Rendered HTML matches Find Them All: Lighting toolbar, Image #N + Missed badge, no bulky summary box, and Flag this fact button
        self.assertIn('class="mg-match-toolbar"', card_html)
        self.assertIn('data-mg="light-toggle"', card_html)
        self.assertIn('data-mg="light-panel"', card_html)
        self.assertIn("mg-match-grid--results", card_html)
        self.assertIn("mg-pill--num", card_html)
        self.assertIn("mg-pill--missed", card_html)
        self.assertEqual(card_html.count(">Missed<"), 1)
        self.assertNotIn('data-testid="mg-result-summary"', card_html)
        self.assertNotIn("<dt>Your pick</dt>", card_html)
        self.assertNotIn("<dt>Matching beetles</dt>", card_html)
        self.assertNotIn('data-testid="mg-match-targets"', card_html)
        self.assertNotIn('data-testid="mg-match-nv-count"', card_html)

        self.assertIn('data-testid="mg-flag"', card_html)
        self.assertIn("data-flag-fact-open", card_html)
        self.assertIn(f'data-flag-url="{reverse("morph_game_flag")}"', card_html)
        self.assertIn(f'data-flag-row-id="{row.pk}"', card_html)
        self.assertIn("Flag this fact for review", card_html)

        # Static HTML hygiene checks using HTMLParser
        parser = _TagAuditParser()
        parser.feed(card_html)
        for btn in parser.buttons:
            classes = (btn.get("class") or "").split()
            self.assertNotIn("text-gray-400", classes)
        for icon in parser.icons:
            classes = (icon.get("class") or "").split()
            for cls in classes:
                self.assertFalse(
                    cls.startswith(("mt-", "mr-", "ml-", "mb-")),
                    f"Margin class {cls!r} found on <i> element",
                )
        visible_text = " ".join(parser.text_parts)
        self.assertNotIn("\u2014", visible_text)
        self.assertNotIn("\u2013", visible_text)
        self.assertNotIn(" - ", visible_text)

        # POST /game/morphology/flag/ succeeds from a Morphology Picker answer
        flag_resp = self.client.post(
            reverse("morph_game_flag"),
            {"id": str(row.pk), "reason": KnowledgeVote.Reason.DOUBTFUL, "text": "Apex looks rounded"},
        )
        self.assertEqual(flag_resp.status_code, 200)
        self.assertTrue(flag_resp.json()["ok"])
        row.refresh_from_db()
        self.assertEqual(row.flag, MorphGameAnswer.Flag.SENT)
        self.assertTrue(KnowledgeVote.objects.filter(fact__fact_id=row.fact_id, user=self.player).exists())
        self.assertTrue(KnowledgeComment.objects.filter(fact__fact_id=row.fact_id, user=self.player).exists())

        # Re-rendering result after flagging shows Flagged for review pill instead of open button
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        req = RequestFactory().get("/")
        req.user = self.player
        flagged_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            {**morph_game.look(row), "areas": {"game_flag": True}},
            req,
        )
        self.assertIn('data-testid="mg-sent"', flagged_html)
        self.assertIn('data-testid="mg-flagged-pill"', flagged_html)
        self.assertIn("Flagged for review", flagged_html)
        self.assertNotIn('data-testid="mg-flag"', flagged_html)

    def test_picker_multi_pick_plural_and_none_match_summary_and_missed_logic(self):
        self._seed_two_target_picker()
        self.client.force_login(self.player)

        # 1. Picking 2 beetles uses "Your picks" and has zero Missed pills
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: b):
            row_multi = morph_game.next_question(self.player, submode="match", region="elytra", group="species:RV-1")
        targets = row_multi.shown["target_slots"]
        res_multi = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row_multi.pk), "pick_slots": [str(s) for s in targets]},
        )
        self.assertEqual(res_multi.status_code, 200)
        html_multi = res_multi.json()["card"]
        self.assertNotIn('data-testid="mg-result-summary"', html_multi)
        self.assertNotIn("<dt>Your picks</dt>", html_multi)
        self.assertNotIn("mg-pill--missed", html_multi)

        # 2. Submitting none_match with 1 of 2 targets marked not_visible marks ONLY the other target Missed
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: b):
            row_none = morph_game.next_question(self.player, submode="match", region="elytra", group="species:RV-2")
        t0, t1 = row_none.shown["target_slots"]
        res_none = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row_none.pk), "pick": "none_match", "not_visible_slots": str(t0)},
        )
        self.assertEqual(res_none.status_code, 200)
        html_none = res_none.json()["card"]
        self.assertNotIn('data-testid="mg-result-summary"', html_none)
        self.assertEqual(html_none.count("mg-pill--missed"), 1)

        row_none.refresh_from_db()
        ctx_none = morph_game.look(row_none)
        self.assertTrue(ctx_none["match_summary"]["none_match"])
        by_slot = {p["slot"]: p for p in ctx_none["match_photos"]}
        self.assertFalse(by_slot[t0]["is_missed"])
        self.assertTrue(by_slot[t1]["is_missed"])

        # 3. Single-target round keeps clean Find-Them-All style result card without bulky summary box
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: a):
            row_one = morph_game.next_question(self.player, submode="match", region="elytra", group="species:RV-3")
        self.assertEqual(len(row_one.shown["target_slots"]), 1)
        res_one = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row_one.pk), "pick_slots": [str(row_one.shown["target_slots"][0])]},
        )
        self.assertEqual(res_one.status_code, 200)
        self.assertNotIn("<dt>Matching beetle</dt>", res_one.json()["card"])
        self.assertIn("mg-pill--num", res_one.json()["card"])

        # 4. Morphology Map (CHECK_PHOTO) returns match_summary=None
        locate_row = morph_game.next_question(self.player, submode="locate", region="elytra", group="species:RV-1")
        self.assertIsNotNone(locate_row)
        if locate_row.shown.get("mode") == "pin_review":
            morph_game.answer(self.player, locate_row.pk, "pin_slot:0")
        else:
            morph_game.answer(self.player, locate_row.pk, "pin", pin_x=0.5, pin_y=0.5)
        locate_row.refresh_from_db()
        self.assertIsNone(morph_game.look(locate_row)["match_summary"])


class MorphologyPickerReviewCssAndTemplateInvariantTests(SimpleTestCase):
    def test_morph_game_css_previous_dialog_and_canvas_invariants(self):
        css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")

        # Bug B: .mg-match-canvas prevents 1400px blowout & .mg-match-result-meta does not shrink
        canvas_line = next(line for line in css.splitlines() if line.startswith(".mg-match-canvas {"))
        self.assertIn("display: flex;", canvas_line)
        self.assertIn("min-width: 0;", canvas_line)
        self.assertIn("min-height: 0;", canvas_line)
        self.assertIn("overflow: hidden;", canvas_line)
        canvas_img_line = next(line for line in css.splitlines() if line.startswith(".mg-match-canvas img {"))
        self.assertIn("width: 100%;", canvas_img_line)
        self.assertIn("height: 100%;", canvas_img_line)
        self.assertIn("object-fit: contain;", canvas_img_line)

        overlay_line = next(line for line in css.splitlines() if line.startswith(".mg-tile-overlay {"))
        self.assertIn("position: absolute;", overlay_line)
        self.assertIn("inset: 0;", overlay_line)
        self.assertIn(".mg-pill--missed {", css)

        # Full-viewport in-game Previous round page sits AFTER desktop media query and preserves 2-column layout
        dialogs_html = (TEMPLATES / "includes" / "morph_game_dialogs.html").read_text(encoding="utf-8")
        self.assertIn('<div id="mg-previous-dialog" class="mg-previous-page"', dialogs_html)
        self.assertNotIn('<dialog id="mg-previous-dialog"', dialogs_html)

        media_idx = css.index("@media (min-width: 64rem)")
        prev_page_idx = css.index(".mg-previous-page {")
        self.assertGreater(prev_page_idx, media_idx)
        self.assertNotIn(".mg-previous-dialog", css)

        desktop_chunk = css[media_idx:prev_page_idx]
        self.assertIn(".mg-play-grid--match .mg-area-media", desktop_chunk)
        self.assertIn("overflow-y: auto;", desktop_chunk)
        self.assertIn("min-height: 6.5rem;", desktop_chunk)
        self.assertIn("min-height: 5.25rem;", desktop_chunk)

        prev_chunk = css[prev_page_idx:]
        self.assertIn("position: fixed;", prev_chunk)
        self.assertIn("inset: 0;", prev_chunk)
        self.assertIn("z-index: 65;", prev_chunk)
        self.assertIn("height: 100dvh;", prev_chunk)
        self.assertIn(".mg-previous-page[hidden]", prev_chunk)
        self.assertIn(".mg-previous-body", prev_chunk)
        self.assertIn(".mg-previous-return", prev_chunk)
        self.assertIn("overflow: hidden;", prev_chunk)
        self.assertNotIn("grid-template-columns: minmax(0, 1fr);", prev_chunk)

    def test_game_play_back_uses_review_phase_and_morph_js_has_no_mutation_observer(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        self.assertIn('hasMixedPrevious({ onResult: phase === "review" })', play_html)
        self.assertIn('openMixedPrevious({ onResult: phase === "review" })', play_html)
        self.assertIn('if (phase === "send" || phase === "next") return false;   // never while a request is in flight', play_html)

        mg_js = (STATIC_JS / "morph_game.js").read_text(encoding="utf-8")
        self.assertNotIn("MutationObserver", mg_js)
        self.assertIn("data-mg-previous-close", mg_js)
        self.assertIn("mg-previous-return", mg_js)
        self.assertIn("initCardZoomables(prevBody)", mg_js)


class MorphologyPickerReviewJsRuntimeTests(SimpleTestCase):
    """Node.js VM/DOM tests verifying #mg-previous-dialog interactions in both Mixed and standalone modes."""

    def test_previous_dialog_interactions_in_embedded_mixed_and_standalone_modes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        mg_js_path = str((STATIC_JS / "morph_game.js").resolve())
        harness = r"""
const fs = require("fs");
const vm = require("vm");

function makeEl(tag, attrs = {}, parent = null) {
  const listeners = {};
  const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
  const el = {
    tagName: tag.toUpperCase(),
    attrs: { ...attrs },
    children: [],
    parentNode: parent,
    parentElement: parent,
    type: attrs.type || "",
    name: attrs.name || "",
    value: attrs.value || "",
    action: attrs.action || "",
    checked: "checked" in attrs,
    disabled: "disabled" in attrs,
    hidden: "hidden" in attrs,
    src: attrs.src || "",
    textContent: attrs.text || "",
    scrollTop: 0,
    style: { setProperty() {}, removeProperty() {} },
    get isConnected() {
      let cur = el;
      while (cur.parentNode) cur = cur.parentNode;
      return Boolean(cur._isRoot);
    },
    get firstChild() { return el.children[0] || null; },
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      toggle(c, force) {
        if (force === undefined) { if (classes.has(c)) classes.delete(c); else classes.add(c); return classes.has(c); }
        if (force) classes.add(c); else classes.delete(c);
        return classes.has(c);
      },
      contains(c) { return classes.has(c); },
    },
    getAttribute(k) { return k in el.attrs ? String(el.attrs[k]) : null; },
    setAttribute(k, v) { el.attrs[k] = String(v); },
    removeAttribute(k) { delete el.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || el;
      ev._stopped = false;
      ev.stopPropagation = ev.stopPropagation || function () { ev._stopped = true; };
      ev.preventDefault = ev.preventDefault || function () { ev.defaultPrevented = true; };
      let cur = el;
      while (cur) {
        (cur._listeners[ev.type] || []).forEach((fn) => fn(ev));
        if (!ev.bubbles || ev._stopped) break;
        cur = cur.parentNode;
      }
      return !ev.defaultPrevented;
    },
    click() {
      const ev = {
        type: "click",
        bubbles: true,
        target: el,
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this._stopped = true; },
      };
      el.dispatchEvent(ev);
      return ev;
    },
    focus() {},
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((part) => {
        if (part.endsWith(":not(:disabled)")) {
          if (el.disabled) return false;
          part = part.slice(0, -":not(:disabled)".length);
        }
        if (part.endsWith(":not([hidden])")) {
          if (el.hidden) return false;
          part = part.slice(0, -":not([hidden])".length);
        }
        if (part.startsWith("#")) return el.getAttribute("id") === part.slice(1);
        if (part.startsWith(".")) return classes.has(part.slice(1));
        if (part === "[data-mg-terms-json] script") {
          return el.tagName === "SCRIPT" && Boolean(el.parentNode && el.parentNode.getAttribute("data-mg-terms-json") !== null);
        }
        if (part === "form[data-mg='answer']") return el.tagName === "FORM" && el.getAttribute("data-mg") === "answer";
        if (part === "form[data-mg='next']") return el.tagName === "FORM" && el.getAttribute("data-mg") === "next";
        if (part === "input[name='id']") return el.tagName === "INPUT" && el.name === "id";
        if (part === "input[name='pick_slots']") return el.tagName === "INPUT" && el.name === "pick_slots";
        if (part === "input[name='pick_slots']:checked") return el.tagName === "INPUT" && el.name === "pick_slots" && el.checked;
        if (part === "[data-mg='zoom-open']") return el.getAttribute("data-mg") === "zoom-open";
        if (part === "[data-mg='photo-wrap']") return el.getAttribute("data-mg") === "photo-wrap";
        if (part === "[data-mg='next']") return el.getAttribute("data-mg") === "next";
        if (part === "[data-mg='flag']") return el.getAttribute("data-mg") === "flag";
        if (part === "[data-mg='light-panel']") return el.getAttribute("data-mg") === "light-panel";
        if (part === "[data-mg='light-toggle']") return el.getAttribute("data-mg") === "light-toggle";
        if (part === "[data-mg='back']") return el.getAttribute("data-mg") === "back";
        if (part === "[data-mg='not-visible-slots']") return el.getAttribute("data-mg") === "not-visible-slots";
        if (part === "[data-mg='none-match']") return el.getAttribute("data-mg") === "none-match";
        if (part === "[data-mg-report-open]") return el.getAttribute("data-mg-report-open") !== null;
        if (part === "[data-mg-terms-open]") return el.getAttribute("data-mg-terms-open") !== null;
        if (part === "[data-mg-spinner]") return el.getAttribute("data-mg-spinner") !== null;
        if (part === "[data-mg-previous-close]") return el.getAttribute("data-mg-previous-close") !== null;
        if (part === "[data-mg-previous-foot]") return el.getAttribute("data-mg-previous-foot") !== null;
        if (part === "[data-flag-fact-open]") return el.getAttribute("data-flag-fact-open") !== null;
        if (part === "[data-testid='mg-result']") return el.getAttribute("data-testid") === "mg-result";
        if (part === "[data-testid='mg-answer']") return el.getAttribute("data-testid") === "mg-answer";
        if (part === "[data-testid='mg-back']") return el.getAttribute("data-testid") === "mg-back";
        if (part === "[data-testid='mg-next']") return el.getAttribute("data-testid") === "mg-next";
        if (part === "[data-testid='mg-previous-return']") return el.getAttribute("data-testid") === "mg-previous-return";
        if (part === "[data-testid='mg-nothing-left']") return el.getAttribute("data-testid") === "mg-nothing-left";
        if (part === "img[data-large]") return el.tagName === "IMG" && el.getAttribute("data-large") !== null;
        if (part === "[data-roi-x][data-roi-y]") return el.getAttribute("data-roi-x") !== null && el.getAttribute("data-roi-y") !== null;
        return false;
      });
    },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      (function walk(node) {
        node.children.forEach((child) => {
          if (child.matches(sel)) out.push(child);
          walk(child);
        });
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    appendChild(child) {
      child.parentNode = el;
      child.parentElement = el;
      el.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      child.parentNode = el;
      child.parentElement = el;
      const idx = ref ? el.children.indexOf(ref) : -1;
      if (idx === -1) el.children.push(child);
      else el.children.splice(idx, 0, child);
      return child;
    },
    removeChild(child) {
      el.children = el.children.filter((c) => c !== child);
      child.parentNode = null;
      child.parentElement = null;
      return child;
    },
    remove() {
      if (el.parentNode) {
        el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
        el.parentNode = null;
      }
    },
    _listeners: listeners,
  };
  return el;
}

function buildPickerQuestionDom(parent, rowId) {
  parent.children = [];
  const form = makeEl("form", {
    class: "mg-card",
    action: "/game/morphology/answer/",
    "data-mg": "answer",
    "data-format": "match_beetle",
  }, parent);
  parent.appendChild(form);
  const idInput = makeEl("input", { type: "hidden", name: "id", value: String(rowId) }, form);
  form.appendChild(idInput);
  const nvInput = makeEl("input", { type: "hidden", name: "not_visible_slots", value: "", "data-mg": "not-visible-slots" }, form);
  form.appendChild(nvInput);
  const cb0 = makeEl("input", { type: "checkbox", name: "pick_slots", value: "0" }, form);
  cb0.form = form;
  form.appendChild(cb0);
  const backBtn = makeEl("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, form);
  const submitBtn = makeEl("button", { type: "submit", "data-testid": "mg-answer", disabled: "" }, form);
  form.appendChild(backBtn);
  form.appendChild(submitBtn);
  return { form, cb0, backBtn, submitBtn };
}

function buildPickerResultDom(parent, rowId, termName) {
  parent.children = [];
  const card = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": String(rowId) }, parent);
  parent.appendChild(card);

  const termsWrap = makeEl("div", { "data-mg-terms-json": "", hidden: "" }, card);
  card.appendChild(termsWrap);
  const termsScript = makeEl("script", {
    id: "mg-card-terms",
    text: JSON.stringify([{ term: termName, definition: "Definition of " + termName }]),
  }, termsWrap);
  termsWrap.appendChild(termsScript);

  const termBtn = makeEl("button", { type: "button", "data-mg-terms-open": "" }, card);
  card.appendChild(termBtn);

  const toolbar = makeEl("div", { class: "mg-match-toolbar" }, card);
  card.appendChild(toolbar);
  const lightPanel = makeEl("div", { "data-mg": "light-panel", hidden: "" }, toolbar);
  toolbar.appendChild(lightPanel);

  const tiles = [];
  for (let s = 0; s < 3; s += 1) {
    const frame = makeEl("div", { class: "mg-match-frame", "data-mg": "photo-wrap" }, card);
    card.appendChild(frame);
    const reportBtn = makeEl("button", {
      type: "button",
      class: "mg-tile-flag",
      "data-mg-report-open": "",
      "data-row-id": String(rowId),
      "data-slot": String(s),
      "data-answered": "1",
    }, frame);
    frame.appendChild(reportBtn);
    const zoomBtn = makeEl("button", {
      type: "button",
      class: "mg-tile-zoom",
      "data-mg": "zoom-open",
      "data-zoom-src": "/game/morphology/crop/" + rowId + "/" + s + "/large/",
      "data-zoom-slot": String(s),
      "data-zoom-label": "Row " + rowId + " slot " + s,
    }, frame);
    frame.appendChild(zoomBtn);
    tiles.push({ frame, reportBtn, zoomBtn });
  }

  const factFlagBtn = makeEl("button", {
    type: "button",
    "data-flag-fact-open": "",
    "data-flag-row-id": String(rowId),
  }, card);
  card.appendChild(factFlagBtn);

  const footer = makeEl("div", { class: "mg-side-footer" }, card);
  card.appendChild(footer);
  const nextForm = makeEl("form", { "data-mg": "next" }, footer);
  footer.appendChild(nextForm);
  const backBtn = makeEl("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, nextForm);
  const nextBtn = makeEl("button", { type: "submit", "data-testid": "mg-next" }, nextForm);
  nextForm.appendChild(backBtn);
  nextForm.appendChild(nextBtn);

  return { card, termBtn, tiles, factFlagBtn, backBtn, nextBtn };
}

class FakeFormData {
  constructor(form) {
    this.map = new Map();
    if (form) {
      const idIn = form.querySelector("input[name='id']");
      if (idIn) this.map.set("id", idIn.value);
    }
  }
  set(k, v) { this.map.set(k, String(v)); }
  get(k) { return this.map.get(k); }
}

function makeDialog(id, extraAttrs = {}, parent = null) {
  const d = makeEl("dialog", { id, ...extraAttrs }, parent);
  d.open = false;
  d.showModal = () => { d.open = true; };
  d.close = () => { d.open = false; };
  return d;
}

function createSandbox({ standalone }) {
  let nowMs = 20000;
  const pageRoot = makeEl("div", { id: "page-root" });
  pageRoot._isRoot = true;

  const morphRoot = standalone
    ? makeEl("div", { id: "morph-game", "data-report-image-url": "/game/morphology/report-image/" }, pageRoot)
    : null;
  if (morphRoot) pageRoot.appendChild(morphRoot);

  const dialogParent = standalone ? morphRoot : pageRoot;
  const hostEl = standalone ? morphRoot : makeEl("div", { id: "mixed-extra" }, pageRoot);
  if (!standalone) pageRoot.appendChild(hostEl);
  const cardEl = makeEl("div", { id: standalone ? "mg-card" : "mixed-extra-inner" }, hostEl);
  hostEl.appendChild(cardEl);

  const lightbox = makeDialog("mg-lightbox", { "data-report-image-url": "/game/morphology/report-image/" }, dialogParent);
  dialogParent.appendChild(lightbox);
  const lightboxImg = makeEl("img", { id: "mg-lightbox-img" }, lightbox);
  const lightboxTitle = makeEl("h2", { id: "mg-lightbox-title" }, lightbox);
  const lightboxFlagBtn = makeEl("button", { id: "mg-lightbox-flag", type: "button", hidden: "" }, lightbox);
  lightbox.appendChild(lightboxImg);
  lightbox.appendChild(lightboxTitle);
  lightbox.appendChild(lightboxFlagBtn);

  const termDialog = makeDialog("mg-term-dialog", {}, dialogParent);
  dialogParent.appendChild(termDialog);
  const termList = makeEl("dl", { id: "mg-term-list" }, termDialog);
  termDialog.appendChild(termList);

  const prevDialog = makeEl("div", { id: "mg-previous-dialog", class: "mg-previous-page", hidden: "" }, dialogParent);
  prevDialog.hidden = true;
  dialogParent.appendChild(prevDialog);
  const prevBody = makeEl("div", { id: "mg-previous-body" }, prevDialog);
  prevDialog.appendChild(prevBody);
  const prevFoot = makeEl("div", { "data-mg-previous-foot": "" }, prevDialog);
  prevDialog.appendChild(prevFoot);

  let cardDom = null;
  let prevDom = null;
  function wireHtml(targetEl, assignFn) {
    Object.defineProperty(targetEl, "innerHTML", {
      set(html) {
        this._html = html;
        if (html && html.startsWith("__Q:")) {
          assignFn(buildPickerQuestionDom(targetEl, html.slice(4)));
        } else if (html && html.startsWith("__R:")) {
          const [, rid, term] = html.split(":");
          assignFn(buildPickerResultDom(targetEl, rid, term));
        } else {
          targetEl.children = [];
          assignFn(null);
        }
      },
      get() { return this._html || ""; },
    });
  }
  wireHtml(cardEl, (d) => { cardDom = d; });
  wireHtml(prevBody, (d) => { prevDom = d; });

  const flagModalCalls = [];
  const docListeners = {};
  const sandbox = {
    console, Math, Number, String, Boolean, Array, Object, Map, URL,
    Date: { now: () => nowMs },
    setTimeout: () => 1,
    clearTimeout: () => {},
    FormData: FakeFormData,
    Event: class FakeEvent { constructor(type, opts) { this.type = type; this.bubbles = Boolean(opts && opts.bubbles); } },
    location: { href: "http://localhost/game/morphology/", origin: "http://localhost", pathname: "/game/morphology/" },
    FlagRoiModal: {
      _open: false,
      isOpen() { return this._open; },
      close() { this._open = false; },
      open(opts) {
        this._open = true;
        flagModalCalls.push(opts);
        if (typeof opts.onSuccess === "function") {
          opts.onSuccess({ ok: true, reported: true, advance: false, slot: opts.payload.slot });
        }
        this._open = false;
      },
    },
    fetch(url, opts) {
      const rid = opts.body.get("id");
      const termMap = { "101": "Elytra", "102": "Pronotum", "301": "Declivity", "302": "Scutellum" };
      const term = termMap[rid] || "Pronotum";
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ ok: true, card: "__R:" + rid + ":" + term }),
      });
    },
    document: {
      body: { classList: { toggle() {} } },
      createElement(tag) { return makeEl(tag); },
      addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
      getElementById(id) {
        if (id === "morph-game") return morphRoot;
        if (id === "mg-card") return standalone ? cardEl : null;
        if (id === "mg-lightbox") return lightbox;
        if (id === "mg-lightbox-img") return lightboxImg;
        if (id === "mg-lightbox-title") return lightboxTitle;
        if (id === "mg-lightbox-flag") return lightboxFlagBtn;
        if (id === "mg-term-dialog") return termDialog;
        if (id === "mg-term-list") return termList;
        if (id === "mg-previous-dialog") return prevDialog;
        if (id === "mg-previous-body") return prevBody;
        return null;
      },
      querySelector(sel) {
        if (sel === "dialog[open]") {
          return [lightbox, termDialog].find((d) => d.open) || null;
        }
        return null;
      },
    },
    addEventListener() {},
    window: null,
  };
  sandbox.window = sandbox;
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

  return {
    sandbox,
    hostEl,
    cardEl,
    lightbox,
    lightboxImg,
    lightboxTitle,
    lightboxFlagBtn,
    termDialog,
    termList,
    prevDialog,
    prevBody,
    prevFoot,
    flagModalCalls,
    docListeners,
    advanceClock(ms) { nowMs += ms; },
    getCardDom() { return cardDom; },
    getPrevDom() { return prevDom; },
  };
}

(async () => {
  // === 1. Embedded Mixed mode ===
  const mix = createSandbox({ standalone: false });
  let mixActive = true;
  const answeredInfos = [];
  const host = mix.sandbox.window.MorphGameCard.createHost({
    hostEl: mix.hostEl,
    cardEl: mix.cardEl,
    isActive: () => mixActive,
    onAnswered: (_payload, info) => answeredInfos.push(info),
  });

  // Round 1: Morphology Picker row 101 -> submit
  host.mountHtml("__Q:101");
  mix.advanceClock(1000);
  const q1 = mix.getCardDom();
  q1.cb0.checked = true;
  q1.cb0.dispatchEvent(new mix.sandbox.Event("change", { bubbles: true }));
  q1.form.dispatchEvent({ type: "submit", bubbles: true, target: q1.form, preventDefault() {} });
  await new Promise((r) => setImmediate(r));

  // Round 2: Morphology Picker row 102 is active on cardEl, then switch Mixed mode to Naming (isActive = false!)
  host.mountHtml("__R:102:Pronotum");
  const round2Dom = mix.getCardDom();
  mixActive = false;

  // Open Back (#mg-previous-dialog) with Round 1's HTML (as game_play.html openMixedPrevious does) while isActive() === false
  mix.sandbox.window.MorphGameCard.openPrevious("__R:101:Elytra");
  const prev1 = mix.getPrevDom();
  const mixInlineReturn = mix.prevBody.querySelector("[data-testid='mg-previous-return']");
  const mixStripped = {
    toolbarPreserved: mix.prevBody.querySelector(".mg-match-toolbar") !== null,
    nextFormRemoved: mix.prevBody.querySelector("form[data-mg='next']") === null,
    inlineReturnMounted: Boolean(mixInlineReturn && mixInlineReturn.textContent === "Back to game"),
    fallbackFootHidden: Boolean(mix.prevFoot.hidden),
    factFlagPreserved: mix.prevBody.querySelector("[data-flag-fact-open]") !== null,
    pageVisible: !mix.prevDialog.hidden && mix.sandbox.window.MorphGameCard.isPreviousOpen(),
  };

  // Click terms inside #mg-previous-dialog -> opens Round 1's term ("Elytra"), NOT Round 2's ("Pronotum")
  prev1.termBtn.click();
  const mixTermsOpened = mix.termDialog.open;
  const mixTermText = mix.termList.children[0] && mix.termList.children[0].children[0].textContent;
  // Press 'i' via handleKeydown -> closes termDialog while prevDialog stays open!
  host.handleKeydown({ key: "i", target: mix.termDialog, repeat: false, preventDefault() {} });
  const mixTermClosedOnly = !mix.termDialog.open && !mix.prevDialog.hidden;

  // Click Zoom on slot 1 inside #mg-previous-dialog -> opens lightbox -> click Flag inside lightbox -> targets row 101 slot 1!
  prev1.tiles[1].zoomBtn.click();
  const mixLightboxSrc = mix.lightboxImg.src;
  const mixLightboxFlagVisible = !mix.lightboxFlagBtn.hidden;
  mix.lightboxFlagBtn.click();
  const mixLightboxFlagPayload = mix.flagModalCalls[0] && mix.flagModalCalls[0].payload;
  const mixRound1Slot1Disabled = prev1.tiles[1].reportBtn.disabled;
  const mixRound2Slot1StillEnabled = !round2Dom.tiles[1].reportBtn.disabled;

  // Click direct tile Flag button on slot 2 inside #mg-previous-dialog while isActive === false
  prev1.tiles[2].reportBtn.click();
  const mixDirectFlagPayload = mix.flagModalCalls[1] && mix.flagModalCalls[1].payload;
  const mixRound1Slot2Disabled = prev1.tiles[2].reportBtn.disabled;
  const mixRound2Slot2StillEnabled = !round2Dom.tiles[2].reportBtn.disabled;

  // Click inline "Back to game" inside #mg-previous-dialog -> closes inline page cleanly
  mixInlineReturn.click();
  const mixClosedByInlineReturn = Boolean(mix.prevDialog.hidden) && !mix.sandbox.window.MorphGameCard.isPreviousOpen();

  // === 2. Standalone #morph-game mode ===
  const solo = createSandbox({ standalone: true });
  solo.cardEl.innerHTML = "__Q:301";
  const soloQ1 = solo.getCardDom();
  solo.advanceClock(1000);
  soloQ1.cb0.checked = true;
  soloQ1.cb0.dispatchEvent(new solo.sandbox.Event("change", { bubbles: true }));
  soloQ1.form.dispatchEvent({ type: "submit", bubbles: true, target: soloQ1.form, preventDefault() {} });
  await new Promise((r) => setImmediate(r));

  // Submit Round 2 (row 302, Scutellum) so resultHistory = [301, 302] and Back automatically enables!
  solo.cardEl.innerHTML = "__Q:302";
  const soloQ2 = solo.getCardDom();
  solo.advanceClock(1000);
  soloQ2.cb0.checked = true;
  soloQ2.cb0.dispatchEvent(new solo.sandbox.Event("change", { bubbles: true }));
  soloQ2.form.dispatchEvent({ type: "submit", bubbles: true, target: soloQ2.form, preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  const soloRound2 = solo.getCardDom();
  const soloRound2BackDisabled = soloRound2.backBtn.getAttribute("aria-disabled");
  soloRound2.backBtn.click();
  const soloPrev1 = solo.getPrevDom();

  // Click terms inside #mg-previous-dialog -> reads Round 1's "Declivity", NOT Round 2's "Scutellum"
  soloPrev1.termBtn.click();
  const soloTermText = solo.termList.children[0] && solo.termList.children[0].children[0].textContent;
  solo.termDialog.close();

  // Click Zoom on slot 0 inside #mg-previous-dialog -> click Lightbox Flag -> flags row 301 slot 0, NOT row 302!
  soloPrev1.tiles[0].zoomBtn.click();
  solo.lightboxFlagBtn.click();
  const soloLightboxFlagPayload = solo.flagModalCalls[0] && solo.flagModalCalls[0].payload;
  const soloRound1Slot0Disabled = soloPrev1.tiles[0].reportBtn.disabled;
  const soloRound2Slot0StillEnabled = !soloRound2.tiles[0].reportBtn.disabled;
  const soloInlineReturn = solo.prevBody.querySelector("[data-testid='mg-previous-return']");
  const soloPrevOpened = !solo.prevDialog.hidden && solo.sandbox.window.MorphGameCard.isPreviousOpen();
  if (soloInlineReturn) soloInlineReturn.click();
  const soloClosedByInlineReturn = Boolean(solo.prevDialog.hidden) && !solo.sandbox.window.MorphGameCard.isPreviousOpen();

  console.log(JSON.stringify({
    answeredRowId: answeredInfos[0] && answeredInfos[0].rowId,
    mixStripped,
    mixTermsOpened,
    mixTermText,
    mixTermClosedOnly,
    mixLightboxSrc,
    mixLightboxFlagVisible,
    mixLightboxFlagPayload,
    mixRound1Slot1Disabled,
    mixRound2Slot1StillEnabled,
    mixDirectFlagPayload,
    mixRound1Slot2Disabled,
    mixRound2Slot2StillEnabled,
    mixClosedByInlineReturn,
    soloPrevOpened,
    soloClosedByInlineReturn,
    soloRound2BackDisabled,
    soloTermText,
    soloLightboxFlagPayload,
    soloRound1Slot0Disabled,
    soloRound2Slot0StillEnabled,
  }));
})();
"""
        proc = subprocess.run(
            [node, "-e", harness, mg_js_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        out = json.loads(proc.stdout.strip())

        self.assertEqual(out["answeredRowId"], "101")
        self.assertEqual(
            out["mixStripped"],
            {
                "toolbarPreserved": True,
                "nextFormRemoved": True,
                "inlineReturnMounted": True,
                "fallbackFootHidden": True,
                "factFlagPreserved": True,
                "pageVisible": True,
            },
        )
        self.assertTrue(out["mixTermsOpened"])
        self.assertEqual(out["mixTermText"], "Elytra")
        self.assertTrue(out["mixTermClosedOnly"])
        self.assertIn("/game/morphology/crop/101/1/large/", out["mixLightboxSrc"])
        self.assertTrue(out["mixLightboxFlagVisible"])
        self.assertEqual(out["mixLightboxFlagPayload"], {"id": "101", "slot": "1"})
        self.assertTrue(out["mixRound1Slot1Disabled"])
        self.assertTrue(out["mixRound2Slot1StillEnabled"])
        self.assertEqual(out["mixDirectFlagPayload"], {"id": "101", "slot": "2"})
        self.assertTrue(out["mixRound1Slot2Disabled"])
        self.assertTrue(out["mixRound2Slot2StillEnabled"])
        self.assertTrue(out["mixClosedByInlineReturn"])

        self.assertTrue(out["soloPrevOpened"])
        self.assertTrue(out["soloClosedByInlineReturn"])
        self.assertEqual(out["soloRound2BackDisabled"], "false")
        self.assertEqual(out["soloTermText"], "Declivity")
        self.assertEqual(out["soloLightboxFlagPayload"], {"id": "301", "slot": "0"})
        self.assertTrue(out["soloRound1Slot0Disabled"])
        self.assertTrue(out["soloRound2Slot0StillEnabled"])
