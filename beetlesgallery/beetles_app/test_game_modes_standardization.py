"""Cross-mode standardization tests across all 4 game shells:
game_play.html (Classic + All Modes), orient_game, morph_game, and fact_game.

Verifies:
1. Mixed / All-game-modes visual and interactive parity with solo Morphology and Fact Check.
2. Working Submit button in every game mode (including Orientation) and zero "Answer" submit buttons.
3. Canonical shared keyboard shortcuts embedded inside each game's Info / How to play modal across all 4 shells.
4. Consistent chrome, action footers (Skip | Back | Submit), touch-hidden kbd caps, and clean copy.
"""
import re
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


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class MixedModeParityStaticTests(SimpleTestCase):
    """game_play.html must render Morphology and Fact Check identically to solo modes."""

    def test_game_play_loads_morph_fact_and_shortcuts_assets(self):
        src = _read(TEMPLATES / "game_play.html")
        for asset in (
            "css/morph_game.css",
            "css/fact_game.css",
            "css/game_shortcuts.css",
            "js/game_shortcuts.js",
            "js/morph_game.js",
            "js/fact_game.js",
        ):
            self.assertIn(asset, src, f"game_play.html must load {asset}")

    def test_game_play_does_not_cripple_or_hide_morph_controls_in_mixed_extra(self):
        src = _read(TEMPLATES / "game_play.html")
        style_block = src[src.index("<style>"):src.index("</style>")]
        for forbidden in (
            "#mixed-extra .mg-photo-tools",
            "#mixed-extra .mg-match-toolbar",
            "#mixed-extra .mg-tile-zoom",
            "#mixed-extra .mg-light-panel",
            "#mixed-extra .mg-reset-zoom",
            "#mixed-extra .mg-match-check",
            "#mixed-extra-inner { max-width: 44rem",
        ):
            self.assertNotIn(forbidden, style_block, f"Found crippling mixed-extra override: {forbidden}")

    def test_game_play_mounts_morph_and_fact_via_shared_host_controllers(self):
        play_src = _read(TEMPLATES / "game_play.html")
        self.assertIn("window.MorphGameCard.createHost(", play_src)
        self.assertIn("window.FactGameCard.createHost(", play_src)
        self.assertIn('extraEl.classList.toggle("mg-stage", mode === "morph")', play_src)
        self.assertIn('extraEl.classList.toggle("fg-stage", mode === "fact")', play_src)
        self.assertIn('extraInner.classList.toggle("mg-card-host", mode === "morph")', play_src)
        self.assertIn('extraInner.classList.toggle("fg-stage-inner", mode === "fact")', play_src)
        self.assertIn('include "beetles/includes/morph_game_dialogs.html"', play_src)
        self.assertIn('include "beetles/includes/fact_game_previous.html"', play_src)

        morph_js = _read(STATIC_JS / "morph_game.js")
        self.assertIn("window.MorphGameCard =", morph_js)
        self.assertLess(
            morph_js.index("window.MorphGameCard ="),
            morph_js.index('document.getElementById("morph-game")'),
            "MorphGameCard must be exposed before the solo #morph-game guard",
        )

        fact_js = _read(STATIC_JS / "fact_game.js")
        self.assertIn("window.FactGameCard =", fact_js)
        self.assertLess(
            fact_js.index("window.FactGameCard ="),
            fact_js.index('document.getElementById("fact-game")'),
            "FactGameCard must be exposed before the solo #fact-game guard",
        )


class SubmitButtonAndWordingStandardizationTests(SimpleTestCase):
    """Every game shell uses Submit (never Answer) and Orientation uses select-then-Submit."""

    def test_zero_answer_primary_submit_buttons_across_all_question_templates(self):
        for rel in (
            "game_play.html",
            "includes/orient_game_question.html",
            "includes/morph_game_question.html",
            "includes/fact_game_question.html",
        ):
            src = _read(TEMPLATES / rel)
            self.assertNotRegex(
                src,
                r"<button[^>]*>(\s*<span>)?Answer(</span>)?(\s*<[^>]+>)*\s*</button>",
                f"{rel} must use Submit, not Answer",
            )

    def test_submit_skip_back_buttons_present_in_all_four_question_templates(self):
        play_src = _read(TEMPLATES / "game_play.html")
        self.assertIn('id="skip"', play_src)
        self.assertIn('id="back"', play_src)
        self.assertIn('id="submit"', play_src)
        self.assertIn('<span id="submit-text">Submit</span>', play_src)

        og_q = _read(TEMPLATES / "includes/orient_game_question.html")
        self.assertIn('data-og-form="answer"', og_q)
        self.assertIn('data-testid="og-skip-btn"', og_q)
        self.assertIn('data-testid="og-back-btn"', og_q)
        self.assertIn('data-testid="og-submit"', og_q)
        self.assertIn("<span>Submit</span>", og_q)
        self.assertIn("og-actions-bar", og_q)

        mg_q = _read(TEMPLATES / "includes/morph_game_question.html")
        self.assertEqual(mg_q.count('data-testid="mg-answer"'), 2)
        self.assertEqual(mg_q.count('data-testid="mg-back"'), 3)
        self.assertEqual(mg_q.count('data-testid="mg-skip"'), 2)
        self.assertEqual(mg_q.count("<span>Submit</span>"), 2)
        self.assertEqual(mg_q.count("mg-actions-bar"), 2)

        fg_q = _read(TEMPLATES / "includes/fact_game_question.html")
        self.assertEqual(fg_q.count('data-testid="fg-answer"'), 3)
        self.assertEqual(fg_q.count('data-testid="fg-back"'), 4)
        self.assertEqual(fg_q.count('data-testid="fg-skip"'), 3)
        self.assertEqual(fg_q.count("<span>Submit</span>"), 3)
        self.assertEqual(fg_q.count("fg-actions-bar"), 3)

    def test_orientation_click_and_number_keys_select_without_auto_submitting(self):
        og_js = _read(STATIC_JS / "orient_game.js")
        self.assertIn("function selectChoice(", og_js)
        self.assertIn("selectedChoice", og_js)
        # Clicking a non-skip choice button calls selectChoice, not submitChoice directly
        click_start = og_js.index('closest("[data-choice]")')
        click_block = og_js[click_start:click_start + 350]
        self.assertIn("selectChoice(choiceBtn.dataset.choice);", click_block)
        # Form submit is what submits selectedChoice
        self.assertIn('closest("[data-og-form=\'answer\']")', og_js)
        self.assertIn("submitChoice(selectedChoice,", og_js)

        # Inline Orientation in game_play.html also selects without auto-submitting
        play_src = _read(TEMPLATES / "game_play.html")
        orient_click_start = play_src.index("orientButtons = Array.from")
        orient_click_block = play_src[orient_click_start:orient_click_start + 300]
        self.assertIn("setOrientChoice(b.dataset.orient);", orient_click_block)
        self.assertNotIn("submitOrient(", orient_click_block)

        key_start = play_src.index('if (!busy && e.key >= "1" && e.key <= "9")')
        key_block = play_src[key_start:key_start + 350]
        self.assertIn("setOrientChoice(ob.dataset.orient);", key_block)
        self.assertNotIn("submitOrient(", key_block)

    def test_uniform_action_grid_toolbar_height_and_clean_exit_wording(self):
        for css_file in ("orient_game.css", "morph_game.css", "fact_game.css"):
            css = _read(STATIC_CSS / css_file)
            self.assertIn("grid-template-columns: max-content max-content minmax(0, 1fr);", css, css_file)
            self.assertIn("grid-template-columns: max-content minmax(0, 1fr);", css, css_file)
            self.assertIn("@media (pointer: coarse)", css, css_file)
            self.assertIn(".has-kbd", css, css_file)

        picker_css = _read(STATIC_CSS / "game_mode_picker.css")
        self.assertIn("height: 2.75rem;", picker_css)

        for rel in (
            "game_play.html",
            "orient_game.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "morph_game.html",
            "includes/morph_game_question.html",
            "includes/morph_game_dialogs.html",
            "fact_game.html",
            "includes/fact_game_question.html",
            "includes/game_shortcuts_content.html",
        ):
            src = _read(TEMPLATES / rel)
            self.assertNotIn("Return to Play home", src, rel)
            self.assertNotIn("Back to the game home", src, rel)
            self.assertNotIn("<span>Light</span>", src, rel)


class CanonicalKeyboardShortcutsStaticTests(SimpleTestCase):
    """All 4 game shells implement the exact same canonical keyboard shortcut map."""

    def test_canonical_keys_shared_across_all_four_shells(self):
        sources = {
            "game_play.html": _read(TEMPLATES / "game_play.html"),
            "orient_game.js": _read(STATIC_JS / "orient_game.js"),
            "morph_game.js": _read(STATIC_JS / "morph_game.js"),
            "fact_game.js": _read(STATIC_JS / "fact_game.js"),
        }
        shared_keys = (
            'up: ["ArrowUp", "w"]',
            'down: ["ArrowDown", "s"]',
            'left: ["ArrowLeft", "a"]',
            'right: ["ArrowRight", "d"]',
            'next: ["Enter", " "]',
            'skip: ["Delete", "End", "x"]',
            'back: ["Backspace", "z"]',
            'report: ["PageDown", "r"]',
        )
        for name, src in sources.items():
            for fragment in shared_keys:
                self.assertIn(fragment, src, f"{name} missing canonical key mapping: {fragment}")
            # Lone Ctrl tap for Back in every shell
            self.assertIn('=== "Control"', src, f"{name} missing lone Ctrl tap for Back")

        # Photo shells also share zoom (Q/V/Home) and lighting (L/E/PageUp)
        for name in ("game_play.html", "orient_game.js", "morph_game.js"):
            self.assertIn('photo: ["Home", "q", "v"]', sources[name], name)
            self.assertIn('light: ["PageUp", "e", "l"]', sources[name], name)

    def test_shortcuts_content_merged_into_info_modal_in_all_four_shells(self):
        for rel in ("game_play.html", "orient_game.html", "morph_game.html", "fact_game.html"):
            src = _read(TEMPLATES / rel)
            self.assertNotIn('include "beetles/includes/game_shortcuts_button.html"', src, rel)
            self.assertNotIn('include "beetles/includes/game_shortcuts_modal.html"', src, rel)
            self.assertIn('include "beetles/includes/game_shortcuts_content.html"', src, rel)
            self.assertIn("css/game_shortcuts.css", src, rel)
            self.assertIn("js/game_shortcuts.js", src, rel)

    def test_no_prose_dashes_in_new_and_updated_ui_copy(self):
        for path in (
            TEMPLATES / "includes/game_shortcuts_content.html",
            TEMPLATES / "includes/morph_game_dialogs.html",
            TEMPLATES / "includes/orient_game_question.html",
            TEMPLATES / "includes/orient_game_result.html",
            TEMPLATES / "orient_game.html",
        ):
            text = _read(path)
            self.assertNotIn("\u2014", text, f"Unexpected em-dash in {path.name}")
            self.assertNotIn(" \u2013 ", text, f"Unexpected spaced en-dash in {path.name}")
            self.assertNotIn("&mdash;", text, f"Unexpected &mdash; in {path.name}")


class AllFourGameShellsRenderedParityTests(GameCase):
    """Live rendered HTML checks across all 4 game shell endpoints."""

    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        morph_game.clear_cache()
        # Grant level 5/6 perks so Morphology and Fact Check render cleanly for self.user
        GamePreference.objects.update_or_create(
            player=self.user,
            defaults={"granted_perks": ["morphology", "fact_check"]},
        )

    def _seed_fact_and_morph_synthetic(self):
        # Minimal synthetic KG facts + ROI (zero real KG data)
        roi = self.roi(taxon=self.t_affinis, validated=True)
        roi.aspect = "dorsal"
        roi.save(update_fields=["aspect"])

        src = KnowledgeSource.objects.create(
            source_id="src:std-test-1",
            kind="paper",
            citation="Synthetic Standardization Study (2026)",
            url="https://example.org/std/1",
        )
        for idx, host in enumerate(("Host alpha", "Host beta"), start=1):
            fact = KnowledgeFact.objects.create(
                fact_id=f"f:std-host-{idx}",
                subject=f"species:{self.t_affinis.valid_species_id}",
                section="hosts",
                predicate="has_host",
                target=f"gbif:std-{idx}",
                label=host,
                in_release=True,
            )
            KnowledgeEvidence.objects.create(
                fact=fact,
                source=src,
                supports=True,
                url="https://example.org/std/1",
            )
        KnowledgeFact.objects.create(
            fact_id="f:std-morph-1",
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

    def test_all_four_shells_render_identical_shortcuts_table_and_submit_chrome(self):
        self._seed_fact_and_morph_synthetic()
        self.client.force_login(self.user)

        urls = {
            "game_play": reverse("game_play", args=["mixed"]),
            "orient_game": reverse("orient_game"),
            "morph_game": reverse("morph_game"),
            "fact_game": reverse("fact_game"),
        }
        tables = {}
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            for name, url in urls.items():
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200, name)
                html = resp.content.decode()
                self.assertNotIn('data-testid="game-shortcuts-btn"', html, name)
                self.assertNotIn('data-testid="game-shortcuts-dialog"', html, name)
                self.assertNotIn('id="game-shortcuts-dialog"', html, name)
                self.assertIn('data-testid="game-shortcuts-content"', html, name)
                self.assertIn('data-testid="game-mode-picker"', html, name)
                self.assertIn('data-testid="game-exit-modal"', html, name)
                # Extract the rendered shortcuts table verbatim and assert all 4 shells match identically
                m = re.search(
                    r'<table class="gks-table" data-testid="game-shortcuts-table">.*?</table>',
                    html,
                    flags=re.S,
                )
                self.assertIsNotNone(m, f"{name} missing rendered shortcuts table")
                tables[name] = m.group(0)

        self.assertEqual(len(set(tables.values())), 1, "Shortcuts table must be identical across all 4 game shells")

        # Orientation renders flame goal chip + Submit button disabled by default + zero kbd in option buttons
        og_html = self.client.get(urls["orient_game"]).content.decode()
        self.assertIn('id="og-chip"', og_html)
        self.assertIn("fi-rr-flame", og_html)
        self.assertIn('data-testid="og-submit"', og_html)
        self.assertIn("<span>Submit</span>", og_html)
        self.assertIn('data-testid="og-review"', og_html)
        self.assertNotIn('data-testid="og-previous-dialog"', og_html)

        # Fact Check renders Submit (never Answer) and Back button
        fg_html = self.client.get(urls["fact_game"]).content.decode()
        self.assertIn('data-testid="fg-answer"', fg_html)
        self.assertIn("<span>Submit</span>", fg_html)
        self.assertIn('data-testid="fg-back"', fg_html)
        self.assertIn('data-testid="fg-previous-dialog"', fg_html)
        self.assertNotIn("<span>Answer</span>", fg_html)

        # Morphology page + live question card render Submit (never Answer), Back, and shared dialogs
        mg_html = self.client.get(urls["morph_game"]).content.decode()
        self.assertIn('data-testid="mg-previous-dialog"', mg_html)
        self.assertIn('data-testid="mg-lightbox"', mg_html)
        self.assertIn('data-testid="mg-term-dialog"', mg_html)
        self.assertNotIn("<span>Answer</span>", mg_html)

        mg_next = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "thorax"})
        self.assertEqual(mg_next.status_code, 200)
        mg_card = mg_next.json()["card"]
        self.assertIn('data-testid="mg-answer"', mg_card)
        self.assertIn("<span>Submit</span>", mg_card)
        self.assertIn('data-testid="mg-back"', mg_card)
        self.assertIn('data-testid="mg-skip"', mg_card)
        self.assertNotIn("<span>Answer</span>", mg_card)
