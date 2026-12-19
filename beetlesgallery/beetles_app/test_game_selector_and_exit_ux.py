"""Tests for the multi-select Game Selection dropdown, Fact Check availability without open groups,
unified Session summary exit modal, Orientation clean buttons, and 'Bad box' flag rename."""
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.urls import reverse

from beetlesgallery.beetles_app import (
    fact_game,
    game,
    game_levels,
    game_views,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.models import (
    GamePreference,
    GameReport,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeOpenGroup,
    KnowledgeSource,
    PlayerScore,
)
from beetlesgallery.beetles_app.test_game import GameCase

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
JS_DIR = BASE / "static" / "js"


class SelectedModesAndMixTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        self.client.force_login(self.user)

    def _grant_all(self):
        GamePreference.objects.update_or_create(
            player=self.user,
            defaults={"granted_perks": ["all"], "play_mode": "both", "selected_modes": []},
        )
        PlayerScore.objects.update_or_create(
            player=self.user, defaults={"score": 6000.0, "rating": 0.9, "accuracy": 0.9, "judged": 100},
        )

    def test_selected_modes_defaults_to_all_unlocked(self):
        pref = GamePreference.objects.create(player=self.user)
        self.assertEqual(pref.selected_modes, [])
        selected = game_levels.selected_modes_for(self.user, available_extra={"orient"})
        self.assertEqual(selected, ["orient", "pair"])

    def test_prefs_endpoint_validates_filters_and_syncs_selected_modes(self):
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            # Unknown mode key -> 400
            bad = self.post("game_prefs", {"selected_modes": ["not_a_game"]})
            self.assertEqual(bad.status_code, 400)

            # All-locked modes for Level 1 player -> 400
            locked_only = self.post("game_prefs", {"selected_modes": ["classify", "source"]})
            self.assertEqual(locked_only.status_code, 400)

            # Mixed unlocked + locked filters strictly to unlocked subset (["pair"] out of ["orient", "pair"])
            mixed = self.post("game_prefs", {"selected_modes": ["pair", "classify"]})
            self.assertEqual(mixed.status_code, 200)
            pref = GamePreference.objects.get(player=self.user)
            self.assertEqual(pref.selected_modes, ["pair"])
            self.assertEqual(pref.play_mode, "pair")

            # Empty list resets to all unlocked
            reset = self.post("game_prefs", {"selected_modes": []})
            self.assertEqual(reset.status_code, 200)
            pref.refresh_from_db()
            self.assertEqual(pref.selected_modes, [])
            self.assertEqual(pref.play_mode, "both")

            # Grant all perks -> single extra mode returns redirect_url
            self._grant_all()
            for key, expected_part in (
                ("orient", reverse("orient_game")),
                ("morph_locate", reverse("morph_locate_game")),
                ("morph_pair", reverse("morph_pair_game")),
                ("source", reverse("fact_game")),
            ):
                with self.subTest(mode=key):
                    res = self.post("game_prefs", {"selected_modes": [key]})
                    self.assertEqual(res.status_code, 200)
                    body = res.json()
                    self.assertIn(expected_part, body.get("redirect_url", ""))
                    pref.refresh_from_db()
                    self.assertEqual(pref.selected_modes, [key])
                    self.assertEqual(pref.play_mode, "both")

            # Selecting ALL unlocked collapses back to [] (all unlocked)
            all_res = self.post("game_prefs", {"selected_modes": list(game_levels.ALL_GAME_MODE_KEYS)})
            self.assertEqual(all_res.status_code, 200)
            pref.refresh_from_db()
            self.assertEqual(pref.selected_modes, [])
            self.assertEqual(pref.play_mode, "both")

    def test_custom_subset_restricts_shares_and_mixed_batch_modes(self):
        self._grant_all()
        for taxon in (self.t_affinis, self.t_ferr, self.t_plat):
            for _ in range(4):
                self.roi(taxon, validated=True)

        res = self.post("game_prefs", {"selected_modes": ["pair", "odd"]})
        self.assertEqual(res.status_code, 200)
        shares = game_levels.all_mode_shares(
            self.user, available_extra={"orient", "morph", "fact"}, session_answered=10,
        )
        self.assertEqual(set(shares), {"pair", "odd"})
        self.assertAlmostEqual(sum(shares.values()), 1.0, places=5)

        items = game.build_mixed_items(self.user, 8)
        self.assertTrue(items)
        self.assertTrue({it["mode"] for it in items} <= {"pair", "odd"})

    def test_morph_submode_and_only_extras_start_payload(self):
        self._grant_all()
        # Only Morphology Map selected -> morph_submode == "locate"
        res_loc = self.post("game_prefs", {"selected_modes": ["orient", "morph_locate"]})
        self.assertEqual(res_loc.status_code, 200)
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            start_res = self.post("game_start", {"mode": "mixed", "fresh": True})
        self.assertEqual(start_res.status_code, 200)
        payload = start_res.json()
        self.assertTrue(payload.get("only_extras"))
        am = payload["prefs"]["all_modes"]
        self.assertEqual(am["classic_count"], 0)
        self.assertEqual(am["morph_submode"], "locate")
        self.assertTrue(am["orient_in_mixed"])
        self.assertTrue(am["morph_in_mixed"])
        self.assertFalse(am["fact_in_mixed"])

        # Only Morphology Picker + Fact Check -> morph_submode == "match", fact_min_session == 0
        self.post("game_prefs", {"selected_modes": ["morph_pair", "source"]})
        with mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            am2 = game_views._prefs(self.user)["all_modes"]
        self.assertEqual(am2["morph_submode"], "match")
        self.assertEqual(am2["fact_min_session"], 0)
        self.assertTrue(am2["fact_in_mixed"])


class SharedDropdownAndUnifiedExitModalTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        self.client.force_login(self.user)

    def test_all_four_game_shells_render_mode_picker_and_unified_exit_modal(self):
        GamePreference.objects.update_or_create(player=self.user, defaults={"granted_perks": ["all"]})
        src = KnowledgeSource.objects.create(
            source_id="src:shell-test",
            kind="paper",
            citation="Synthetic Shell Test Study (2026)",
            url="https://example.org/paper/shell",
        )
        fact = KnowledgeFact.objects.create(
            fact_id="f:shell-1",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-shell",
            label="Pinus sylvestris",
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=fact, source=src, supports=True, url="https://example.org/paper/shell",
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
                    res = self.client.get(url)
                    self.assertEqual(res.status_code, 200)
                    html = res.content.decode()
                    # Shared multi-select Game Selection dropdown in easiest -> hardest order
                    self.assertIn('data-testid="game-mode-picker"', html)
                    self.assertIn('data-testid="gmp-select-all"', html)
                    self.assertIn('data-testid="gmp-apply">Apply</button>', html)
                    self.assertNotIn("Apply mix", html)
                    self.assertNotIn('class="gmp-only-pill"', html)
                    picker_start = html.index('data-testid="game-mode-picker"')
                    picker_end = html.index("</details>", picker_start)
                    self.assertNotIn("Play only", html[picker_start:picker_end])
                    markers = [f'data-testid="gmp-item-{k}"' for k in game_levels.ALL_GAME_MODE_KEYS]
                    positions = [html.index(m) for m in markers]
                    self.assertEqual(positions, sorted(positions))
                    # Shared compact Session summary exit modal
                    self.assertIn('data-testid="game-exit-modal"', html)
                    self.assertIn(">Session summary</h2>", html)
                    self.assertIn('data-testid="recap-home">Exit</a>', html)
                    self.assertIn('data-testid="recap-more">Keep playing</button>', html)
                    self.assertIn('id="recap-learn"', html)
                    self.assertIn('id="recap-losses-dialog"', html)
                    self.assertNotIn(">Play home</a>", html)
                    self.assertIn("js/game_exit_modal.js", html)
                    self.assertIn("js/game_mode_picker.js", html)

    def test_locked_modes_use_full_word_level_never_l_abbreviations(self):
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            html = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        start = html.index('data-testid="game-mode-picker"')
        end = html.index("</details>", start)
        picker_html = html[start:end]
        for lvl in (2, 3, 4):
            self.assertIn(f"Level {lvl}", picker_html)
            self.assertNotRegex(picker_html, rf"\bL{lvl}\b")
        self.assertIn("fi-rr-lock", picker_html)

    def test_session_storage_cross_game_tracking_and_loading_indicator(self):
        exit_js = (JS_DIR / "game_exit_modal.js").read_text(encoding="utf-8")
        picker_js = (JS_DIR / "game_mode_picker.js").read_text(encoding="utf-8")
        self.assertIn("bag:game-session-since", exit_js)
        self.assertIn("markModeSwitch", exit_js)
        self.assertIn("window.GameSession.markModeSwitch()", picker_js)
        self.assertIn("window.showPageLoading", picker_js)
        self.assertIn("window.showPageLoading", exit_js)


class OrientationCleanButtonsAndBadBoxTests(GameCase):
    def test_orientation_templates_have_zero_inline_kbd_pills_and_consistent_shortcuts(self):
        q_src = (TEMPLATES / "includes/orient_game_question.html").read_text(encoding="utf-8")
        choices_block = q_src[q_src.index('data-testid="og-choices"'):q_src.index("data-og-submit-hint")]
        self.assertNotIn('<kbd class="kbd"', choices_block)
        self.assertIn('data-testid="og-submit"', q_src)
        self.assertIn(">Submit</span>", q_src)

        play_src = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        orient_block = play_src[play_src.index('id="orient-panel"'):play_src.index('id="rank-lock"')]
        self.assertNotIn('<kbd class="kbd"', orient_block)

        og_css = (Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "css" / "orient_game.css").read_text(encoding="utf-8")
        self.assertIn("@media (pointer: coarse)", og_css)
        self.assertIn("#og-shell.has-kbd .kbd", og_css)

        og_js = (JS_DIR / "orient_game.js").read_text(encoding="utf-8")
        for expected in (
            'up: ["ArrowUp", "w"]',
            'down: ["ArrowDown", "s"]',
            'left: ["ArrowLeft", "a"]',
            'right: ["ArrowRight", "d"]',
            'next: ["Enter", " "]',
            'skip: ["Backspace", "Delete", "End", "x"]',
            'back: ["b", "z"]',
            'photo: ["Home", "q", "v"]',
            'light: ["PageUp", "e", "l"]',
            'report: ["PageDown", "r"]',
            "window.GameExitModal.open(",
        ):
            self.assertIn(expected, og_js)

    def test_bad_box_flag_reason_renamed_everywhere(self):
        self.assertEqual(GameReport.Reason.BAD_BOX.label, "Bad box")
        self.assertEqual(dict(game_views.FEED_REPORT_REASONS)["bad_box"], "Bad box")
        orient_reasons = {k: label for k, label, _hint in orient_game.REPORT_REASONS}
        self.assertEqual(orient_reasons["bad_box"], "Bad box")

        self.client.force_login(self.user)
        play_html = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn(">Bad box<", play_html)
        self.assertNotIn("Box doesn't fit", play_html)

        orient_html = self.client.get(reverse("orient_game")).content.decode()
        self.assertIn("<strong>Bad box</strong>", orient_html)
        self.assertNotIn("Box doesn't fit", orient_html)

    def test_game_picker_and_zero_loss_copy_clean(self):
        picker_js = (JS_DIR / "game_mode_picker.js").read_text(encoding="utf-8")
        self.assertNotIn("Play only", picker_js)
        self.assertIn("showLoading(details);", picker_js)
        self.assertIn("hideLoading(details);", picker_js)
        input_css = (Path(__file__).resolve().parent.parent / "static" / "css" / "input.css").read_text(encoding="utf-8")
        idx = input_css.index("#nav-loading-indicator {")
        self.assertIn("z-index: 94;", input_css[idx:idx + 140])
        exit_js = (JS_DIR / "game_exit_modal.js").read_text(encoding="utf-8")
        self.assertIn("No points were lost, well done!", exit_js)
        self.assertNotIn("No checked beetles in this session", exit_js)
        game_home_tpl = (Path(__file__).resolve().parent.parent / "templates" / "beetles" / "game_home.html").read_text(encoding="utf-8")
        self.assertIn("No points were lost, well done!", game_home_tpl)
        self.assertNotIn("No checked beetles in this session", game_home_tpl)


class FactCheckWithoutOpenGroupsAndEightHomeCardsTests(GameCase):
    def test_fact_check_available_when_kg_facts_loaded_without_open_groups(self):
        cache.clear()
        KnowledgeOpenGroup.objects.all().delete()
        KnowledgeFact.objects.all().delete()
        self.assertFalse(fact_game.available())

        # Load synthetic readable-source KG facts with ZERO KnowledgeOpenGroup rows
        src = KnowledgeSource.objects.create(
            source_id="src:test-1",
            kind="paper",
            citation="Synthetic Beetle Study (2026)",
            url="https://example.org/paper/1",
        )
        for idx, host in enumerate(("Quercus robur", "Pinus sylvestris"), start=1):
            fact = KnowledgeFact.objects.create(
                fact_id=f"f:synth-{idx}",
                subject=f"species:{self.t_affinis.valid_species_id}",
                section="hosts",
                predicate="has_host",
                target=f"gbif:host-{idx}",
                label=host,
                in_release=True,
            )
            KnowledgeEvidence.objects.create(
                fact=fact, source=src, supports=True, url="https://example.org/paper/1",
            )
        cache.clear()

        self.assertEqual(KnowledgeOpenGroup.objects.count(), 0)
        self.assertTrue(fact_game.available())
        self.client.force_login(self.user)
        home = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="game-card-source"', home)
        self.assertIsNotNone(fact_game.next_question(self.user))

    def test_game_split_renders_all_eight_cards_in_four_column_grid(self):
        self.client.force_login(self.user)
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            home = self.client.get(reverse("game_home")).content.decode()
        self.assertIn("grid-cols-2 sm:grid-cols-4", home)
        expected_cards = [
            'data-testid="game-card-orientation"',
            'data-testid="game-card-pair"',
            'data-testid="game-card-morph-locate"',
            'data-testid="game-card-odd"',
            'data-testid="game-card-source"',
            'data-testid="game-card-select"',
            'data-testid="game-card-morph-pair"',
            'data-testid="game-card-classify"',
        ]
        positions = [home.index(c) for c in expected_cards]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("fi-rr-compass", home)
        self.assertIsNone(re.search(r"[\u2014]|\s[\u2013]\s", (TEMPLATES / "includes" / "game_split.html").read_text(encoding="utf-8")))
