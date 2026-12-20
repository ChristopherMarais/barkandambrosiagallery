"""
Regression tests for Stream C Morphology Shell, Lightbox, and UI Standardization:
B5a, B5b, B5d-morph, B6-morph, B9-morph, #1, #3, #4, #5, #6, #7, #8, #9, #10, #11,
#12, #14, #15, #18, #19, and #21.
"""
import re
import shutil
import subprocess
from pathlib import Path

from django.contrib.auth.models import User
from django.test import SimpleTestCase, override_settings
from django.template.loader import render_to_string
from django.urls import reverse

from . import morph_game
from .models import GamePreference, GameReport, KnowledgeFact, PlayerScore
from .morph_game_models import MorphGameAnswer, MorphPartConsensus
from .testing import PageBehaviourCase, make_beetle, make_image, make_taxon

APP_ROOT = Path(__file__).resolve().parent.parent
STATIC_CSS = APP_ROOT / "static" / "css"
STATIC_JS = APP_ROOT / "static" / "js"
TEMPLATES = APP_ROOT / "templates" / "beetles"

PROSE_DASH_RE = re.compile(r"[\u2014\u2013]| - ")


class MorphUiStandardizationStaticTests(SimpleTestCase):
    """Verify CSS, template, and copy invariants for Morphology standardization."""

    def test_css_parity_rules_for_shell_stage_choices_tiles_and_lightbox(self):
        css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")

        # B9-morph: consent banner leaves height auto so bottom bar is not clipped
        self.assertIn(
            "body.consent-showing #morph-game.mg-page { bottom: var(--consent-h, 0px); height: auto; }",
            css,
        )

        # B5b: lightbox flag button targets .mg-photo-flag-btn (not dead .mg-flag-btn)
        self.assertIn(".mg-lightbox-body > .mg-photo-flag-btn { left: 0.5rem; bottom: 0.5rem; z-index: 6; }", css)
        self.assertNotIn(".mg-lightbox-body > .mg-flag-btn", css)

        # B6-morph: dead anchor rules inside Picker tile overlay removed
        self.assertNotIn(".mg-tile-overlay-species a", css)
        self.assertNotIn(".mg-tile-overlay a", css)

        # #1: goal chip .pop animation + reduced motion + inner text ellipsis + mobile header gap
        self.assertIn(".mg-goal-chip.pop { animation: mg-chip-pop 0.6s ease; }", css)
        self.assertIn("@keyframes mg-chip-pop { 40% { transform: scale(1.18); } }", css)
        self.assertIn(".mg-goal-chip.pop { animation: none; }", css)
        self.assertIn(
            ".mg-goal-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
            css,
        )
        self.assertIn(".mg-header-right { gap: 0.25rem; }", css)

        # #3 & #4: info footer styles added and dead legacy .mg-modes rules removed
        self.assertIn(".mg-info-foot {", css)
        self.assertIn(".mg-link-btn {", css)
        for dead in (".mg-modes {", ".mg-mode-all {", ".mg-mode-group {", ".mg-mode-btn {", ".mg-mode-active {"):
            self.assertNotIn(dead, css)

        # #5: boxed red .mg-error + unified empty hero card styles
        err_line = next(line for line in css.splitlines() if line.startswith(".mg-error {"))
        for token in ("#fef2f2", "#fecaca", "#991b1b", "0.75rem", "0.625rem 0.75rem"):
            self.assertIn(token, err_line)
        self.assertIn(".mg-empty-hero {", css)
        self.assertIn(".mg-empty-icon {", css)
        self.assertIn(".mg-empty-actions {", css)

        # #6 & #7: right sidebar clamp(24rem, 30vw, 30rem), flattened #f3f4f6 media stage,
        # responsive container-sized Map photo scaling, and standardized prompt typography
        self.assertIn("clamp(24rem, 30vw, 30rem)", css)
        self.assertIn(".mg-area-media { grid-area: media; min-width: 0; background: #f3f4f6;", css)
        self.assertIn("background: transparent;", next(line for line in css.splitlines() if line.startswith(".mg-photo-wrap {")))
        self.assertNotIn("calc(100dvh - 15rem)", css)
        self.assertIn("container-type: size;", css)
        self.assertIn("max-height: calc(100cqh - 2.75rem);", css)
        self.assertIn(".mg-ask { margin: 0.125rem 0 0.375rem; font-size: 1rem;", css)
        self.assertIn(".mg-step-prompt,\n    .mg-ask {\n        font-size: 1.0625rem;\n    }", css)

        # #8 & #18: Picker inset 4px #374151 ring, top-left #374151 check, 4:3 frame, flagged tile styles, mobile 9-tile num-word hide
        self.assertIn("border: 4px solid transparent;", css)
        self.assertIn(".mg-match-tile:has(input:checked)::after { border-color: #374151; }", css)
        check_line = next(line for line in css.splitlines() if line.startswith(".mg-match-check {"))
        for token in ("left: 0.375rem;", "top: 0.375rem;", "background: #374151;"):
            self.assertIn(token, check_line)
        self.assertIn("aspect-ratio: 4 / 3;", css)
        self.assertIn(".mg-match-tile.is-flagged-tile", css)
        self.assertIn(".mg-flag-badge {", css)
        self.assertIn(".mg-match-grid--9 .mg-num-word { display: none; }", css)
        self.assertNotIn(".mg-tile-badges {", css)

        # #9: standardized 0.5rem corner offsets on flag, expand/top-right, and lighting
        flag_line = next(line for line in css.splitlines() if line.startswith(".mg-photo-flag-btn {"))
        self.assertIn("left: 0.5rem; bottom: 0.5rem;", flag_line)
        self.assertIn(".mg-photo-top-right { position: absolute; right: 0.5rem; top: 0.5rem;", css)
        self.assertIn(".mg-light-btn { position: absolute; right: 0.5rem; bottom: 0.5rem;", css)

        # #11: touch-action: none on .mg-lightbox for smooth swipe-down
        lb_idx = css.index(".mg-lightbox {")
        self.assertIn("touch-action: none;", css[lb_idx:lb_idx + 400])

        # #12 & #14: unified choice styling, disabled Previous button, and footer top border
        self.assertIn("box-shadow: 0 0 0 1px #4b5563;", css)
        self.assertIn(".mg-back-btn[aria-disabled=\"true\"]:hover", css)
        self.assertIn("color: #9ca3af;", css)
        footer_idx = css.index(".mg-side-footer {")
        self.assertIn("border-top: 1px solid #f3f4f6;", css[footer_idx:footer_idx + 260])

    def test_templates_and_copy_parity_with_zero_prose_dashes(self):
        page_tpl = (TEMPLATES / "morph_game.html").read_text(encoding="utf-8")
        q_tpl = (TEMPLATES / "includes" / "morph_game_question.html").read_text(encoding="utf-8")
        r_tpl = (TEMPLATES / "includes" / "morph_game_result.html").read_text(encoding="utf-8")
        d_tpl = (TEMPLATES / "includes" / "morph_game_dialogs.html").read_text(encoding="utf-8")
        ffm_js = (STATIC_JS / "flag_fact_modal.js").read_text(encoding="utf-8")
        mg_js = (STATIC_JS / "morph_game.js").read_text(encoding="utf-8")

        # #1: inner text span carries .mg-goal-text
        self.assertIn('id="mg-goal-text" class="mg-goal-text"', page_tpl)

        # #3 & #4: info dialog footer actions without inline style; submode switcher preserved; dead mode handler gone
        self.assertIn('class="page-info-foot mg-info-foot"', page_tpl)
        self.assertNotIn('style="justify-content: space-between; align-items: center;"', page_tpl)
        self.assertIn('data-mg-tour-open', page_tpl)
        self.assertIn('Take walkthrough', page_tpl)
        self.assertIn('data-open-consent', page_tpl)
        self.assertIn('Cookie settings', page_tpl)
        self.assertIn('class="mg-submode-row"', page_tpl)
        self.assertNotIn("[data-mg-mode]", mg_js)

        # #7: mobile prompt stays above photo and Spotlight legend + submit hint stay grouped
        self.assertLess(q_tpl.index("mg-area-prompt"), q_tpl.index("mg-area-media"))
        self.assertIn('</legend>\n          <p class="mg-submit-hint mg-legend-hint"', q_tpl)

        # #14: no numeric <kbd> caps on choices or Picker tiles; action bar <kbd> caps preserved
        self.assertNotIn("mg-tile-badges", q_tpl)
        self.assertNotIn('<kbd class="kbd" aria-hidden="true">{{ p.label }}</kbd>', q_tpl)
        self.assertNotIn('<kbd class="kbd" aria-hidden="true">{{ forloop.counter }}</kbd>', q_tpl)
        self.assertNotIn('<kbd class="kbd" aria-hidden="true">0</kbd>', q_tpl)
        for cap in (">N</kbd>", ">X</kbd>", ">&#9003;</kbd>", ">Enter</kbd>"):
            self.assertIn(cap, q_tpl)

        # B6-morph & #19: Picker tile species rendered as clean italic text; Spotlight uses "Your pick"
        self.assertNotIn("rv-taxon-link", r_tpl)
        self.assertIn("<i>{{ p.species_name }}</i>", r_tpl)
        self.assertIn("<dt>Your pick</dt>", r_tpl)
        self.assertNotIn("<dt>Your answer</dt>", r_tpl)

        # #21: curator terminology & unified photo-flag toast
        self.assertIn("Thank you. This fact has been flagged for curator review.", ffm_js)
        self.assertNotIn("editor review", ffm_js)
        self.assertNotIn("Loaded a new specimen.", mg_js)
        self.assertNotIn("Other photo flagged", mg_js)

        # Zero prose dashes across all owned templates
        for name, src in (
            ("morph_game.html", page_tpl),
            ("morph_game_question.html", q_tpl),
            ("morph_game_result.html", r_tpl),
            ("morph_game_dialogs.html", d_tpl),
        ):
            stripped = re.sub(r"\{#.*?#\}", "", src, flags=re.S)
            stripped = re.sub(r"\{% comment %\}.*?\{% endcomment %\}", "", stripped, flags=re.S)
            self.assertIsNone(PROSE_DASH_RE.search(stripped), f"Prose dash found in {name}")


class MorphUiStandardizationViewTests(PageBehaviourCase):
    """Django view & model tests for empty cards, cookie settings, verdicts, and Picker tile flagging."""

    def setUp(self):
        super().setUp()
        morph_game.clear_cache()
        self.player = User.objects.create_user("morph_std_player", password="pw")
        PlayerScore.objects.create(player=self.player, score=5000.0)
        GamePreference.objects.update_or_create(player=self.player, defaults={"kept_perks": ["morphology"]})
        self.curator = User.objects.create_superuser("morph_std_curator", password="pw")

    def _seed_species(self, code, sci_name, state, *, part="pronotum", region="thorax", aspect="sculpture"):
        taxon = make_taxon(
            valid_species_id=code,
            scientific_name=sci_name,
            subfamily="Scolytinae",
            tribe="Testini",
            genus=sci_name.split()[0],
            species=sci_name.split()[1],
        )
        asset = make_image(
            image_width=800,
            image_height=600,
            is_validated=True,
        )
        roi = make_beetle(
            image=asset,
            taxon=taxon,
            bbox=None,
            bbox_is_validated=True,
            aspect="dorsal",
            specimen_sex="female",
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.6,
            bbox_height=0.6,
        )
        fact = KnowledgeFact.objects.create(
            fact_id=f"std-fact-{code}",
            section="traits",
            subject=f"species:{code}",
            predicate="has_character_state",
            target=f"{part}.{aspect}",
            label=state,
            group=part,
            region=region,
            aspect=aspect,
            statement=f"{part} {aspect}: {state}",
            in_release=True,
        )
        return {"taxon": taxon, "roi": roi, "fact": fact}

    def test_info_dialog_cookie_settings_and_walkthrough_button(self):
        self._seed_species("S-1", "Alpha one", "smooth")
        morph_game.clear_cache()
        self.client.force_login(self.player)

        with override_settings(GA_MEASUREMENT_ID=""):
            res_no_ga = self.client.get(reverse("morph_game"))
        self.assertEqual(res_no_ga.status_code, 200)
        self.assertContains(res_no_ga, 'data-testid="mg-info-tour"')
        self.assertNotContains(res_no_ga, 'data-testid="mg-info-cookies"')

        with override_settings(GA_MEASUREMENT_ID="G-TEST123456"):
            res_ga = self.client.get(reverse("morph_game"))
        self.assertEqual(res_ga.status_code, 200)
        self.assertContains(res_ga, 'data-testid="mg-info-tour"')
        self.assertContains(res_ga, 'data-testid="mg-info-cookies"')
        self.assertContains(res_ga, "Cookie settings")

    def test_empty_hero_card_conditionally_shows_clear_focus_and_always_has_previous_and_exit(self):
        html_filtered = render_to_string(
            "beetles/includes/morph_game_question.html",
            {"q": None, "has_filter": True, "note": ""},
        )
        self.assertIn('data-testid="mg-nothing-left"', html_filtered)
        self.assertIn("fi-rr-trophy", html_filtered)
        self.assertIn('data-testid="mg-clear-focus"', html_filtered)
        self.assertIn('data-testid="mg-back"', html_filtered)
        self.assertIn("data-game-exit", html_filtered)

        html_unfiltered = render_to_string(
            "beetles/includes/morph_game_question.html",
            {"q": None, "has_filter": False, "note": ""},
        )
        self.assertIn('data-testid="mg-nothing-left"', html_unfiltered)
        self.assertNotIn('data-testid="mg-clear-focus"', html_unfiltered)
        self.assertIn('data-testid="mg-back"', html_unfiltered)
        self.assertIn("data-game-exit", html_unfiltered)

    def test_picker_tile_flagging_keeps_grid_until_half_flagged_and_protects_scoring(self):
        for sp_id, sci_name, state in (
            ("PF-1", "Picus alpha", "smooth"),
            ("PF-2", "Picus beta", "punctate"),
            ("PF-3", "Picus gamma", "granulate"),
            ("PF-4", "Picus delta", "reticulate"),
            ("PF-5", "Picus epsilon", "striate"),
            ("PF-6", "Picus zeta", "rugose"),
        ):
            self._seed_species(sp_id, sci_name, state)
        morph_game.clear_cache()
        self.client.force_login(self.player)

        res_next = self.client.post(reverse("morph_game_next"), {"submode": "match", "region": "thorax"})
        self.assertEqual(res_next.status_code, 200)
        pending = MorphGameAnswer.objects.filter(
            player=self.player, format=MorphGameAnswer.Format.MATCH_BEETLE, choice="",
        ).latest("pk")
        target_slots = list(pending.shown["target_slots"])
        non_target_slots = [i for i in range(len(pending.shown["slots"])) if i not in target_slots]
        self.assertTrue(target_slots and non_target_slots)

        # Flag 1 non-target slot -> stays on grid (advance=False), persisted in shown["flagged_slots"]
        flag_slot = non_target_slots[0]
        res_flag = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending.pk), "slot": str(flag_slot), "reason": "bad_box"},
        )
        self.assertEqual(res_flag.status_code, 200)
        body_flag = res_flag.json()
        self.assertFalse(body_flag["advance"])
        self.assertEqual(body_flag["flagged_slots"], [flag_slot])

        # Reloading next_question resumes the exact same row with that tile greyed out & disabled
        res_resume = self.client.post(reverse("morph_game_next"), {"submode": "match", "region": "thorax"})
        self.assertEqual(res_resume.status_code, 200)
        resume_card = res_resume.json()["card"]
        self.assertIn("is-flagged-tile", resume_card)
        self.assertIn('data-testid="mg-flag-badge"', resume_card)
        self.assertIn(f'value="{flag_slot}" disabled', resume_card)

        # Submitting a flagged slot is refused
        res_bad_pick = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick_slots": [str(flag_slot)]},
        )
        self.assertEqual(res_bad_pick.status_code, 400)

        # Answering the valid target succeeds with full credit and ZERO false MorphPartConsensus.n_not_visible
        flagged_bid = pending.shown["slots"][flag_slot]["beetle_id"]
        res_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick_slots": [str(s) for s in target_slots]},
        )
        self.assertEqual(res_ans.status_code, 200)
        pending.refresh_from_db()
        self.assertTrue(pending.right)
        self.assertGreater(pending.points, 0.0)
        self.assertFalse(
            MorphPartConsensus.objects.filter(beetle_id=flagged_bid, n_not_visible__gt=0).exists()
        )
        res_card = res_ans.json()["card"]
        self.assertIn("is-ring-flagged", res_card)
        self.assertIn('data-testid="mg-flag-badge"', res_card)

        # Next Picker question: flagging 2 of 4 tiles (>= half) auto-skips cleanly
        res_next2 = self.client.post(reverse("morph_game_next"), {"submode": "match", "region": "thorax"})
        self.assertEqual(res_next2.status_code, 200)
        pending2 = MorphGameAnswer.objects.filter(
            player=self.player, format=MorphGameAnswer.Format.MATCH_BEETLE, choice="",
        ).latest("pk")
        r1 = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending2.pk), "slot": "0", "reason": "bad_box"},
        )
        self.assertFalse(r1.json()["advance"])
        r2 = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending2.pk), "slot": "1", "reason": "bad_box"},
        )
        self.assertTrue(r2.json()["advance"])
        self.assertTrue(GameReport.objects.filter(reporter=self.player).count() >= 3)

    def test_concise_period_free_verdicts_across_map_and_picker(self):
        seeded = self._seed_species("V-1", "Verus alpha", "smooth")
        roi = seeded["roi"]
        fact = seeded["fact"]
        base_shown = {
            "format": MorphGameAnswer.Format.CHECK_PHOTO,
            "mode": "mcq",
            "needs_pin": False,
            "species_id": "V-1",
            "species_name": "Verus alpha",
            "beetle_id": str(roi.id),
            "body_part": "pronotum",
            "body_part_display": "pronotum",
            "character_label": "sculpture",
            "recorded_state": "smooth",
            "options": ["smooth", "rough"],
            "candidate_index": 0,
            "aspect": "dorsal",
        }

        cases = [
            (MorphGameAnswer.Choice.MATCH, True, None, "Correct \u00b7 Matches recorded state"),
            (MorphGameAnswer.Choice.WRONG_OPT, False, None, "Not quite \u00b7 Compare the recorded state"),
            (MorphGameAnswer.Choice.MISMATCH, False, None, "Not quite \u00b7 Settled in the literature"),
            (MorphGameAnswer.Choice.MISMATCH, None, None, "Submitted for review"),
            (MorphGameAnswer.Choice.NOT_VISIBLE, True, True, "Correct \u00b7 Consensus agrees not visible"),
            (MorphGameAnswer.Choice.NOT_VISIBLE, False, False, "Not quite \u00b7 Consensus shows it here"),
            (MorphGameAnswer.Choice.SKIP, None, None, "Skipped"),
        ]
        for idx, (choice, right, pin_hit, expected) in enumerate(cases):
            row = MorphGameAnswer.objects.create(
                player=self.player,
                question=f"verdict-case-{idx}",
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                kind=MorphGameAnswer.Kind.REAL,
                fact_id=fact.fact_id,
                subject="species:V-1",
                body_part="pronotum",
                body_region="thorax",
                beetle_id=str(roi.id),
                choice=choice,
                picked="rough" if choice == MorphGameAnswer.Choice.WRONG_OPT else "smooth",
                right=right,
                pin_hit=pin_hit,
                points=0.0,
                shown=base_shown,
            )
            ctx = morph_game.look(row)
            self.assertEqual(ctx["verdict_text"], expected)
            self.assertFalse(ctx["verdict_text"].endswith("."))
            self.assertNotIn("below", ctx["verdict_text"].lower())
            self.assertIsNone(PROSE_DASH_RE.search(ctx["verdict_text"]))
            if choice == MorphGameAnswer.Choice.NOT_VISIBLE and right is False:
                self.assertEqual(ctx["verdict"], "wrong")

        # Spotlight MCQ result template renders "Your pick" instead of "Your answer"
        mcq_row = MorphGameAnswer.objects.get(question="verdict-case-1")
        mcq_html = render_to_string("beetles/includes/morph_game_result.html", morph_game.look(mcq_row))
        self.assertIn("<dt>Your pick</dt>", mcq_html)
        self.assertNotIn("<dt>Your answer</dt>", mcq_html)


class MorphUiStandardizationJsRuntimeTests(SimpleTestCase):
    """Node.js VM runtime tests covering B5a, B5d-morph, #1, #3, #4, #5, #10, #11, #18, and #21."""

    def test_morph_game_js_runtime_behaviors(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        mg_js_path = str((STATIC_JS / "morph_game.js").resolve())
        harness = r"""
const fs = require("fs");
const vm = require("vm");

function createDom() {
  let focusedEl = null;
  const docListeners = {};

  function makeEl(tag, attrs = {}, parent = null) {
    const listeners = {};
    const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
    const props = {};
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
      open: "open" in attrs,
      src: attrs.src || "",
      title: attrs.title || "",
      textContent: attrs.text || "",
      scrollTop: 0,
      offsetWidth: 200,
      offsetHeight: 200,
      offsetLeft: 0,
      offsetTop: 0,
      style: {
        _props: props,
        transform: "",
        transition: "",
        willChange: "",
        left: "",
        top: "",
        width: "",
        height: "",
        setProperty(k, v) { props[k] = String(v); },
        removeProperty(k) { delete props[k]; },
        getPropertyValue(k) { return props[k] || ""; },
      },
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
        [Symbol.iterator]() { return classes.values(); },
      },
      getAttribute(k) {
        if (k === "open") return el.open ? "" : null;
        return k in el.attrs ? String(el.attrs[k]) : null;
      },
      setAttribute(k, v) {
        el.attrs[k] = String(v);
        if (k === "open") el.open = true;
      },
      removeAttribute(k) {
        delete el.attrs[k];
        if (k === "open") el.open = false;
      },
      showModal() { el.open = true; el.attrs.open = ""; },
      close() { el.open = false; delete el.attrs.open; },
      focus() { focusedEl = el; },
      scrollIntoView() {},
      getBoundingClientRect() { return { left: 0, top: 0, width: 200, height: 200 }; },
      setPointerCapture() {},
      contains(node) {
        let cur = node;
        while (cur) {
          if (cur === el) return true;
          cur = cur.parentNode;
        }
        return false;
      },
      appendChild(child) {
        child.parentNode = el;
        child.parentElement = el;
        el.children.push(child);
        return child;
      },
      insertBefore(child, ref) {
        child.parentNode = el;
        child.parentElement = el;
        const idx = el.children.indexOf(ref);
        if (idx === -1) el.children.push(child);
        else el.children.splice(idx, 0, child);
        return child;
      },
      removeChild(child) {
        const idx = el.children.indexOf(child);
        if (idx !== -1) el.children.splice(idx, 1);
        child.parentNode = null;
        child.parentElement = null;
        return child;
      },
      remove() { if (el.parentNode) el.parentNode.removeChild(el); },
      addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
      removeEventListener(type, fn) {
        listeners[type] = (listeners[type] || []).filter((f) => f !== fn);
      },
      dispatchEvent(ev) {
        ev.target = ev.target || el;
        ev.defaultPrevented = Boolean(ev.defaultPrevented);
        ev._stopped = false;
        ev.preventDefault = ev.preventDefault || function () { ev.defaultPrevented = true; };
        ev.stopPropagation = ev.stopPropagation || function () { ev._stopped = true; };
        const path = [];
        let cur = el;
        while (cur) { path.push(cur); cur = cur.parentNode; }
        for (const node of path) {
          (node._listeners[ev.type] || []).slice().forEach((fn) => fn(ev));
          if (!ev.bubbles || ev._stopped) break;
        }
        if (ev.bubbles && !ev._stopped) {
          (docListeners[ev.type] || []).slice().forEach((fn) => fn(ev));
        }
        return !ev.defaultPrevented;
      },
      click(extra = {}) {
        const ev = Object.assign({ type: "click", bubbles: true, target: el, clientX: 100, clientY: 100 }, extra);
        el.dispatchEvent(ev);
        return ev;
      },
      matches(sel) {
        return sel.split(",").map((s) => s.trim()).some((part) => {
          if (part.includes(" ")) {
            const parts = part.split(/\s+/);
            const last = parts[parts.length - 1];
            if (!el.matches(last)) return false;
            const anc = parts.slice(0, -1).join(" ");
            let cur = el.parentNode;
            while (cur) {
              if (cur.matches && cur.matches(anc)) return true;
              cur = cur.parentNode;
            }
            return false;
          }
          if (part.endsWith(":not(:disabled)")) {
            if (el.disabled) return false;
            part = part.slice(0, -":not(:disabled)".length);
          }
          if (part.endsWith(":not([hidden])")) {
            if (el.hidden) return false;
            part = part.slice(0, -":not([hidden])".length);
          }
          if (part.endsWith(":checked")) {
            if (!el.checked) return false;
            part = part.slice(0, -":checked".length);
          }
          if (part === "dialog[open]") return el.tagName === "DIALOG" && el.open;
          if (part === "[data-overlay-open]") return el.getAttribute("data-overlay-open") !== null;
          if (part.startsWith("#")) return el.getAttribute("id") === part.slice(1);
          if (part.startsWith(".")) return classes.has(part.slice(1));
          const m = part.match(/^([a-z]+)?\[([^\]=]+)(?:=['"]?([^'"\]]+)['"]?)?\]$/i);
          if (m) {
            if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
            const attrName = m[2];
            const attrVal = m[3];
            const got = el.getAttribute(attrName);
            if (attrVal === undefined) return got !== null;
            return got === attrVal;
          }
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
        function walk(node) {
          for (const ch of node.children) {
            if (ch.matches && ch.matches(sel)) out.push(ch);
            walk(ch);
          }
        }
        walk(el);
        return out;
      },
      querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
      _listeners: listeners,
    };
    if (parent) parent.appendChild(el);
    return el;
  }

  const docRoot = makeEl("html");
  docRoot._isRoot = true;
  const body = makeEl("body", {}, docRoot);

  const document = {
    body,
    title: "Morphology | Beetle Gallery",
    get activeElement() { return focusedEl; },
    createElement(tag) { return makeEl(tag); },
    createTextNode(t) { return makeEl("#text", { text: t }); },
    getElementById(id) { return docRoot.querySelector("#" + id); },
    querySelector(sel) { return docRoot.querySelector(sel); },
    querySelectorAll(sel) { return docRoot.querySelectorAll(sel); },
    addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
    removeEventListener(type, fn) {
      docListeners[type] = (docListeners[type] || []).filter((f) => f !== fn);
    },
    dispatchEvent(ev) {
      ev.defaultPrevented = Boolean(ev.defaultPrevented);
      ev.preventDefault = ev.preventDefault || function () { ev.defaultPrevented = true; };
      (docListeners[ev.type] || []).slice().forEach((fn) => fn(ev));
      return !ev.defaultPrevented;
    },
  };

  return { makeEl, docRoot, body, document, getFocused: () => focusedEl };
}

const mgCode = fs.readFileSync(process.argv[1], "utf8");

// --- 1. Standalone runtime tests: B5a, B5d-morph, #1, #3, #4, #5, #10, #11, #18, #21 ---
async function runStandalone() {
  const dom = createDom();
  const { makeEl, body, document, getFocused } = dom;

  const root = makeEl("div", {
    id: "morph-game",
    class: "mg-page",
    "data-home-url": "/game/",
    "data-next": "/game/morphology/next/",
    "data-report-image-url": "/game/morphology/report-image/",
  }, body);
  const header = makeEl("header", { class: "mg-header" }, root);
  const hCenter = makeEl("div", { class: "mg-header-center" }, header);
  const h1 = makeEl("h1", { class: "page-title", text: "Morphology" }, hCenter);
  const goalChip = makeEl("span", { id: "mg-goal-chip", class: "mg-goal-chip" }, header);
  makeEl("i", { id: "mg-goal-flame", class: "fi fi-rr-flame scale-none" }, goalChip);
  makeEl("span", { id: "mg-goal-text", class: "mg-goal-text", text: "19 today" }, goalChip);
  makeEl("i", { class: "fi fi-rr-check mg-goal-check", hidden: "" }, goalChip);
  makeEl("div", { id: "mg-level-bar", class: "mg-level-fill" }, root);
  makeEl("div", { id: "mg-toasts" }, root);

  const stage = makeEl("div", { id: "mg-stage" }, root);
  const filterForm = makeEl("form", { id: "mg-filter-form", action: "/game/morphology/next/", "data-mg": "filter" }, stage);
  const inputSubmode = makeEl("input", { id: "mg-input-submode", name: "submode", value: "" }, filterForm);
  makeEl("input", { id: "mg-input-region", name: "region", value: "" }, filterForm);
  makeEl("input", { id: "mg-input-group", name: "group", value: "" }, filterForm);

  const subRow = makeEl("div", { class: "mg-submode-row" }, stage);
  const subAll = makeEl("button", { "data-mg-submode": "", class: "mg-submode-btn mg-submode-active" }, subRow);
  const subLoc = makeEl("button", { "data-mg-submode": "locate", class: "mg-submode-btn" }, subRow);
  const subMatch = makeEl("button", { "data-mg-submode": "match", class: "mg-submode-btn" }, subRow);

  const card = makeEl("div", { id: "mg-card", "data-mg-preloaded": "1" }, stage);

  // Lightbox
  const lightbox = makeEl("dialog", { id: "mg-lightbox", class: "mg-dialog mg-lightbox" }, root);
  const lbBody = makeEl("div", { class: "mg-lightbox-body", "data-mg": "lightbox-wrap" }, lightbox);
  const lbViewport = makeEl("div", { id: "mg-lightbox-viewport", class: "mg-lightbox-viewport" }, lbBody);
  const lbCanvas = makeEl("div", { id: "mg-lightbox-canvas", class: "mg-lightbox-canvas" }, lbViewport);
  makeEl("img", { id: "mg-lightbox-img", class: "mg-lightbox-img" }, lbCanvas);
  makeEl("button", { id: "mg-lightbox-reset", "data-mg": "reset-zoom", hidden: "" }, lbBody);
  makeEl("button", { id: "mg-lightbox-close" }, lightbox);
  makeEl("button", { id: "mg-lightbox-light-toggle", "data-mg": "light-toggle" }, lightbox);
  const lbLightPanel = makeEl("div", { id: "mg-lightbox-light-panel", "data-mg": "light-panel", hidden: "" }, lightbox);
  const lbBright = makeEl("input", { type: "range", "data-mg": "brightness", value: "100" }, lbLightPanel);

  // Info dialog, recap dialog, and tour overlay
  const infoDlg = makeEl("dialog", { id: "mg-info-dialog" }, root);
  const tourBtn = makeEl("button", { "data-mg-tour-open": "", "data-testid": "mg-info-tour" }, infoDlg);
  const consentBtn = makeEl("button", { "data-open-consent": "", "data-testid": "mg-info-cookies" }, infoDlg);
  const recapDlg = makeEl("dialog", { id: "recap" }, body);
  const tourOverlay = makeEl("div", { id: "tour" }, body);

  // Helper to mount structured DOM cards when innerHTML is assigned
  function buildMapQuestion(parent) {
    const form = makeEl("form", { class: "mg-card", action: "/game/morphology/answer/", "data-mg": "answer", "data-format": "check_photo" }, parent);
    makeEl("input", { type: "hidden", name: "id", value: "10" }, form);
    const pinX = makeEl("input", { type: "hidden", name: "pin_x", value: "", "data-mg": "pin-x" }, form);
    const pinY = makeEl("input", { type: "hidden", name: "pin_y", value: "", "data-mg": "pin-y" }, form);
    const wrap = makeEl("div", { class: "mg-photo-wrap", "data-mg": "photo-wrap", "data-crop-pad": "0.25", "data-needs-pin": "1" }, form);
    const vp = makeEl("div", { class: "mg-photo-viewport" }, wrap);
    const cv = makeEl("div", { class: "mg-photo-canvas", "data-mg": "photo-canvas" }, vp);
    makeEl("img", { class: "mg-photo-img", src: "/s.jpg", "data-mg": "photo-img" }, cv);
    makeEl("span", { id: "mg-user-pin", class: "mg-pin mg-pin-user", "data-mg": "user-pin", hidden: "" }, cv);
    makeEl("button", { "data-mg": "zoom-open", "data-zoom-src": "/l.jpg", "data-zoom-slot": "0" }, wrap);
    makeEl("button", { "data-mg": "light-toggle", "aria-expanded": "false" }, wrap);
    const lPanel = makeEl("div", { "data-mg": "light-panel", hidden: "" }, wrap);
    makeEl("input", { type: "range", "data-mg": "brightness", value: "100" }, lPanel);
    makeEl("input", { type: "range", "data-mg": "contrast", value: "100" }, lPanel);
    makeEl("button", { type: "button", "data-pick": "skip", "data-testid": "mg-skip" }, form);
    makeEl("button", { type: "button", "data-pick": "not_visible", "data-testid": "mg-not-visible" }, form);
    const subBtn = makeEl("button", { type: "submit", "data-testid": "mg-answer", disabled: "" }, form);
    return { form, pinX, pinY, vp, subBtn };
  }

  function buildPickerQuestion(parent) {
    const form = makeEl("form", { class: "mg-card", action: "/game/morphology/answer/", "data-mg": "answer", "data-format": "match_beetle" }, parent);
    makeEl("input", { type: "hidden", name: "id", value: "20" }, form);
    for (let s = 0; s < 4; s += 1) {
      const tile = makeEl("label", { class: "mg-match-tile", "data-slot": String(s) }, form);
      const cb = makeEl("input", { type: "checkbox", name: "pick_slots", value: String(s) }, tile);
      cb.form = form;
      const frame = makeEl("span", { class: "mg-match-frame" }, tile);
      makeEl("button", {
        type: "button",
        class: "mg-tile-flag",
        "data-mg-report-open": "",
        "data-row-id": "20",
        "data-slot": String(s),
        "data-answered": "0",
      }, frame);
    }
    makeEl("button", { type: "submit", "data-testid": "mg-answer", disabled: "" }, form);
    return form;
  }

  function buildResultCard(parent) {
    const res = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "10" }, parent);
    const lPanel = makeEl("div", { "data-mg": "light-panel", hidden: "" }, res);
    makeEl("input", { type: "range", "data-mg": "brightness", value: "100" }, lPanel);
    makeEl("input", { type: "range", "data-mg": "contrast", value: "100" }, lPanel);
    const nf = makeEl("form", { "data-mg": "next", action: "/game/morphology/next/" }, res);
    makeEl("button", { type: "submit", "data-testid": "mg-next" }, nf);
    return res;
  }

  function buildEmptyCard(parent) {
    const emp = makeEl("div", { class: "mg-card mg-empty-card mg-empty-hero", "data-testid": "mg-nothing-left" }, parent);
    makeEl("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", class: "mg-back-btn mg-empty-back", "aria-disabled": "true", hidden: "" }, emp);
    makeEl("a", { href: "/game/", "data-game-exit": "", "data-testid": "mg-empty-exit" }, emp);
    return emp;
  }

  Object.defineProperty(card, "innerHTML", {
    set(html) {
      card.children.length = 0;
      if (html === "MAP_Q") buildMapQuestion(card);
      else if (html === "PICKER_Q") buildPickerQuestion(card);
      else if (html === "RESULT") buildResultCard(card);
      else if (html === "EMPTY") buildEmptyCard(card);
    },
    get() { return ""; },
  });

  // Start with preloaded Map question
  card.innerHTML = "MAP_Q";

  const fetchCalls = [];
  let nextResponseQueue = [];
  let tourOpened = 0;
  let exitOpened = 0;
  const toastsShown = [];
  let flagModalConfig = null;

  const sandbox = {
    window: null,
    document,
    console,
    URL,
    Event: function (type, opts) { this.type = type; this.bubbles = Boolean(opts && opts.bubbles); },
    CustomEvent: function (type, opts) { this.type = type; this.detail = opts && opts.detail; },
    FormData: function (form) {
      this._data = {};
      if (form && form.querySelectorAll) {
        form.querySelectorAll("input").forEach((inp) => { if (inp.name) this._data[inp.name] = inp.value; });
      }
      this.set = (k, v) => { this._data[k] = String(v); };
      this.get = (k) => (k in this._data ? this._data[k] : null);
    },
    fetch(url, opts) {
      fetchCalls.push({ url, data: opts && opts.body ? { ...opts.body._data } : {} });
      const next = nextResponseQueue.shift() || { ok: true, status: 200, body: { card: "MAP_Q" } };
      return Promise.resolve({
        ok: next.ok,
        status: next.status,
        json: () => Promise.resolve(next.body),
      });
    },
    requestAnimationFrame: (fn) => { fn(); return 1; },
    cancelAnimationFrame: () => {},
    setTimeout: (fn) => { return 1; },
    clearTimeout: () => {},
    Date: {
      _now: 10000,
      now() { return this._now; },
    },
  };
  sandbox.window = sandbox;
  sandbox.location = { href: "https://example.test/game/morphology/", origin: "https://example.test", pathname: "/game/morphology/", assign() {} };
  sandbox.innerWidth = 1024;
  sandbox.matchMedia = () => ({ matches: true });
  sandbox.addEventListener = () => {};
  sandbox.removeEventListener = () => {};
  sandbox.gameTour = { open() { tourOpened += 1; } };
  sandbox.GameExitModal = { open() { exitOpened += 1; } };
  sandbox.GamePopups = { show(ev) { toastsShown.push(ev); }, showAll() {} };
  sandbox.FlagRoiModal = {
    isOpen() { return false; },
    open(cfg) { flagModalConfig = cfg; },
    close() {},
  };

  vm.runInNewContext(mgCode, sandbox);
  const flush = () => new Promise((r) => setImmediate(r));

  // Verify #3: Take walkthrough & Cookie settings in #mg-info-dialog
  infoDlg.showModal();
  tourBtn.click();
  if (infoDlg.open || tourOpened !== 1) throw new Error("Take walkthrough failed");

  infoDlg.showModal();
  const consentEv = consentBtn.click();
  if (infoDlg.open || consentEv.defaultPrevented) throw new Error("Cookie settings should close info dialog without preventDefault");

  // Verify #4: Submode switch updates H1 & document.title
  nextResponseQueue.push({ ok: true, status: 200, body: { card: "MAP_Q" } });
  subLoc.click();
  await flush();
  if (h1.textContent !== "Morphology Map" || !document.title.startsWith("Morphology Map | ")) {
    throw new Error("Submode locate failed to sync title: " + h1.textContent);
  }
  nextResponseQueue.push({ ok: true, status: 200, body: { card: "PICKER_Q" } });
  subMatch.click();
  await flush();
  if (h1.textContent !== "Morphology Picker") throw new Error("Submode match failed to sync title");
  nextResponseQueue.push({ ok: true, status: 200, body: { card: "MAP_Q" } });
  subAll.click();
  await flush();
  if (h1.textContent !== "Morphology") throw new Error("Submode all failed to sync title");

  // Advance clock past mash guard
  sandbox.Date._now += 1000;

  // Verify #10: Opening Lighting auto-focuses Brightness slider
  const lightBtn = card.querySelector("[data-mg='light-toggle']");
  const brightInput = card.querySelector("[data-mg='brightness']");
  lightBtn.click();
  if (getFocused() !== brightInput) throw new Error("Opening lighting did not focus Brightness slider");

  // Adjust brightness to 160%
  brightInput.value = "160";
  brightInput.dispatchEvent({ type: "input", bubbles: true, target: brightInput });
  if (root.style.getPropertyValue("--mg-photo-filter") !== "brightness(160%) contrast(100%)") {
    throw new Error("Brightness filter was not applied");
  }

  // Verify Map single-click tap-to-pin STILL places pin
  const mapVp = card.querySelector(".mg-photo-viewport");
  mapVp.click({ clientX: 100, clientY: 100 });
  if (!card.querySelector("[data-mg='pin-x']").value) throw new Error("Map single-click tap-to-pin broke");

  // Verify #11: Lightbox single-click does NOT zoom, double-click DOES zoom, backdrop closes, swipe-down closes
  card.querySelector("[data-mg='zoom-open']").click();
  if (!lightbox.open) throw new Error("Lightbox did not open");
  lbViewport.click({ clientX: 100, clientY: 100 });
  if (lbViewport.classList.contains("zoomed")) throw new Error("Single-click in lightbox should NOT zoom");
  // Double-click within 300ms zooms
  sandbox.Date._now += 100;
  lbViewport.click({ clientX: 100, clientY: 100 });
  if (!lbViewport.classList.contains("zoomed")) throw new Error("Double-click in lightbox should zoom");
  // Swipe-down while zoomed must NOT close lightbox
  lightbox.dispatchEvent({ type: "pointerdown", pointerType: "touch", pointerId: 1, clientX: 200, clientY: 100, timeStamp: 100, target: lbViewport });
  lightbox.dispatchEvent({ type: "pointerup", pointerType: "touch", pointerId: 1, clientX: 200, clientY: 260, timeStamp: 200, target: lbViewport });
  if (!lightbox.open) throw new Error("Swipe-down closed lightbox while zoomed");
  // Reset zoom, then swipe-down closes lightbox
  document.getElementById("mg-lightbox-reset").click();
  lightbox.dispatchEvent({ type: "pointerdown", pointerType: "touch", pointerId: 2, clientX: 200, clientY: 100, timeStamp: 300, target: lbViewport });
  lightbox.dispatchEvent({ type: "pointerup", pointerType: "touch", pointerId: 2, clientX: 200, clientY: 260, timeStamp: 420, target: lbViewport });
  if (lightbox.open) throw new Error("Swipe-down failed to close unzoomed lightbox");
  // Re-open lightbox and click dark backdrop to close
  card.querySelector("[data-mg='zoom-open']").click();
  lightbox.click();
  if (lightbox.open) throw new Error("Clicking lightbox backdrop failed to close lightbox");

  // Verify B5d-morph: shortcuts blocked while #recap, #mg-info-dialog, or #tour is open
  const beforeFetches = fetchCalls.length;
  recapDlg.showModal();
  document.dispatchEvent({ type: "keydown", key: "x", target: body });
  document.dispatchEvent({ type: "keydown", key: "n", target: body });
  document.dispatchEvent({ type: "keydown", key: "q", target: body });
  if (fetchCalls.length !== beforeFetches || lightbox.open) {
    throw new Error("Shortcuts fired while #recap dialog was open");
  }
  recapDlg.close();

  tourOverlay.setAttribute("data-overlay-open", "");
  document.dispatchEvent({ type: "keydown", key: "x", target: body });
  document.dispatchEvent({ type: "keydown", key: "q", target: body });
  if (fetchCalls.length !== beforeFetches || lightbox.open) {
    throw new Error("Shortcuts fired while #tour overlay was open");
  }
  tourOverlay.removeAttribute("data-overlay-open");

  // Verify B5a & #1: Question -> Result preserves Lighting AND crossing daily goal adds .pop on #mg-goal-chip
  sandbox.Date._now += 1000;
  nextResponseQueue.push({
    ok: true,
    status: 200,
    body: {
      card: "RESULT",
      progress: { today: 20, goal: 20, goal_met: true, streak: 3, streak_step: "fair", level_pct: 50 },
    },
  });
  // Prefetch next returns a new question
  nextResponseQueue.push({ ok: true, status: 200, body: { card: "EMPTY" } });
  const answerForm = card.querySelector("form[data-mg='answer']");
  answerForm.dispatchEvent({ type: "submit", bubbles: true, target: answerForm });
  await flush();
  await flush();
  if (root.style.getPropertyValue("--mg-photo-filter") !== "brightness(160%) contrast(100%)") {
    throw new Error("B5a failed: Lighting filter was reset on Question -> Result");
  }
  if (!goalChip.classList.contains("pop") || !goalChip.classList.contains("mg-goal-met")) {
    throw new Error("#1 failed: #mg-goal-chip did not animate .pop on goal completion");
  }

  // Advancing Result -> Next (EMPTY) resets Lighting AND reveals Previous button on empty hero card (#5)
  sandbox.Date._now += 1000;
  const nextForm = card.querySelector("form[data-mg='next']");
  nextForm.dispatchEvent({ type: "submit", bubbles: true, target: nextForm });
  await flush();
  if (root.style.getPropertyValue("--mg-photo-filter") !== "") {
    throw new Error("B5a failed: Lighting filter was not reset when advancing to next question");
  }
  const emptyBack = card.querySelector("[data-testid='mg-back']");
  if (!emptyBack || emptyBack.hidden || emptyBack.getAttribute("aria-disabled") !== "false") {
    throw new Error("#5 failed: Empty card Previous button was not revealed");
  }
  card.querySelector("[data-game-exit]").click();
  if (exitOpened !== 1) throw new Error("#5 failed: Empty card Exit did not route through GameExitModal");

  // Verify #18 & #21: Picker question-phase tile flagging greys out tile, disables checkbox, shows badge, skips digit shortcut, unified toast
  nextResponseQueue.push({ ok: true, status: 200, body: { card: "PICKER_Q" } });
  subMatch.click();
  await flush();
  const tiles = card.querySelectorAll(".mg-match-tile");
  const cb0 = tiles[0].querySelector("input[name='pick_slots']");
  cb0.checked = true;
  cb0.dispatchEvent({ type: "change", bubbles: true, target: cb0 });
  tiles[0].querySelector("[data-mg-report-open]").click();
  if (!flagModalConfig) throw new Error("FlagRoiModal did not open for Picker tile");
  flagModalConfig.onSuccess({ ok: true, reported: true, advance: false, slot: 0 });
  if (!tiles[0].classList.contains("is-flagged-tile") || !cb0.disabled || cb0.checked) {
    throw new Error("#18 failed: Picker tile was not greyed out and disabled");
  }
  if (!tiles[0].querySelector("[data-testid='mg-flag-badge']")) {
    throw new Error("#18 failed: Missing centered Flagged badge on Picker tile");
  }
  if (!card.querySelector("[data-testid='mg-answer']").disabled) {
    throw new Error("#18 failed: Submit remained enabled after sole checked tile was flagged");
  }
  document.dispatchEvent({ type: "keydown", key: "1", target: body });
  if (cb0.checked) throw new Error("#18 failed: Digit key checked a flagged tile");
  const lastToast = toastsShown[toastsShown.length - 1];
  if (!lastToast || lastToast.title !== "Photo flagged" || lastToast.text !== "Sent to curators for review.") {
    throw new Error("#21 failed: Photo flag toast copy mismatch: " + JSON.stringify(lastToast));
  }
}

// --- 2. Embedded host runtime tests: #5 Retry button on 500/network error + #10 focus ---
async function runEmbedded() {
  const dom = createDom();
  const { makeEl, body, document, getFocused } = dom;
  const hostEl = makeEl("div", { id: "mixed-extra" }, body);
  const cardEl = makeEl("div", { id: "mixed-extra-inner" }, hostEl);

  Object.defineProperty(cardEl, "innerHTML", {
    set() {
      cardEl.children.length = 0;
      const form = makeEl("form", { class: "mg-card", action: "/game/morphology/answer/", "data-mg": "answer", "data-format": "check_photo" }, cardEl);
      makeEl("input", { type: "hidden", name: "id", value: "55" }, form);
      makeEl("p", { class: "mg-error", role: "alert", hidden: "" }, form);
      makeEl("button", { type: "button", "data-mg": "light-toggle", "aria-expanded": "false" }, form);
      const lp = makeEl("div", { "data-mg": "light-panel", hidden: "" }, form);
      makeEl("input", { type: "range", "data-mg": "brightness", value: "100" }, lp);
      makeEl("button", { type: "button", "data-pick": "not_visible", "data-testid": "mg-not-visible" }, form);
    },
    get() { return ""; },
  });

  let attempts = 0;
  const sandbox = {
    window: null,
    document,
    console,
    URL,
    Event: function (type, opts) { this.type = type; this.bubbles = Boolean(opts && opts.bubbles); },
    FormData: function () { this._d = {}; this.set = (k, v) => { this._d[k] = v; }; this.get = (k) => this._d[k] || ""; },
    fetch() {
      attempts += 1;
      if (attempts === 1) {
        return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({ error: "Server busy" }) });
      }
      return Promise.reject(new Error("offline"));
    },
    requestAnimationFrame: (fn) => { fn(); return 1; },
    cancelAnimationFrame: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    Date: { _now: 10000, now() { return this._now; } },
  };
  sandbox.window = sandbox;
  sandbox.location = { href: "https://example.test/game/play/mixed/", origin: "https://example.test", pathname: "/game/play/mixed/" };
  sandbox.matchMedia = () => ({ matches: true });
  sandbox.addEventListener = () => {};
  sandbox.removeEventListener = () => {};

  vm.runInNewContext(mgCode, sandbox);
  const host = sandbox.MorphGameCard.createHost({
    hostEl,
    cardEl,
    isActive: () => true,
    onAnswered() {},
    onNext() {},
  });
  host.mountHtml("EMBED_Q");
  sandbox.Date._now += 1000;

  // #10 in embedded host
  cardEl.querySelector("[data-mg='light-toggle']").click();
  if (getFocused() !== cardEl.querySelector("[data-mg='brightness']")) {
    throw new Error("#10 failed in embedded host");
  }

  // #5 Retry button on 500 error in embedded host, and clicking Retry retries POST (then network error also renders Retry)
  cardEl.querySelector("[data-testid='mg-not-visible']").click();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  const retryBtn1 = cardEl.querySelector("[data-testid='mg-retry']");
  if (!retryBtn1 || retryBtn1.textContent !== "Retry") {
    throw new Error("#5 failed: Embedded 500 error did not render Retry button");
  }
  retryBtn1.click();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  const retryBtn2 = cardEl.querySelector("[data-testid='mg-retry']");
  if (attempts !== 2 || !retryBtn2) {
    throw new Error("#5 failed: Embedded network error Retry button did not retry cleanly");
  }
}

Promise.resolve()
  .then(runStandalone)
  .then(runEmbedded)
  .then(() => { process.stdout.write("RUNTIME_OK\n"); })
  .catch((err) => {
    process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
    process.exit(1);
  });
"""
        proc = subprocess.run(
            [node, "-e", harness, mg_js_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node runtime test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("RUNTIME_OK", proc.stdout)

    def test_lightbox_slot_isolation_and_previous_lighting_sync_in_standalone_and_embedded(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        mg_js_path = str((STATIC_JS / "morph_game.js").resolve())
        harness = r"""
const fs = require("fs");
const vm = require("vm");

function createDom() {
  const docListeners = {};

  function makeEl(tag, attrs = {}, parent = null) {
    const listeners = {};
    const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
    const props = {};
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
      open: "open" in attrs,
      src: attrs.src || "",
      alt: attrs.alt || "",
      title: attrs.title || "",
      textContent: attrs.text || "",
      scrollTop: 0,
      offsetWidth: 200,
      offsetHeight: 200,
      style: {
        _props: props,
        transform: "",
        transition: "",
        willChange: "",
        setProperty(k, v) { props[k] = String(v); },
        removeProperty(k) { delete props[k]; },
        getPropertyValue(k) { return props[k] || ""; },
      },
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
        [Symbol.iterator]() { return classes.values(); },
      },
      getAttribute(k) {
        if (k === "open") return el.open ? "" : null;
        return k in el.attrs ? String(el.attrs[k]) : null;
      },
      setAttribute(k, v) {
        el.attrs[k] = String(v);
        if (k === "open") el.open = true;
      },
      removeAttribute(k) {
        delete el.attrs[k];
        if (k === "open") el.open = false;
      },
      showModal() { el.open = true; el.attrs.open = ""; },
      close() { el.open = false; delete el.attrs.open; },
      focus() {},
      scrollIntoView() {},
      getBoundingClientRect() { return { left: 0, top: 0, width: 200, height: 200 }; },
      contains(node) {
        let cur = node;
        while (cur) {
          if (cur === el) return true;
          cur = cur.parentNode;
        }
        return false;
      },
      appendChild(child) {
        child.parentNode = el;
        child.parentElement = el;
        el.children.push(child);
        return child;
      },
      removeChild(child) {
        const idx = el.children.indexOf(child);
        if (idx !== -1) el.children.splice(idx, 1);
        child.parentNode = null;
        child.parentElement = null;
        return child;
      },
      remove() { if (el.parentNode) el.parentNode.removeChild(el); },
      addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
      removeEventListener(type, fn) {
        listeners[type] = (listeners[type] || []).filter((f) => f !== fn);
      },
      dispatchEvent(ev) {
        ev.target = ev.target || el;
        ev.defaultPrevented = Boolean(ev.defaultPrevented);
        ev._stopped = false;
        ev.preventDefault = ev.preventDefault || function () { ev.defaultPrevented = true; };
        ev.stopPropagation = ev.stopPropagation || function () { ev._stopped = true; };
        const path = [];
        let cur = el;
        while (cur) { path.push(cur); cur = cur.parentNode; }
        for (const node of path) {
          (node._listeners[ev.type] || []).slice().forEach((fn) => fn(ev));
          if (!ev.bubbles || ev._stopped) break;
        }
        if (ev.bubbles && !ev._stopped) {
          (docListeners[ev.type] || []).slice().forEach((fn) => fn(ev));
        }
        return !ev.defaultPrevented;
      },
      click(extra = {}) {
        const ev = Object.assign({ type: "click", bubbles: true, target: el, clientX: 100, clientY: 100 }, extra);
        el.dispatchEvent(ev);
        return ev;
      },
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
          if (part === "dialog[open]") return el.tagName === "DIALOG" && el.open;
          if (part.startsWith("#")) return el.getAttribute("id") === part.slice(1);
          if (part.startsWith(".")) return classes.has(part.slice(1));
          const m = part.match(/^([a-z]+)?\[([^\]=]+)(?:=['"]?([^'"\]]+)['"]?)?\]$/i);
          if (m) {
            if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
            const got = el.getAttribute(m[2]);
            if (m[3] === undefined) return got !== null;
            return got === m[3];
          }
          return el.tagName === part.toUpperCase();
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
        function walk(node) {
          for (const ch of node.children) {
            if (ch.matches && ch.matches(sel)) out.push(ch);
            walk(ch);
          }
        }
        walk(el);
        return out;
      },
      querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
      _listeners: listeners,
    };
    if (parent) parent.appendChild(el);
    return el;
  }

  const docRoot = makeEl("html");
  docRoot._isRoot = true;
  const body = makeEl("body", {}, docRoot);
  const document = {
    body,
    title: "Morphology | Beetle Gallery",
    createElement(tag) { return makeEl(tag); },
    createTextNode(t) { return makeEl("#text", { text: t }); },
    getElementById(id) { return docRoot.querySelector("#" + id); },
    querySelector(sel) { return docRoot.querySelector(sel); },
    querySelectorAll(sel) { return docRoot.querySelectorAll(sel); },
    addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
    removeEventListener(type, fn) {
      docListeners[type] = (docListeners[type] || []).filter((f) => f !== fn);
    },
    dispatchEvent(ev) {
      (docListeners[ev.type] || []).slice().forEach((fn) => fn(ev));
      return true;
    },
  };
  return { makeEl, body, document };
}

function collectText(node) {
  let out = node.textContent || "";
  for (const ch of node.children || []) out += collectText(ch);
  return out;
}

function buildPickerResultCard(makeEl, parent, opts = {}) {
  const flaggedSlots = new Set(opts.flaggedSlots || [2]);
  const res = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "77" }, parent);
  const taxHolder = makeEl("div", { "data-mg-taxonomy-json": "", hidden: "" }, res);
  makeEl("script", {
    id: "mg-card-taxonomy",
    type: "application/json",
    text: JSON.stringify({
      "0": {
        has_any: true,
        validated: true,
        source: "truth",
        source_label: "Validated ID",
        dots: ["truth"],
        ranks: [{ rank: "species", name: "Ips typographus", italic: true, dots: ["truth"] }],
      },
      "1": { has_any: false, ranks: [] },
    }),
  }, taxHolder);

  for (let s = 0; s < 4; s += 1) {
    const tile = makeEl("div", { class: "mg-match-result-tile", "data-slot": String(s) }, res);
    const frame = makeEl("div", { class: "mg-match-frame", "data-mg": "photo-wrap" }, tile);
    const flagAttrs = {
      type: "button",
      class: "mg-tile-flag",
      "data-mg-report-open": "",
      "data-row-id": "77",
      "data-slot": String(s),
      "data-answered": "1",
    };
    if (flaggedSlots.has(s)) flagAttrs.disabled = "";
    makeEl("button", flagAttrs, frame);
    makeEl("button", {
      type: "button",
      "data-mg": "zoom-open",
      "data-zoom-src": `/crop_${s}.jpg`,
      "data-zoom-slot": String(s),
      "data-zoom-label": `Specimen ${s}`,
    }, frame);
  }
  const bar = makeEl("div", { class: "mg-match-toolbar" }, res);
  makeEl("button", { type: "button", "data-mg": "light-toggle", "aria-expanded": "false" }, bar);
  const lPanel = makeEl("div", { "data-mg": "light-panel", hidden: "" }, bar);
  makeEl("input", { type: "range", "data-mg": "brightness", value: "100" }, lPanel);
  makeEl("input", { type: "range", "data-mg": "contrast", value: "100" }, lPanel);
  makeEl("div", { class: "mg-side-footer" }, res);
  const nf = makeEl("form", { "data-mg": "next", action: "/game/morphology/next/" }, res);
  makeEl("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, nf);
  makeEl("button", { type: "submit", "data-testid": "mg-next" }, nf);
  return res;
}

function buildSinglePhotoCard(makeEl, parent) {
  const card = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "88" }, parent);
  const taxHolder = makeEl("div", { "data-mg-taxonomy-json": "", hidden: "" }, card);
  makeEl("script", {
    id: "mg-card-taxonomy",
    type: "application/json",
    text: JSON.stringify({
      "0": {
        has_any: true,
        validated: true,
        source: "truth",
        source_label: "Validated ID",
        dots: ["truth"],
        ranks: [{ rank: "species", name: "Xyleborus affinis", italic: true, dots: ["truth"] }],
      },
    }),
  }, taxHolder);
  const wrap = makeEl("div", { class: "mg-photo-wrap", "data-mg": "photo-wrap" }, card);
  makeEl("button", {
    type: "button",
    "data-mg-report-open": "",
    "data-row-id": "88",
    "data-slot": "0",
    "data-answered": "1",
  }, wrap);
  // Single-photo trigger without data-zoom-slot exercises omitted-slot fallback
  makeEl("button", {
    type: "button",
    "data-mg": "zoom-open",
    "data-zoom-src": "/single.jpg",
    "data-zoom-label": "Single specimen",
  }, wrap);
  makeEl("button", { type: "button", "data-mg": "light-toggle", "aria-expanded": "false" }, wrap);
  const lPanel = makeEl("div", { "data-mg": "light-panel", hidden: "" }, wrap);
  makeEl("input", { type: "range", "data-mg": "brightness", value: "100" }, lPanel);
  makeEl("input", { type: "range", "data-mg": "contrast", value: "100" }, lPanel);
  makeEl("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, card);
  return card;
}

const mgCode = fs.readFileSync(process.argv[1], "utf8");

async function testFlow(mode) {
  const dom = createDom();
  const { makeEl, body, document } = dom;
  const container = mode === "standalone"
    ? makeEl("div", {
        id: "morph-game",
        class: "mg-page",
        "data-next": "/game/morphology/next/",
        "data-report-image-url": "/game/morphology/report-image/",
      }, body)
    : makeEl("div", { id: "mixed-extra" }, body);

  if (mode === "standalone") {
    const ff = makeEl("form", { id: "mg-filter-form", action: "/game/morphology/next/" }, container);
    makeEl("input", { name: "submode", value: "match" }, ff);
  }
  const cardEl = makeEl("div", {
    id: mode === "standalone" ? "mg-card" : "mixed-extra-inner",
    ...(mode === "standalone" ? { "data-mg-preloaded": "1" } : {}),
  }, container);

  // Shared dialogs (lightbox + previous)
  const lightbox = makeEl("dialog", {
    id: "mg-lightbox",
    class: "mg-dialog mg-lightbox",
    "data-report-image-url": "/game/morphology/report-image/",
  }, container);
  const lbBody = makeEl("div", { class: "mg-lightbox-body" }, lightbox);
  const lbViewport = makeEl("div", { id: "mg-lightbox-viewport" }, lbBody);
  const lbCanvas = makeEl("div", { id: "mg-lightbox-canvas" }, lbViewport);
  makeEl("img", { id: "mg-lightbox-img" }, lbCanvas);
  const lbFlag = makeEl("button", { id: "mg-lightbox-flag", hidden: "" }, lbBody);
  const lbTax = makeEl("div", { id: "mg-lb-taxonomy", hidden: "" }, lightbox);
  makeEl("button", { id: "mg-lightbox-close" }, lightbox);

  const prevDlg = makeEl("div", { id: "mg-previous-dialog", hidden: "" }, container);
  const prevBody = makeEl("div", { id: "mg-previous-body" }, prevDlg);
  makeEl("div", { "data-mg-previous-foot": "" }, prevDlg);
  makeEl("button", { id: "mg-previous-close" }, prevDlg);
  makeEl("button", { id: "mg-previous-done" }, prevDlg);

  function bindInnerHtml(el) {
    Object.defineProperty(el, "innerHTML", {
      set(html) {
        el.children.length = 0;
        if (html === "PICKER_RES_SLOT2_FLAGGED") buildPickerResultCard(makeEl, el, { flaggedSlots: [2] });
        else if (html === "PICKER_RES_SLOT0_FLAGGED") buildPickerResultCard(makeEl, el, { flaggedSlots: [0] });
        else if (html === "SINGLE_RES") buildSinglePhotoCard(makeEl, el);
      },
      get() { return ""; },
    });
  }
  bindInnerHtml(cardEl);
  bindInnerHtml(prevBody);

  const reportPayloads = [];
  let popoverOpen = false;
  let popoverClosedCount = 0;
  let nextCardQueue = mode === "standalone" ? ["PICKER_RES_SLOT0_FLAGGED", "SINGLE_RES"] : [];

  const sandbox = {
    window: null,
    document,
    console,
    URL,
    Event: function (type, opts) { this.type = type; this.bubbles = Boolean(opts && opts.bubbles); },
    CustomEvent: function (type, opts) { this.type = type; this.detail = opts && opts.detail; },
    FormData: function () { this._d = {}; this.set = (k, v) => { this._d[k] = String(v); }; this.get = (k) => this._d[k] || ""; },
    fetch() {
      const next = nextCardQueue.shift() || "SINGLE_RES";
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ card: next }) });
    },
    requestAnimationFrame: (fn) => { fn(); return 1; },
    cancelAnimationFrame: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    Date: { _now: 10000, now() { return this._now; } },
  };
  sandbox.window = sandbox;
  sandbox.location = { href: "https://example.test/game/morphology/", origin: "https://example.test", pathname: "/game/morphology/" };
  sandbox.innerWidth = 1024;
  sandbox.matchMedia = () => ({ matches: true });
  sandbox.addEventListener = () => {};
  sandbox.removeEventListener = () => {};
  sandbox.FlagRoiModal = {
    isOpen() { return false; },
    open(cfg) { reportPayloads.push(cfg.payload); },
    close() {},
  };
  sandbox.GameProgressPopover = {
    isOpen() { return popoverOpen; },
    close() { popoverOpen = false; popoverClosedCount += 1; },
  };

  if (mode === "standalone") {
    cardEl.innerHTML = "PICKER_RES_SLOT2_FLAGGED";
  }
  vm.runInNewContext(mgCode, sandbox);
  const flush = () => new Promise((r) => setImmediate(r));

  let host = null;
  if (mode === "embedded") {
    host = sandbox.MorphGameCard.createHost({
      hostEl: container,
      cardEl,
      isActive: () => true,
      reportImageUrl: "/game/morphology/report-image/",
    });
    host.mountHtml("PICKER_RES_SLOT2_FLAGGED");
  }

  // Bug 1 & Bug 5 on Picker slot 2 (flagged, no taxonomy):
  // Flag button MUST stay hidden, clicking it MUST NOT fall back to slot 0, and taxonomy MUST NOT show slot 0's species!
  const zooms = cardEl.querySelectorAll("[data-mg='zoom-open']");
  zooms[2].click();
  if (!lbFlag.hidden) throw new Error(mode + ": #mg-lightbox-flag visible on already-flagged slot 2");
  const beforeReports = reportPayloads.length;
  lbFlag.click();
  if (reportPayloads.length !== beforeReports) {
    throw new Error(mode + ": clicking #mg-lightbox-flag on flagged slot 2 reported " + JSON.stringify(reportPayloads));
  }
  if (!lbTax.hidden || collectText(lbTax).includes("Ips typographus")) {
    throw new Error(mode + ": slot 2 without taxonomy fell back to slot 0 taxonomy: " + collectText(lbTax));
  }

  // Bug 5 on slot 1 (has_any: false): taxonomy stays hidden
  zooms[1].click();
  if (!lbTax.hidden || collectText(lbTax).includes("Ips typographus")) {
    throw new Error(mode + ": slot 1 empty taxonomy fell back to slot 0 taxonomy");
  }

  // Slot 0 (unflagged, has taxonomy): flag targets slot 0, taxonomy shows Ips typographus
  zooms[0].click();
  if (lbFlag.hidden) throw new Error(mode + ": unflagged slot 0 hid #mg-lightbox-flag");
  if (lbTax.hidden || !collectText(lbTax).includes("Ips typographus")) {
    throw new Error(mode + ": slot 0 missing its own taxonomy");
  }
  lbFlag.click();
  if (reportPayloads.length !== 1 || String(reportPayloads[0].slot) !== "0") {
    throw new Error(mode + ": unflagged slot 0 reported wrong slot: " + JSON.stringify(reportPayloads));
  }

  // Bug 1 when slot 0 itself is flagged and slots 1..3 are enabled: MUST NOT fall back to slot 1!
  if (mode === "embedded") {
    host.mountHtml("PICKER_RES_SLOT0_FLAGGED");
  } else {
    sandbox.Date._now += 1000;
    cardEl.querySelector("form[data-mg='next']").dispatchEvent({ type: "submit", bubbles: true, target: cardEl.querySelector("form[data-mg='next']") });
    await flush();
    await flush();
  }
  const zooms0Flagged = cardEl.querySelectorAll("[data-mg='zoom-open']");
  zooms0Flagged[0].click();
  if (!lbFlag.hidden) throw new Error(mode + ": #mg-lightbox-flag visible on already-flagged slot 0");
  lbFlag.click();
  if (reportPayloads.length !== 1) {
    throw new Error(mode + ": clicking #mg-lightbox-flag on flagged slot 0 fell back to another slot: " + JSON.stringify(reportPayloads));
  }

  // Omitted slot fallback in single-photo mode still finds slot 0 flag + slot 0 taxonomy
  if (mode === "embedded") {
    host.mountHtml("SINGLE_RES");
  } else {
    sandbox.Date._now += 1000;
    cardEl.querySelector("form[data-mg='next']").dispatchEvent({ type: "submit", bubbles: true, target: cardEl.querySelector("form[data-mg='next']") });
    await flush();
    await flush();
  }
  cardEl.querySelector("[data-mg='zoom-open']").click();
  if (lbFlag.hidden) throw new Error(mode + ": single-photo omitted slot hid #mg-lightbox-flag");
  if (lbTax.hidden || !collectText(lbTax).includes("Xyleborus affinis")) {
    throw new Error(mode + ": single-photo omitted slot did not fall back to slot 0 taxonomy");
  }
  lbFlag.click();
  if (reportPayloads.length !== 2 || String(reportPayloads[1].slot) !== "0") {
    throw new Error(mode + ": single-photo omitted slot did not report slot 0");
  }

  // Bug 7: Active Lighting sliders + toggle sync inside Previous dialog AND GameProgressPopover closes
  const brightEl = cardEl.querySelector("[data-mg='brightness']");
  const contrastEl = cardEl.querySelector("[data-mg='contrast']");
  brightEl.value = "170";
  brightEl.dispatchEvent({ type: "input", bubbles: true, target: brightEl });
  contrastEl.value = "130";
  contrastEl.dispatchEvent({ type: "input", bubbles: true, target: contrastEl });

  popoverOpen = true;
  if (mode === "embedded") {
    const opened = host.openPrevious();
    if (!opened) throw new Error("embedded: openPrevious returned false");
  } else {
    cardEl.querySelector("[data-mg='back']").click();
  }
  if (popoverOpen || popoverClosedCount < 1) {
    throw new Error(mode + ": opening Previous did not close GameProgressPopover");
  }
  const prevBright = prevBody.querySelector("[data-mg='brightness']");
  const prevContrast = prevBody.querySelector("[data-mg='contrast']");
  const prevLightToggle = prevBody.querySelector("[data-mg='light-toggle']");
  if (!prevBright || prevBright.value !== "170") {
    throw new Error(mode + ": Previous brightness slider not synced: " + (prevBright && prevBright.value));
  }
  if (!prevContrast || prevContrast.value !== "130") {
    throw new Error(mode + ": Previous contrast slider not synced: " + (prevContrast && prevContrast.value));
  }
  if (!prevLightToggle || !prevLightToggle.classList.contains("is-on")) {
    throw new Error(mode + ": Previous lighting toggle missing .is-on");
  }

  // Also verify direct MorphGameCard.openPrevious(html) (used by Mixed mode in game_play.html)
  if (mode === "embedded") {
    sandbox.MorphGameCard.closePrevious();
    popoverOpen = true;
    sandbox.MorphGameCard.openPrevious("PICKER_RES_SLOT2_FLAGGED");
    if (popoverOpen || prevBody.querySelector("[data-mg='brightness']").value !== "170") {
      throw new Error("embedded MorphGameCard.openPrevious did not sync lighting or close popover");
    }
  }
}

Promise.resolve()
  .then(() => testFlow("standalone"))
  .then(() => testFlow("embedded"))
  .then(() => { process.stdout.write("INTEGRATION_OK\n"); })
  .catch((err) => {
    process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
    process.exit(1);
  });
"""
        proc = subprocess.run(
            [node, "-e", harness, mg_js_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node integration test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("INTEGRATION_OK", proc.stdout)
