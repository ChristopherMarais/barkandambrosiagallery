"""
Comprehensive tests for PR #3:
- Tilted multi-angle orientation combinations (12 valid 2-view & 3-view combos, opposite-pair blocking)
- Natural-language compound orientation parsing and human-readable display labels
- Partial-credit scoring (angle_overlap, gold check, settled check, open vote bonus, legacy oblique compat)
- Additive migration 0079_orient_multi_angle (saving 25-char 'lateral+posterior+ventral')
- Standalone Orientation & mixed-mode game_play.html Tilted UI + partial-credit result payload
- Image annotation (/tools/annotate/) interactive Orientation selector
- Multi-validate (/tools/bulk-validate/) strict species + orientation gating, orientation card/modal display,
  inline orientation endpoint permissions & validation, and auto-applying settled orientation proposals on mass validate
"""
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    areas,
    bulk_validate,
    orient_game,
    orient_game_rules as rules,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    GameAnswer,
    GameRound,
    ImageLock,
    ModelPrediction,
    OrientGameAnswer,
    OrientReview,
    PlayerSkill,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


class _TagCollector(HTMLParser):
    """Safe HTMLParser tag collector (avoids regexes on HTML/script markup)."""

    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class _InlineScriptExtractor(HTMLParser):
    """Safe HTMLParser extractor for inline <script> blocks (no regexes on <script> tags)."""

    def __init__(self):
        super().__init__()
        self._in_script = False
        self._chunks = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script" and not dict(attrs).get("src"):
            self._in_script = True
            self._chunks = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_script:
            self.scripts.append("".join(self._chunks))
            self._in_script = False
            self._chunks = []

    def handle_data(self, data):
        if self._in_script:
            self._chunks.append(data)


class TiltedOrientationRulesTests(SimpleTestCase):
    def test_exactly_twelve_valid_tilted_combinations_and_opposites_rejected(self):
        expected_pairs = (
            "dorsal+frontal",
            "dorsal+lateral",
            "dorsal+posterior",
            "frontal+lateral",
            "frontal+ventral",
            "lateral+posterior",
            "lateral+ventral",
            "posterior+ventral",
        )
        expected_triples = (
            "dorsal+frontal+lateral",
            "dorsal+lateral+posterior",
            "frontal+lateral+ventral",
            "lateral+posterior+ventral",
        )
        self.assertEqual(len(rules.TILTED_COMBINATIONS), 12)
        self.assertEqual(rules.TILTED_COMBINATIONS, expected_pairs + expected_triples)

        for combo in rules.TILTED_COMBINATIONS:
            parts = combo.split("+")
            with self.subTest(combo=combo):
                self.assertTrue(rules.is_valid_tilted_combo(parts))
                self.assertEqual(rules.make_tilted_key(list(reversed(parts))), combo)
                self.assertTrue(rules.is_tilted_key(combo))
                self.assertTrue(rules.is_propagatable(combo))
                self.assertIn(combo, rules.JUDGED)
                self.assertIn(combo, rules.VALID_CHOICES)
                self.assertEqual(rules.view_set(combo), frozenset(parts))

        # Reject opposite pairs, duplicates, single views, 4-view combos, and bare UI "tilted"
        for bad in (
            ["dorsal", "ventral"],
            ["frontal", "posterior"],
            ["dorsal", "lateral", "ventral"],
            ["frontal", "lateral", "posterior"],
            ["dorsal", "dorsal"],
            ["dorsal", "dorsal", "lateral"],
            ["dorsal"],
            ["dorsal", "lateral", "frontal", "posterior"],
            ["dorsal", "label"],
            [],
        ):
            with self.subTest(bad=bad):
                self.assertFalse(rules.is_valid_tilted_combo(bad))
                self.assertEqual(rules.make_tilted_key(bad), "")

        self.assertEqual(rules.normalize_choice("tilted"), "")
        self.assertEqual(rules.normalize_choice("dorsal+ventral"), "")
        self.assertEqual(rules.normalize_choice("lateral+dorsal"), "dorsal+lateral")
        self.assertEqual(rules.normalize_choice("posterior+lateral+ventral"), "lateral+posterior+ventral")
        self.assertTrue(rules.is_tilted_key("oblique"))
        self.assertFalse(rules.is_tilted_key("dorsal"))
        self.assertFalse(rules.is_tilted_key("label"))

    def test_natural_language_compound_parsing_and_display_labels(self):
        cases = [
            ("dorso-lateral", "dorsal+lateral"),
            ("dorsolateral", "dorsal+lateral"),
            ("latero-dorsal", "dorsal+lateral"),
            ("dorsal / lateral", "dorsal+lateral"),
            ("ventro-lateral", "lateral+ventral"),
            ("ventrolateral", "lateral+ventral"),
            ("latero-ventral", "lateral+ventral"),
            ("antero-lateral", "frontal+lateral"),
            ("anterolateral", "frontal+lateral"),
            ("fronto-lateral", "frontal+lateral"),
            ("postero-lateral", "lateral+posterior"),
            ("posterolateral", "lateral+posterior"),
            ("dorso-posterior", "dorsal+posterior"),
            ("dorsal + posterior", "dorsal+posterior"),
            ("dorsal + lateral + posterior", "dorsal+lateral+posterior"),
            ("Tilted: Dorsal + Lateral", "dorsal+lateral"),
            ("lateral+dorsal", "dorsal+lateral"),
            ("oblique", "oblique"),
            ("tilted", "oblique"),
            ("3/4", "oblique"),
            ("three-quarter", "oblique"),
            ("angled", "oblique"),
            # Impossible opposite pair gracefully falls back to legacy "oblique"
            ("dorsal / ventral", "oblique"),
            ("dorsal+ventral", "oblique"),
            ("frontal + posterior", "oblique"),
            ("unclear", ""),
            ("gibberish", ""),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(rules.canonical_orientation(raw), expected)

        # Human-readable labels display cardinal axes in canonical natural order (Dorsal, Lateral, Ventral, Frontal, Posterior)
        self.assertEqual(rules.orientation_label("dorsal"), "Dorsal")
        self.assertEqual(rules.orientation_label("dorsal+lateral"), "Tilted: Dorsal + Lateral")
        self.assertEqual(rules.orientation_label("dorsal+lateral+posterior"), "Tilted: Dorsal + Lateral + Posterior")
        self.assertEqual(rules.orientation_label("lateral+posterior+ventral"), "Tilted: Lateral + Ventral + Posterior")
        self.assertEqual(rules.orientation_label("frontal+lateral"), "Tilted: Lateral + Frontal")
        self.assertEqual(rules.orientation_label("oblique"), "Tilted (unspecified)")
        self.assertEqual(rules.orientation_label("label"), "Not a beetle")
        self.assertEqual(rules.orientation_label("unclear"), "Unclear")
        self.assertEqual(rules.orientation_label("tilted"), "Tilted")

    def test_partial_credit_overlap_scoring_verdict_and_green_grey_gradient(self):
        # Jaccard overlaps
        self.assertAlmostEqual(rules.angle_overlap("dorsal+lateral", "dorsal+lateral"), 1.0)
        self.assertAlmostEqual(rules.angle_overlap("dorsal+lateral+posterior", "dorsal+lateral"), 2 / 3)
        self.assertAlmostEqual(rules.angle_overlap("dorsal", "dorsal+lateral"), 0.5)
        self.assertAlmostEqual(rules.angle_overlap("dorsal+lateral", "dorsal"), 0.5)
        self.assertAlmostEqual(rules.angle_overlap("dorsal+posterior", "dorsal+lateral"), 1 / 3)
        self.assertAlmostEqual(rules.angle_overlap("ventral", "dorsal+lateral"), 0.0)
        self.assertAlmostEqual(rules.angle_overlap("label", "dorsal+lateral"), 0.0)
        # Legacy oblique compatibility
        self.assertAlmostEqual(rules.angle_overlap("dorsal+lateral", "oblique"), 1.0)
        self.assertAlmostEqual(rules.angle_overlap("oblique", "dorsal+lateral"), 0.5)

        # Gold check scoring
        self.assertEqual(rules.score_answer("check", "dorsal+lateral", "dorsal+lateral"), (True, 2.0))
        self.assertEqual(rules.score_answer("check", "dorsal+lateral", "dorsal+lateral+posterior"), (True, 1.33))
        self.assertEqual(rules.score_answer("check", "dorsal+lateral", "dorsal"), (True, 1.0))
        self.assertEqual(rules.score_answer("check", "dorsal", "dorsal+lateral"), (True, 1.0))
        self.assertEqual(rules.score_answer("check", "dorsal+lateral", "dorsal+posterior"), (None, 0.67))
        self.assertEqual(rules.score_answer("check", "dorsal+lateral", "ventral"), (False, -4.5))
        self.assertEqual(rules.score_answer("check", "oblique", "dorsal+lateral"), (True, 2.0))
        self.assertEqual(rules.score_answer("check", "dorsal+lateral", "oblique"), (True, 1.0))

        # Settled check scoring
        self.assertEqual(rules.score_answer("settled", "dorsal+lateral", "dorsal"), (True, 1.0))
        self.assertEqual(rules.score_answer("settled", "dorsal+lateral", "dorsal+posterior"), (None, 0.67))
        self.assertEqual(rules.score_answer("settled", "dorsal+lateral", "ventral"), (False, 0.0))

        # Open vote partial consensus bonus
        self.assertEqual(rules.score_answer("open", "", "dorsal+lateral", settled_aspect="dorsal+lateral"), (True, 2.5))
        self.assertEqual(rules.score_answer("open", "", "dorsal", settled_aspect="dorsal+lateral"), (True, 1.75))
        self.assertEqual(rules.score_answer("open", "", "dorsal+posterior", settled_aspect="dorsal+lateral"), (None, 1.5))
        self.assertEqual(rules.score_answer("open", "", "ventral", settled_aspect="dorsal+lateral"), (False, 1.0))

        # Verdicts & green-grey gradient (hue 142, never orange)
        self.assertEqual(rules.answer_verdict("dorsal+lateral", "dorsal+lateral"), "right")
        self.assertEqual(rules.answer_verdict("dorsal", "dorsal+lateral"), "partly")
        self.assertEqual(rules.answer_verdict("ventral", "dorsal+lateral"), "wrong")
        self.assertEqual(rules.answer_verdict("dorsal", ""), "open")
        self.assertEqual(rules.answer_verdict("unclear", "dorsal"), "unclear")
        self.assertEqual(rules.answer_verdict("skip", "dorsal"), "skip")

        c_low = rules.partly_verdict_color(1 / 3)
        c_high = rules.partly_verdict_color(2 / 3)
        self.assertTrue(c_low.startswith("hsl(142,"))
        self.assertTrue(c_high.startswith("hsl(142,"))
        self.assertNotEqual(c_low, c_high)


class TiltedMigrationUiAndGameTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        self.player = User.objects.create_user("tilted_player", password="pw")
        self.taxon = make_taxon(
            valid_species_id="TILT-1",
            scientific_name="Xyleborus tiltatus",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="tiltatus",
        )

    def test_migration_0079_stores_25_char_three_view_tilted_keys_and_partial_credit_result(self):
        long_key = "lateral+posterior+ventral"
        self.assertEqual(len(long_key), 25)

        img = make_image(image_file="tests/tilt_25.jpg", image_width=800, image_height=600, is_validated=True)
        roi = make_beetle(image=img, taxon=self.taxon, bbox="validated", aspect=long_key)

        row = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi,
            kind=OrientGameAnswer.Kind.CHECK,
            expected=long_key,
        )
        self.client.force_login(self.player)
        # Submit partial match: 2 of 3 views ("lateral+ventral" vs "lateral+posterior+ventral") -> overlap 2/3 -> +1.33 pts
        res = self.client.post(
            reverse("orient_game_answer"),
            {"id": str(row.pk), "choice": "ventral+lateral", "seconds": "3"},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        r = body["result"]
        self.assertEqual(r["choice"], "lateral+ventral")
        self.assertEqual(r["choice_label"], "Tilted: Lateral + Ventral")
        self.assertEqual(r["expected"], long_key)
        self.assertEqual(r["expected_label"], "Tilted: Lateral + Ventral + Posterior")
        self.assertEqual(r["verdict"], "partly")
        self.assertAlmostEqual(r["overlap"], round(2 / 3, 4))
        self.assertTrue(r["verdict_color"].startswith("hsl(142,"))
        self.assertIn("Partly correct", r["headline"])
        self.assertIn("2 of 3 views matched", r["headline"])
        self.assertAlmostEqual(r["points"], 1.33)
        self.assertEqual(r["points_text"], "+1.3 pts")
        self.assertIsNotNone(body["celebrate"])
        self.assertEqual(body["celebrate"]["colour"], "green")
        self.assertIn('data-testid="og-partly-dot"', body["card"])
        self.assertIn("hsl(142,", body["card"])

        # Exact 25-char key also saves in OrientGameAnswer.choice and OrientReview.aspect
        other_player = User.objects.create_user("tilted_exact", password="pw")
        row2 = OrientGameAnswer.objects.create(
            player=other_player,
            beetle=roi,
            kind=OrientGameAnswer.Kind.CHECK,
            expected=long_key,
        )
        ans2, _ = orient_game.answer(other_player, row2.pk, long_key)
        self.assertEqual(ans2.choice, long_key)
        self.assertTrue(ans2.correct)
        self.assertAlmostEqual(ans2.points, 2.0)

        rev = OrientReview.objects.create(
            roi=roi,
            decision=OrientReview.Decision.ACCEPTED,
            aspect=long_key,
            answers=3,
            support=1.0,
            reviewed_by=self.player,
        )
        rev.refresh_from_db()
        self.assertEqual(rev.aspect, long_key)

    def test_standalone_and_mixed_game_render_tilted_not_oblique_and_reject_invalid_combos(self):
        img = make_image(image_file="tests/tilt_ui.jpg", image_width=800, image_height=600, is_validated=True)
        roi = make_beetle(image=img, taxon=self.taxon, bbox="validated", aspect="dorsal+lateral")
        orient_game.clear_cache()

        self.client.force_login(self.player)
        standalone = self.client.get(reverse("orient_game")).content.decode()
        self.assertIn('data-testid="og-orient-menu"', standalone)
        self.assertNotIn('data-testid="og-tilted-toggle"', standalone)
        self.assertNotIn('role="switch"', standalone)
        self.assertIn("Pick up to 3.", standalone)
        self.assertNotIn("Pick up to 3 angles", standalone)
        self.assertNotIn('data-testid="og-choice-tilted"', standalone)
        self.assertNotIn('data-testid="og-choice-oblique"', standalone)
        self.assertNotIn(">Oblique<", standalone)
        # Game never leaks the saved orientation before answering
        self.assertNotIn("Saved:", standalone)
        self.assertNotIn("Tilted: Dorsal + Lateral", standalone)
        standalone_parser = _TagCollector()
        standalone_parser.feed(standalone)
        standalone_cardinals = [
            attrs for tag, attrs in standalone_parser.tags
            if tag == "button" and attrs.get("data-cardinal") == "1"
        ]
        self.assertEqual([a.get("data-choice") for a in standalone_cardinals], ["dorsal", "lateral", "ventral", "frontal", "posterior"])
        self.assertTrue(all(a.get("role") == "checkbox" and a.get("aria-checked") == "false" for a in standalone_cardinals))

        mixed = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('data-testid="mixed-orient-menu"', mixed)
        self.assertNotIn('data-testid="mixed-orient-tilted-toggle"', mixed)
        self.assertIn('data-testid="mixed-orient-summary"', mixed)
        self.assertNotIn('data-orient="tilted"', mixed)
        self.assertNotIn('data-orient="oblique"', mixed)
        # Verify 6 view options inside #orient-choices with direct checkboxes on cardinals and no Not a beetle or Tilted switch
        mixed_parser = _TagCollector()
        mixed_parser.feed(mixed)
        mixed_opts = [attrs.get("data-orient") for tag, attrs in mixed_parser.tags if tag == "button" and attrs.get("data-orient")]
        self.assertEqual(mixed_opts, ["dorsal", "lateral", "ventral", "frontal", "posterior", "unclear"])
        mixed_cardinals = [
            attrs for tag, attrs in mixed_parser.tags
            if tag == "button" and attrs.get("data-orient") and attrs.get("data-cardinal") == "1"
        ]
        self.assertEqual(len(mixed_cardinals), 5)
        self.assertTrue(all(a.get("role") == "checkbox" and a.get("aria-checked") == "false" for a in mixed_cardinals))
        mixed_switches = [
            attrs for tag, attrs in mixed_parser.tags
            if tag == "button" and attrs.get("role") == "switch"
        ]
        self.assertEqual(mixed_switches, [])

        # Bare "tilted" and opposite pairs are rejected with 400
        pending = OrientGameAnswer.objects.get(player=self.player, beetle=roi)
        for bad_choice in ("tilted", "dorsal+ventral", "frontal+posterior", "dorsal+lateral+ventral"):
            bad = self.client.post(reverse("orient_game_answer"), {"id": str(pending.pk), "choice": bad_choice})
            self.assertEqual(bad.status_code, 400, bad_choice)

    def test_orient_game_js_direct_checkbox_selection_blocks_opposites_and_caps_at_three(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        og_js_path = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js" / "orient_game.js"
        probe = r"""
        const fs = require('fs');
        const vm = require('vm');
        const js = fs.readFileSync(process.argv[1], 'utf8');

        function makeClassList(initial) {
          const set = new Set((initial || '').split(/\s+/).filter(Boolean));
          return {
            add: (...c) => c.forEach((x) => set.add(x)),
            remove: (...c) => c.forEach((x) => set.delete(x)),
            toggle: (x, force) => {
              if (force === undefined) { if (set.has(x)) set.delete(x); else set.add(x); }
              else if (force) set.add(x); else set.delete(x);
            },
            contains: (x) => set.has(x),
            toString: () => Array.from(set).join(' '),
          };
        }

        function makeEl(tag, attrs = {}) {
          const el = {
            tagName: tag.toUpperCase(),
            attrs: Object.assign({}, attrs),
            dataset: {},
            children: [],
            parentElement: null,
            classList: makeClassList(attrs.class || ''),
            style: { setProperty() {} },
            disabled: Boolean(attrs.disabled),
            hidden: Boolean(attrs.hidden),
            textContent: attrs.text || '',
            listeners: {},
            setAttribute(k, v) {
              this.attrs[k] = String(v);
              if (k === 'disabled') this.disabled = true;
            },
            getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
            removeAttribute(k) { delete this.attrs[k]; if (k === 'disabled') this.disabled = false; },
            addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
            scrollIntoView() {},
            focus() {},
            blur() {},
            matches(sel) {
              if (sel === "[data-testid='og-submit']") return this.dataset.testid === 'og-submit';
              if (sel === '.og-choice-btn') return this.classList.contains('og-choice-btn');
              return false;
            },
            closest(sel) {
              let cur = this;
              while (cur) {
                if (sel === '[data-choice]' && cur.dataset.choice) return cur;
                if (sel === "[data-og-form='answer']" && cur.dataset.ogForm === 'answer') return cur;
                if (sel === '.og-choice-btn' && cur.classList.contains('og-choice-btn')) return cur;
                if (sel === 'button, a' && (cur.tagName === 'BUTTON' || cur.tagName === 'A')) return cur;
                cur = cur.parentElement;
              }
              return null;
            },
            append(...nodes) {
              nodes.forEach((n) => { n.parentElement = this; this.children.push(n); });
            },
            querySelectorAll(sel) {
              const out = [];
              const walk = (n) => {
                for (const c of n.children) {
                  if (
                    (sel === '.og-choice-btn' && c.classList.contains('og-choice-btn'))
                    || (sel === '[data-og-back]' && 'ogBack' in c.dataset)
                    || (sel === '[data-og-img]' && 'ogImg' in c.dataset)
                  ) out.push(c);
                  walk(c);
                }
              };
              walk(this);
              return out;
            },
            querySelector(sel) {
              if (sel.startsWith('[data-shortcut="')) {
                const sc = sel.slice(16, -2);
                return this.querySelectorAll('.og-choice-btn').find((b) => b.dataset.shortcut === sc) || null;
              }
              const walk = (n) => {
                for (const c of n.children) {
                  if (
                    (sel === '.og-stage' && c.classList.contains('og-stage'))
                    || (sel === '.og-choices' && c.classList.contains('og-choices'))
                    || (sel === "[data-testid='og-submit']" && c.dataset.testid === 'og-submit')
                    || (sel === '[data-og-submit-hint]' && 'ogSubmitHint' in c.dataset)
                    || (sel === '[data-og-error]' && 'ogError' in c.dataset)
                  ) return c;
                  const found = walk(c);
                  if (found) return found;
                }
                return null;
              };
              return walk(this);
            },
          };
          Object.entries(attrs).forEach(([k, v]) => {
            if (k.startsWith('data-')) {
              const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
              el.dataset[camel] = String(v);
            }
          });
          return el;
        }

        const shell = makeEl('div', { id: 'og-shell', 'data-next-url': '/next', 'data-answer-url': '/answer', 'data-report-url': '/report', 'data-home-url': '/home' });
        const card = makeEl('div', { id: 'og-card' });
        const stage = makeEl('div', { class: 'og-stage', 'data-og-phase': 'question', 'data-row-id': '42' });
        const form = makeEl('form', { 'data-og-form': 'answer' });
        const choices = makeEl('div', { class: 'og-choices', role: 'group' });
        const btnDefs = [
          ['dorsal', '1', true],
          ['lateral', '2', true],
          ['ventral', '3', true],
          ['frontal', '4', true],
          ['posterior', '5', true],
          ['unclear', '6', false],
        ];
        const btns = {};
        btnDefs.forEach(([k, sc, isCard]) => {
          const b = makeEl('button', {
            class: 'og-choice-btn',
            role: isCard ? 'checkbox' : 'radio',
            'aria-checked': 'false',
            'data-choice': k,
            'data-shortcut': sc,
            ...(isCard ? { 'data-cardinal': '1' } : {}),
          });
          btns[k] = b;
          choices.append(b);
        });
        const hint = makeEl('p', { 'data-og-submit-hint': '', text: 'Pick up to 3.' });
        const submitBtn = makeEl('button', { 'data-testid': 'og-submit', disabled: true });
        const errEl = makeEl('p', { 'data-og-error': '', hidden: true });
        form.append(errEl, choices, hint, submitBtn);
        stage.append(form);
        card.append(stage);
        shell.append(card);

        const byId = { 'og-shell': shell, 'og-card': card };
        const docListeners = {};
        let lastPosted = null;

        const sandbox = {
          console,
          Date,
          Map,
          Set,
          Array,
          Number,
          Boolean,
          String,
          Math,
          performance: { now: () => 1000 },
          setTimeout,
          clearTimeout,
          fetch: async (_url, opts) => {
            lastPosted = JSON.parse(opts.body);
            return { ok: true, status: 200, json: async () => ({ ok: true }) };
          },
          getComputedStyle: () => ({ display: 'flex', gridTemplateColumns: '' }),
          document: {
            cookie: '',
            activeElement: null,
            getElementById: (id) => byId[id] || null,
            querySelector: () => null,
            createElement: (tag) => makeEl(tag),
            addEventListener: (ev, fn) => { (docListeners[ev] = docListeners[ev] || []).push(fn); },
          },
          window: {
            matchMedia: () => ({ matches: true }),
            addEventListener: () => {},
          },
        };
        sandbox.globalThis = sandbox;
        vm.runInNewContext(js, sandbox);

        const clickBtn = (key) => {
          (card.listeners.click || []).forEach((fn) => fn({ target: btns[key] }));
        };
        const fireKey = (key) => {
          (docListeners.keydown || []).forEach((fn) => fn({
            key, repeat: false, ctrlKey: false, metaKey: false, altKey: false,
            defaultPrevented: false, target: card, preventDefault() {},
          }));
        };
        const submitForm = () => {
          (card.listeners.submit || []).forEach((fn) => fn({ target: form, preventDefault() {} }));
        };

        // 1. Tick dorsal directly -> enabled Submit, ventral disabled
        clickBtn('dorsal');
        const snap1 = {
          submitDisabled: submitBtn.disabled,
          dorsalChecked: btns.dorsal.getAttribute('aria-checked'),
          ventralDisabled: btns.ventral.getAttribute('aria-disabled'),
          hintHidden: hint.classList.contains('is-hidden'),
        };

        // 2. Trying to tick opposite ventral is blocked
        clickBtn('ventral');
        const ventralStillUnchecked = btns.ventral.getAttribute('aria-checked') === 'false';

        // 3. Tick lateral -> tilted summary appears
        clickBtn('lateral');
        const snap2 = {
          hintText: hint.textContent,
          hintHidden: hint.classList.contains('is-hidden'),
          lateralChecked: btns.lateral.getAttribute('aria-checked'),
        };

        // 4. Tick posterior -> 3-angle tilted summary, frontal disabled
        clickBtn('posterior');
        const snap3 = {
          hintText: hint.textContent,
          frontalDisabled: btns.frontal.getAttribute('aria-disabled'),
        };

        // 5. Trying to tick 4th angle (frontal) is ignored; submit posts sorted 3-angle key
        clickBtn('frontal');
        const frontalStillUnchecked = btns.frontal.getAttribute('aria-checked') === 'false';

        // 6. Click unclear clears cardinals and re-enables all 5 cardinals
        clickBtn('unclear');
        const snapUnclear = {
          dorsalChecked: btns.dorsal.getAttribute('aria-checked'),
          ventralDisabled: btns.ventral.getAttribute('aria-disabled'),
          unclearChecked: btns.unclear.getAttribute('aria-checked'),
          submitDisabled: submitBtn.disabled,
        };

        // 7. Click unclear again unselects -> Submit disabled, hint visible
        clickBtn('unclear');
        const snapCleared = {
          submitDisabled: submitBtn.disabled,
          hintText: hint.textContent,
          hintHidden: hint.classList.contains('is-hidden'),
        };

        // 8. Keyboard: '1' + '2' ticks dorsal + lateral; 't' does nothing; Submit sends dorsal+lateral
        fireKey('1');
        fireKey('t');
        fireKey('2');
        submitForm();

        process.stdout.write(JSON.stringify({
          snap1, ventralStillUnchecked, snap2, snap3, frontalStillUnchecked, snapUnclear, snapCleared, lastPosted,
        }));
        """
        run = subprocess.run([node, "-e", probe, str(og_js_path)], check=True, capture_output=True, text=True)
        out = json.loads(run.stdout)
        self.assertFalse(out["snap1"]["submitDisabled"])
        self.assertEqual(out["snap1"]["dorsalChecked"], "true")
        self.assertEqual(out["snap1"]["ventralDisabled"], "true")
        self.assertFalse(out["snap1"]["hintHidden"])
        self.assertTrue(out["ventralStillUnchecked"])
        self.assertEqual(out["snap2"]["hintText"], "Tilted: Dorsal + Lateral")
        self.assertFalse(out["snap2"]["hintHidden"])
        self.assertEqual(out["snap2"]["lateralChecked"], "true")
        self.assertEqual(out["snap3"]["hintText"], "Tilted: Dorsal + Lateral + Posterior")
        self.assertEqual(out["snap3"]["frontalDisabled"], "true")
        self.assertTrue(out["frontalStillUnchecked"])
        self.assertEqual(out["snapUnclear"]["dorsalChecked"], "false")
        self.assertIsNone(out["snapUnclear"]["ventralDisabled"])
        self.assertEqual(out["snapUnclear"]["unclearChecked"], "true")
        self.assertFalse(out["snapUnclear"]["submitDisabled"])
        self.assertTrue(out["snapCleared"]["submitDisabled"])
        self.assertEqual(out["snapCleared"]["hintText"], "Pick up to 3.")
        self.assertFalse(out["snapCleared"]["hintHidden"])
        self.assertEqual(out["lastPosted"]["choice"], "dorsal+lateral")

    def test_annotate_template_uses_unified_dropdown_with_direct_checkboxes(self):
        src = (TEMPLATES / "tool_annotate.html").read_text(encoding="utf-8")
        for expected in (
            'data-testid="annotate-orient-selector"',
            'data-testid="annotate-orient-trigger"',
            'data-testid="annotate-orient-menu"',
            'data-testid="annotate-orient-current"',
            'role="checkbox"',
            'aria-multiselectable="true"',
            'name="aspect" id="aspect-input-',
            "toggleAnnotOrientMenu(",
            "onAnnotOrientPick(",
            "clearAnnotOrient(",
        ):
            self.assertIn(expected, src)
        # Tilted switch toggle, redundant copy, and old pill/text inputs removed; no near-black #1f2937 in orientation styles
        self.assertNotIn('data-testid="annotate-orient-tilted-toggle"', src)
        self.assertNotIn("toggleAnnotOrientTilted(", src)
        self.assertNotIn('role="switch"', src)
        self.assertNotIn("Orientation (photography angle)", src)
        self.assertNotIn('<input type="text" name="aspect"', src)
        self.assertNotIn("annot-orient-pills", src)
        style_block = src[src.index("<style>"):src.index("</style>")]
        orient_css = style_block[style_block.index(".annot-orient-trigger"):]
        self.assertNotIn("#1f2937", orient_css)

        # Parse rendered HTML via HTMLParser (no regex on HTML/script)
        annotator = User.objects.create_user("annot_orient_user", password="pw")
        AreaGrant.objects.create(user=annotator, area=areas.ANNOTATE)
        self.client.force_login(annotator)
        res = self.client.get(reverse("tool_annotate"))
        self.assertEqual(res.status_code, 200)
        parser = _TagCollector()
        parser.feed(res.content.decode("utf-8"))
        text_aspect_inputs = [
            attrs for tag, attrs in parser.tags
            if tag == "input" and attrs.get("name") == "aspect" and attrs.get("type") == "text"
        ]
        self.assertEqual(text_aspect_inputs, [])

        # Functional Node check of collapsed dropdown, saved-orientation readout, and direct cardinal checkboxes (up to 3 non-opposing)
        node = shutil.which("node")
        if node:
            extractor = _InlineScriptExtractor()
            extractor.feed(src)
            main_js = max(extractor.scripts, key=len)
            orient_js = main_js[
                main_js.index("const ANNOT_CARDINALS ="):main_js.index("function orientAppliedHtml(")
            ]
            probe = r"""
            function escHtml(s) {
                return String(s == null ? '' : s)
                    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
            }
            const state = { bboxes: [{ aspect: '' }], isLockedByOther: false };
            const CAN_EDIT_RECORDS = true;
            function isRoiScopedLocked() { return false; }
            let currentHtml = '';
            let currentInputVal = '';
            const slot = {
                set innerHTML(v) {
                    currentHtml = v;
                    const m = v.match(/id="aspect-input-0" value="([^"]*)"/);
                    currentInputVal = m ? m[1] : '';
                },
                get innerHTML() { return currentHtml; },
            };
            const document = {
                getElementById(id) {
                    if (id === 'orient-selector-slot-0') return slot;
                    if (id === 'aspect-input-0') return { value: currentInputVal };
                    return null;
                },
            };
            """ + orient_js + r"""
            // 1. Empty ROI: collapsed, no Saved line, Select aspect placeholder, direct checkboxes without Tilted toggle, no "Not a beetle" option
            slot.innerHTML = buildOrientSelectorInnerHtml('', 0, '', '');
            const emptySnap = {
                hasSaved: currentHtml.includes('annotate-orient-current'),
                collapsed: currentHtml.includes('class="annot-orient-menu hidden"'),
                hasPlaceholder: currentHtml.includes('Select aspect'),
                hasNotBeetleChoice: currentHtml.includes('data-orient-choice="label"'),
                hasNotBeetleText: currentHtml.includes('Not a beetle'),
                hasUnclearChoice: currentHtml.includes('data-orient-choice="unclear"'),
                hasSwitch: currentHtml.includes('role="switch"'),
                hasCheckbox: currentHtml.includes('role="checkbox"'),
                val: currentInputVal,
            };
            // 2. Saved dorsal ROI: shows Saved: Dorsal above dropdown, collapsed by default, ventral blocked
            state.bboxes[0].aspect = 'dorsal';
            slot.innerHTML = buildOrientSelectorInnerHtml('dorsal', 0, '', 'dorsal');
            const savedSnap = {
                hasSaved: currentHtml.includes('Saved: <span class="font-semibold text-gray-900">Dorsal</span>'),
                collapsed: currentHtml.includes('class="annot-orient-menu hidden"'),
                val: currentInputVal,
            };
            // 3. Open dropdown, directly tick Lateral & Posterior (no toggle!) -> sorted 3-angle key, opposites blocked
            toggleAnnotOrientMenu(0);
            const openAfterClick = !currentHtml.includes('class="annot-orient-menu hidden"');
            const ventralBlocked = currentHtml.includes('data-orient-choice="ventral" data-cardinal="1" onclick="onAnnotOrientPick(0, \'ventral\')" disabled');
            onAnnotOrientPick(0, 'lateral');
            const twoAnglesSnap = {
                stillOpen: !currentHtml.includes('class="annot-orient-menu hidden"'),
                val: currentInputVal,
                label: currentHtml.includes('Tilted: Dorsal + Lateral'),
            };
            onAnnotOrientPick(0, 'posterior');
            const threeAnglesSnap = {
                stillOpen: !currentHtml.includes('class="annot-orient-menu hidden"'),
                val: currentInputVal,
                label: currentHtml.includes('Tilted: Dorsal + Lateral + Posterior'),
                frontalBlocked: currentHtml.includes('data-orient-choice="frontal" data-cardinal="1" onclick="onAnnotOrientPick(0, \'frontal\')" disabled'),
            };
            // Trying to tick blocked frontal is ignored
            onAnnotOrientPick(0, 'frontal');
            const afterBlockedPick = currentInputVal;
            // 4. Untick dorsal & lateral -> cleanly drops back to single cardinal 'posterior' and re-enables ventral
            onAnnotOrientPick(0, 'dorsal');
            onAnnotOrientPick(0, 'lateral');
            const singleBackSnap = {
                val: currentInputVal,
                ventralEnabled: !currentHtml.includes('data-orient-choice="ventral" data-cardinal="1" onclick="onAnnotOrientPick(0, \'ventral\')" disabled'),
            };
            // 5. Pick Unclear clears cardinals and closes dropdown
            onAnnotOrientPick(0, 'unclear');
            const unclearSnap = {
                closed: currentHtml.includes('class="annot-orient-menu hidden"'),
                val: currentInputVal,
            };
            // 6. Clear resets hidden input and closes dropdown
            clearAnnotOrient(0);
            const clearSnap = {
                closed: currentHtml.includes('class="annot-orient-menu hidden"'),
                val: currentInputVal,
            };
            // 7. Legacy saved 'label' still formats cleanly in Saved row without adding a dropdown option
            state.bboxes[0].aspect = 'label';
            slot.innerHTML = buildOrientSelectorInnerHtml('label', 0, '', 'label');
            const legacyLabelSnap = {
                hasSavedLabel: currentHtml.includes('Saved: <span class="font-semibold text-gray-900">Not a beetle</span>'),
                hasNotBeetleChoice: currentHtml.includes('data-orient-choice="label"'),
            };
            process.stdout.write(JSON.stringify({
                emptySnap, savedSnap, openAfterClick, ventralBlocked, twoAnglesSnap,
                threeAnglesSnap, afterBlockedPick, singleBackSnap, unclearSnap, clearSnap, legacyLabelSnap,
            }));
            """
            run = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
            out = json.loads(run.stdout)
            self.assertFalse(out["emptySnap"]["hasSaved"])
            self.assertTrue(out["emptySnap"]["collapsed"])
            self.assertTrue(out["emptySnap"]["hasPlaceholder"])
            self.assertFalse(out["emptySnap"]["hasNotBeetleChoice"])
            self.assertFalse(out["emptySnap"]["hasNotBeetleText"])
            self.assertTrue(out["emptySnap"]["hasUnclearChoice"])
            self.assertFalse(out["emptySnap"]["hasSwitch"])
            self.assertTrue(out["emptySnap"]["hasCheckbox"])
            self.assertEqual(out["emptySnap"]["val"], "")
            self.assertTrue(out["savedSnap"]["hasSaved"])
            self.assertTrue(out["savedSnap"]["collapsed"])
            self.assertEqual(out["savedSnap"]["val"], "dorsal")
            self.assertTrue(out["openAfterClick"])
            self.assertTrue(out["ventralBlocked"])
            self.assertTrue(out["twoAnglesSnap"]["stillOpen"])
            self.assertEqual(out["twoAnglesSnap"]["val"], "dorsal+lateral")
            self.assertTrue(out["twoAnglesSnap"]["label"])
            self.assertTrue(out["threeAnglesSnap"]["stillOpen"])
            self.assertEqual(out["threeAnglesSnap"]["val"], "dorsal+lateral+posterior")
            self.assertTrue(out["threeAnglesSnap"]["label"])
            self.assertTrue(out["threeAnglesSnap"]["frontalBlocked"])
            self.assertEqual(out["afterBlockedPick"], "dorsal+lateral+posterior")
            self.assertEqual(out["singleBackSnap"]["val"], "posterior")
            self.assertTrue(out["singleBackSnap"]["ventralEnabled"])
            self.assertTrue(out["unclearSnap"]["closed"])
            self.assertEqual(out["unclearSnap"]["val"], "unclear")
            self.assertTrue(out["clearSnap"]["closed"])
            self.assertEqual(out["clearSnap"]["val"], "")
            self.assertTrue(out["legacyLabelSnap"]["hasSavedLabel"])
            self.assertFalse(out["legacyLabelSnap"]["hasNotBeetleChoice"])


class MultiValidateStrictGatingAndOrientationTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        bulk_validate.bump_bulk_validate_cache()
        self.checker = User.objects.create_user("mv_checker", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        self.other = User.objects.create_user("mv_other", password="pw")
        self.client.force_login(self.checker)
        self.taxon = make_taxon(
            valid_species_id="MV-1",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            scientific_name="Xyleborus affinis",
        )
        self.voters = [User.objects.create_user(f"mv_voter_{i}", password="pw") for i in range(3)]

    def _settle_orient(self, roi, choice):
        for u in self.voters:
            row = OrientGameAnswer.objects.create(player=u, beetle=roi, kind=OrientGameAnswer.Kind.OPEN, expected="")
            orient_game.answer(u, row.pk, choice)

    def _listed(self):
        res = self.client.get(
            reverse("bulk_validate"),
            {"partial": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res.status_code, 200)
        return {str(i.pk) for i in res.context["page"].object_list}, res

    def test_strict_gating_requires_both_species_and_orientation_on_every_boxed_roi(self):
        # 1. Real species + saved aspect -> INCLUDED
        img_saved = make_image(image_institution="UF")
        make_beetle(image=img_saved, bbox="unvalidated", taxon=self.taxon, aspect="dorsal+lateral")

        # 1b. Real species + settled Aspect game proposal (blank aspect) -> INCLUDED
        img_settled_aspect = make_image(image_institution="BYU")
        roi_settled_aspect = make_beetle(image=img_settled_aspect, bbox="unvalidated", taxon=self.taxon, aspect="")
        self._settle_orient(roi_settled_aspect, "dorsal+lateral")

        # 2. Unnamed ROI with AI species prediction + settled aspect proposal -> EXCLUDED (strict species baseline)
        img_ai_only = make_image(image_institution="BYU")
        roi_ai_only = make_beetle(image=img_ai_only, bbox="unvalidated", taxon=None, aspect="")
        ModelPrediction.objects.create(
            roi=roi_ai_only, valid_species_id="MV-1", taxon=self.taxon, confidence=0.91, model_name="ibbi",
        )
        self._settle_orient(roi_ai_only, "dorsal+lateral")

        # 3. Unnamed ROI with trusted game species proposal + saved aspect -> EXCLUDED (strict species baseline)
        img_game_sp = make_image(image_institution="FSCA")
        roi_game_sp = make_beetle(image=img_game_sp, bbox="unvalidated", taxon=None, aspect="lateral")
        expert = User.objects.create_user("mv_species_expert", password="pw")
        for rank, branch in (
            ("subfamily", ""),
            ("tribe", "Scolytinae"),
            ("genus", "Xyleborini"),
            ("species", "Xyleborus"),
        ):
            PlayerSkill.objects.create(
                player=expert, rank=rank, branch=branch, correct=20, judged=20, lower_bound=0.9, proven=True,
            )
        rnd = GameRound.objects.create(
            player=expert, mode="classify", items=[{"a": str(roi_game_sp.id), "b": None, "check": False, "flip": False}],
        )
        GameAnswer.objects.create(
            round=rnd,
            player=expert,
            index=0,
            mode="classify",
            roi=roi_game_sp,
            is_check=False,
            skipped=False,
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )

        # 4. Species ONLY (no aspect, no proposal) -> EXCLUDED
        img_no_orient = make_image()
        make_beetle(image=img_no_orient, bbox="unvalidated", taxon=self.taxon, aspect="")

        # 5. Aspect ONLY (no species) -> EXCLUDED
        img_no_species = make_image()
        make_beetle(image=img_no_species, bbox="unvalidated", taxon=None, aspect="dorsal")

        # 5b. Taxon with blank scientific_name -> EXCLUDED
        blank_taxon = make_taxon(valid_species_id="MV-BLANK", scientific_name="")
        img_blank_sci = make_image()
        make_beetle(image=img_blank_sci, bbox="unvalidated", taxon=blank_taxon, aspect="dorsal")

        # 6. 2 boxed ROIs: ROI 1 has both, ROI 2 lacks aspect -> EXCLUDED
        img_partial_orient = make_image()
        make_beetle(image=img_partial_orient, bbox="unvalidated", taxon=self.taxon, aspect="dorsal")
        make_beetle(image=img_partial_orient, bbox="unvalidated", taxon=self.taxon, aspect="")

        # 7. 2 boxed ROIs: ROI 1 has both, ROI 2 lacks species -> EXCLUDED
        img_partial_species = make_image()
        make_beetle(image=img_partial_species, bbox="unvalidated", taxon=self.taxon, aspect="dorsal")
        make_beetle(image=img_partial_species, bbox="unvalidated", taxon=None, aspect="lateral")

        # 8. aspect="unclear" or gibberish with no proposal -> EXCLUDED
        img_unclear = make_image()
        make_beetle(image=img_unclear, bbox="unvalidated", taxon=self.taxon, aspect="unclear")
        img_gibberish = make_image()
        make_beetle(image=img_gibberish, bbox="unvalidated", taxon=self.taxon, aspect="not-a-real-view")

        listed_ids, res = self._listed()
        self.assertEqual(
            listed_ids,
            {str(img_saved.pk), str(img_settled_aspect.pk)},
        )
        html = res.content.decode("utf-8")
        self.assertIn("ready to validate", html)
        self.assertIn("<dt>Aspect</dt>", html)
        self.assertNotIn("<dt>Orientation</dt>", html)
        self.assertIn('data-testid="bulk-aspect"', html)
        self.assertIn("Tilted: Dorsal + Lateral", html)
        self.assertIn("Player suggestion", html)

    def test_mass_validate_applies_settled_orientation_proposal_and_records_review(self):
        long_tilted = "lateral+posterior+ventral"
        img = make_image()
        roi = make_beetle(image=img, bbox="unvalidated", taxon=self.taxon, aspect="")
        self._settle_orient(roi, long_tilted)

        # Eligible before mass validate
        listed_ids, _ = self._listed()
        self.assertEqual(listed_ids, {str(img.pk)})

        post_res = self.client.post(reverse("bulk_validate"), {"image": [str(img.pk)]})
        self.assertRedirects(post_res, reverse("bulk_validate"), fetch_redirect_response=False)

        img.refresh_from_db()
        roi.refresh_from_db()
        self.assertTrue(img.is_validated)
        self.assertTrue(roi.bbox_is_validated)
        self.assertEqual(roi.aspect, long_tilted)

        review = OrientReview.objects.get(roi=roi)
        self.assertEqual(review.decision, OrientReview.Decision.ACCEPTED)
        self.assertEqual(review.aspect, long_tilted)
        self.assertEqual(review.reviewed_by, self.checker)

        # Open voters received settled consensus bonus
        for u in self.voters:
            ans = OrientGameAnswer.objects.get(player=u, beetle=roi)
            self.assertTrue(ans.correct)
            self.assertAlmostEqual(ans.points, 2.5)

    def test_inline_orientation_endpoint_permissions_validation_and_detail_payload(self):
        img = make_image()
        roi = make_beetle(image=img, bbox="unvalidated", taxon=self.taxon, aspect="")
        self._settle_orient(roi, "dorsal+posterior")
        url = reverse("bulk_validate_roi_orientation", args=[roi.pk])

        # Detail payload exposes aspect_label, orient_update_url, and orient_proposal
        detail_res = self.client.get(reverse("bulk_validate_image_detail", args=[img.pk]))
        self.assertEqual(detail_res.status_code, 200)
        roi_data = detail_res.json()["rois"][0]
        self.assertEqual(roi_data["orient_update_url"], url)
        self.assertEqual(roi_data["orient_proposal"]["aspect"], "dorsal+posterior")
        self.assertEqual(roi_data["orient_proposal"]["label"], "Tilted: Dorsal + Posterior")

        # Permission enforcement: anon -> 302, basic/staff without BULK_VALIDATE -> 403, GET -> 405
        self.client.logout()
        self.assertEqual(self.client.post(url, json.dumps({"aspect": "dorsal"}), content_type="application/json").status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(url, json.dumps({"aspect": "dorsal"}), content_type="application/json").status_code, 403)
        self.client.force_login(self.checker)
        self.assertEqual(self.client.get(url).status_code, 405)

        # Invalid payloads -> 400
        for bad in ({}, {"aspect": "tilted"}, {"aspect": "dorsal+ventral"}, {"aspect": "skip"}, {"decision": "maybe"}):
            bad_res = self.client.post(url, json.dumps(bad), content_type="application/json")
            self.assertEqual(bad_res.status_code, 400, bad)

        # Lock by another user -> 409
        lock = ImageLock.objects.create(image_asset=img, locked_by=self.other)
        locked_res = self.client.post(url, json.dumps({"aspect": "dorsal"}), content_type="application/json")
        self.assertEqual(locked_res.status_code, 409)
        lock.delete()

        # Accept pending proposal -> applies aspect & records OrientReview(ACCEPTED)
        acc_res = self.client.post(url, json.dumps({"decision": "accept"}), content_type="application/json")
        self.assertEqual(acc_res.status_code, 200)
        acc_data = acc_res.json()
        self.assertTrue(acc_data["ok"])
        self.assertEqual(acc_data["aspect"], "dorsal+posterior")
        self.assertEqual(acc_data["aspect_label"], "Tilted: Dorsal + Posterior")
        roi.refresh_from_db()
        self.assertEqual(roi.aspect, "dorsal+posterior")
        self.assertTrue(OrientReview.objects.filter(roi=roi, decision=OrientReview.Decision.ACCEPTED).exists())
        self.assertEqual(
            roi.history.first().history_change_reason,
            "Multi-validate: confirmed Aspect game proposal",
        )

        # Direct inline update to 25-char tilted angle and cardinal angle
        upd_res = self.client.post(
            url, json.dumps({"aspect": "ventral+posterior+lateral"}), content_type="application/json",
        )
        self.assertEqual(upd_res.status_code, 200)
        self.assertEqual(upd_res.json()["aspect"], "lateral+posterior+ventral")
        self.assertEqual(upd_res.json()["aspect_label"], "Tilted: Lateral + Ventral + Posterior")
        roi.refresh_from_db()
        self.assertEqual(roi.aspect, "lateral+posterior+ventral")

        card_res = self.client.post(url, json.dumps({"aspect": "frontal"}), content_type="application/json")
        self.assertEqual(card_res.status_code, 200)
        self.assertEqual(card_res.json()["aspect"], "frontal")
        self.assertEqual(card_res.json()["aspect_label"], "Frontal")
        roi.refresh_from_db()
        self.assertEqual(roi.aspect, "frontal")

    def test_bulk_validate_details_opens_specimen_page_directly_without_modal(self):
        src = (TEMPLATES / "bulk_validate.html").read_text(encoding="utf-8")
        results_src = (TEMPLATES / "includes" / "bulk_validate_results.html").read_text(encoding="utf-8")
        # Legacy Details modal and inline orientation editing UI are completely gone; zero innerHTML
        for forbidden in (
            "bulk-roi-detail-modal",
            "bv-modal-backdrop",
            "formatModalOrientation",
            "bv-modal-orient-current",
            "buildOrientationSection",
            "bv-orient-pills",
            "bv-orient-pill",
            "bv-orient-accept",
            "bv-orient-dismiss",
            "bv-orient-save-tilted",
            "data-orient-choice",
            "innerHTML",
        ):
            self.assertNotIn(forbidden, src, f"bulk_validate.html must not render Details modal or editable orientation UI: {forbidden}")
        self.assertIn("{% url 'beetle_detail' image.primary_roi.pk %}", results_src)
        self.assertIn('target="_blank" rel="noopener"', results_src)
