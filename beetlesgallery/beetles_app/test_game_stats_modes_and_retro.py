"""
Tests for the Game Statistics overhaul:
1. "Kind" -> "Fact type" in fact_kind_accuracy.html; "Labelled" -> "Labelled beetles" on Statistics & Report.
2. Per-mode summaries across all 8 game modes (game_mode_stats.mode_summaries): top_earning_mode,
   Points-by-mode comparison bar, 8 mode buttons + <dialog> modals (inline Fact Check table moved into modal).
3. All-8-mode loss breakdown (game_mode_stats.all_mode_losses): red horizontal bar plot + borderless info modal.
4. Retroactive validation credits summary (game_mode_stats.retroactive_summary) across validated beetles,
   validated orientations, validated morphology pins, and validated facts.
5. Theme/accessibility guardrails: zero prose dashes, no text-gray-400 on <button>, no interactive elements
   in <summary>, and valid play URLs for all 8 modes.
"""
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import game_levels, game_mode_stats
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import (
    GameAnswer,
    GamePreference,
    GameRound,
    MorphGameAnswer,
    MorphGamePlayer,
    OrientGameAnswer,
    OrientGamePlayer,
    RetroCredit,
)
from beetlesgallery.beetles_app.test_auth_and_theme_rules import _find_prose_dash_lines
from beetlesgallery.beetles_app.test_fact_game import ALBA, SCHEDL, ReadingCase
from beetlesgallery.beetles_app.test_game import AFFINIS, FERR
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES_DIR = REPO_ROOT / "beetlesgallery" / "templates"
STATIC_JS_DIR = REPO_ROOT / "beetlesgallery" / "static" / "js"


class _VisibleTextCollector(HTMLParser):
    """Collect visible text nodes outside <script> and <style> blocks."""

    def __init__(self):
        super().__init__()
        self._skip = 0
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data):
        if self._skip == 0:
            self.chunks.append(data)


class _HtmlStructureInspector(HTMLParser):
    """Inspect dialog nesting, button classes, and <summary> children without regexes."""

    INTERACTIVE = frozenset({"a", "button", "input", "select", "textarea"})

    def __init__(self):
        super().__init__()
        self._dialog_stack = []
        self._summary_depth = 0
        self.fact_tables_outside_source_modal = 0
        self.fact_tables_inside_source_modal = 0
        self.buttons_with_gray_400 = []
        self.summary_interactive = []
        self.open_retro_details = False

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == "dialog":
            self._dialog_stack.append(attr_map.get("id", ""))
        if tag == "summary":
            self._summary_depth += 1
        elif self._summary_depth > 0 and tag in self.INTERACTIVE:
            self.summary_interactive.append((tag, attr_map))
        if tag == "details" and attr_map.get("data-testid") == "stats-retroactive" and "open" in attr_map:
            self.open_retro_details = True
        if attr_map.get("data-testid") == "fact-kind-accuracy":
            if "mode-summary-modal-source" in self._dialog_stack:
                self.fact_tables_inside_source_modal += 1
            else:
                self.fact_tables_outside_source_modal += 1
        if tag == "button":
            classes = (attr_map.get("class") or "").split()
            if "text-gray-400" in classes:
                self.buttons_with_gray_400.append(attr_map)

    def handle_endtag(self, tag):
        if tag == "dialog" and self._dialog_stack:
            self._dialog_stack.pop()
        if tag == "summary" and self._summary_depth > 0:
            self._summary_depth -= 1


class TerminologyAndModalLayoutTests(ReadingCase):
    """Verify Fact type / Submitted for review / Difficulty level wording and modalized Fact Check table on Statistics."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def test_fact_type_header_and_modalized_fact_check_on_statistics(self):
        self.settle()
        self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        self.ask(self.anna, "no", kind="made", says=ALBA)

        stats_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn("Submitted for review", stats_html)
        self.assertIn('data-testid="stats-submitted-for-review"', stats_html)
        self.assertNotIn('<div class="card-label">Labelled</div>', stats_html)
        self.assertNotIn('<div class="card-label">Labelled beetles</div>', stats_html)
        self.assertNotIn('data-testid="stats-fact-kinds"', stats_html)
        self.assertIn('data-testid="stats-game-modes"', stats_html)
        self.assertIn(">Fact type</th>", stats_html)
        self.assertNotIn(">Kind</th>", stats_html)

        # Verify all 8 mode buttons & dialogs exist in ALL_GAME_MODES order
        btn_positions = []
        for key, _name, _lvl, _perk, _icon in game_levels.ALL_GAME_MODES:
            btn_marker = f'data-testid="mode-summary-btn-{key}"'
            dlg_marker = f'data-testid="mode-summary-modal-{key}"'
            self.assertIn(btn_marker, stats_html)
            self.assertIn(dlg_marker, stats_html)
            btn_positions.append(stats_html.index(btn_marker))
        self.assertEqual(btn_positions, sorted(btn_positions))

        # fact-kind-accuracy is ONLY inside the Fact Check modal on Statistics (never inline on main body)
        inspector = _HtmlStructureInspector()
        inspector.feed(stats_html)
        self.assertEqual(inspector.fact_tables_outside_source_modal, 0)
        self.assertEqual(inspector.fact_tables_inside_source_modal, 1)
        self.assertEqual(inspector.buttons_with_gray_400, [])
        self.assertEqual(inspector.summary_interactive, [])
        self.assertFalse(inspector.open_retro_details)

        # Report and Profile also show "Fact type" (never "Kind")
        html = self.client.get(reverse("game_report")).content.decode()
        self.assertIn(">Fact type</th>", html)
        self.assertNotIn(">Kind</th>", html)
        viewer = get_user_model().objects.create_user("stats-fact-viewer", password="pw")
        self.client.force_login(viewer)
        prof_html = self.client.get(reverse("game_profile", args=[self.anna.pk])).content.decode()
        self.assertIn(">Fact type</th>", prof_html)
        self.assertNotIn(">Kind</th>", prof_html)
        self.client.force_login(self.anna)

        report_html = self.client.get(reverse("game_report")).content.decode()
        self.assertIn("Submitted for review", report_html)
        self.assertIn('data-testid="stats-submitted-for-review"', report_html)
        self.assertNotIn('<div class="card-label">Labelled</div>', report_html)
        self.assertNotIn('<div class="card-label">Labelled beetles</div>', report_html)

    def test_zero_prose_dashes_and_valid_button_contrast_in_new_assets(self):
        template_paths = [
            TEMPLATES_DIR / "beetles" / "includes" / "fact_kind_accuracy.html",
            TEMPLATES_DIR / "beetles" / "includes" / "game_mode_summaries.html",
            TEMPLATES_DIR / "beetles" / "includes" / "game_retroactive_summary.html",
            TEMPLATES_DIR / "beetles" / "includes" / "game_losses.html",
            TEMPLATES_DIR / "beetles" / "includes" / "game_losses_info_dialog.html",
            TEMPLATES_DIR / "beetles" / "game_leaderboard.html",
            TEMPLATES_DIR / "beetles" / "game_report.html",
        ]
        for path in template_paths:
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertEqual(_find_prose_dash_lines(text), [])
                collector = _VisibleTextCollector()
                collector.feed(text)
                visible = " ".join(collector.chunks)
                self.assertNotIn(" - ", visible)

        js_text = (STATIC_JS_DIR / "game_mode_modals.js").read_text(encoding="utf-8")
        self.assertEqual(_find_prose_dash_lines(js_text), [])
        self.assertNotIn(" - ", js_text)


class ModeSummariesAndTopEarnerTests(ScoringCase):
    """Verify mode_summaries() across all 8 game modes and top_earning_mode selection."""

    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.user, defaults={"granted_perks": ["all"]})
        self.client.force_login(self.user)

    def test_empty_player_returns_all_eight_modes_with_valid_urls(self):
        summary = game_mode_stats.mode_summaries(self.user)
        self.assertEqual([m["key"] for m in summary["modes"]], list(game_levels.ALL_GAME_MODE_KEYS))
        self.assertIsNone(summary["top_earning_mode"])
        self.assertEqual(summary["max_positive_points"], 0.0)
        self.assertEqual(summary["total_net_points"], 0)
        self.assertEqual(summary["points_ranked"], [])

        expected_urls = {
            "orient": reverse("orient_game"),
            "pair": reverse("game_play", args=["pair"]),
            "morph_locate": reverse("morph_locate_game"),
            "odd": reverse("game_play", args=["odd"]),
            "source": reverse("fact_game"),
            "select": reverse("game_play", args=["select"]),
            "morph_pair": reverse("morph_pair_game"),
            "classify": reverse("game_play", args=["classify"]),
        }
        for m in summary["modes"]:
            self.assertEqual(m["play_url"], expected_urls[m["key"]])
            self.assertEqual(m["played"], 0)
            self.assertIsNone(m["accuracy"])
            self.assertEqual(m["metric_label"], "Not played yet")
            self.assertTrue(m["unlocked"])

    def test_top_earning_mode_identifies_each_mode_family(self):
        # 1. Classic Naming leads (+30 pts under ScoringCase weight=1.0) + spans 2 months
        roi1 = self.roi(self.t_affinis)
        roi2 = self.roi(self.t_ferr)
        a1 = self.answer(self.user, roi1, AFFINIS)
        a2 = self.answer(self.user, roi2, FERR)
        old_month = timezone.now() - timedelta(days=45)
        GameAnswer.objects.filter(pk=a1.pk).update(answered_at=old_month)
        self.points(a1)
        self.points(a2)

        s1 = game_mode_stats.mode_summaries(self.user)
        self.assertEqual(s1["top_earning_mode"]["key"], "classify")
        self.assertEqual(s1["top_earning_mode"]["net_points"], 30)
        self.assertEqual(s1["top_earning_mode"]["bar_width_pct"], 100)
        self.assertEqual(s1["top_earning_mode"]["share_pct"], 100)
        self.assertTrue(any(b["label"] == "Species" for b in s1["top_earning_mode"]["bars"]))
        self.assertEqual(len(s1["top_earning_mode"]["monthly"]), 2)

        # Monthly table on Statistics & Report shows "Labelled beetles"
        stats_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn(">Labelled beetles</th>", stats_html)
        self.assertIn('data-testid="top-earning-mode"', stats_html)
        self.assertIn('data-testid="points-by-mode"', stats_html)
        self.assertIn("Most points:", stats_html)
        self.assertIn("Naming", stats_html)

        # 2. Orientation takes the lead (+80 pts)
        OrientGamePlayer.objects.update_or_create(player=self.user, defaults={"proven": True})
        for i in range(4):
            OrientGameAnswer.objects.create(
                player=self.user,
                beetle=self.roi(self.t_affinis),
                kind=OrientGameAnswer.Kind.CHECK,
                expected="dorsal",
                choice="dorsal" if i < 3 else "lateral",
                correct=i < 3,
                points=20.0,
                answered_at=timezone.now(),
            )
        s2 = game_mode_stats.mode_summaries(self.user)
        self.assertEqual(s2["top_earning_mode"]["key"], "orient")
        self.assertEqual(s2["top_earning_mode"]["net_points"], 80)
        self.assertAlmostEqual(s2["top_earning_mode"]["accuracy"], 0.75)
        orient_labels = [b["label"] for b in s2["top_earning_mode"]["bars"]]
        self.assertIn("Validated checks", orient_labels)
        self.assertIn("Dorsal", orient_labels)
        self.assertIn("Lateral", orient_labels)

        # 3. Morphology Map takes the lead (+120 pts)
        MorphGamePlayer.objects.update_or_create(player=self.user, defaults={"proven": True})
        for i in range(3):
            MorphGameAnswer.objects.create(
                player=self.user,
                question=f"q-loc-{i}",
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                subject="species:T-1",
                body_part="pronotum" if i < 2 else "elytra",
                beetle_id=str(roi1.id),
                pin_x=0.5,
                pin_y=0.5,
                pin_hit=True,
                pin_check=True,
                choice=MorphGameAnswer.Choice.MATCH,
                right=True,
                points_first=40.0,
                points=40.0,
                answered_at=timezone.now(),
            )
        MorphGameAnswer.objects.create(
            player=self.user,
            question="q-loc-nv",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            subject="species:T-1",
            body_part="frons",
            beetle_id=str(roi2.id),
            choice=MorphGameAnswer.Choice.NOT_VISIBLE,
            points_first=0.5,
            points=0.5,
            answered_at=timezone.now(),
        )
        s3 = game_mode_stats.mode_summaries(self.user)
        self.assertEqual(s3["top_earning_mode"]["key"], "morph_locate")
        self.assertEqual(s3["top_earning_mode"]["net_points"], 120)
        loc_labels = [b["label"] for b in s3["top_earning_mode"]["bars"]]
        self.assertIn("Validated pin checks", loc_labels)
        self.assertIn("Pronotum", loc_labels)
        self.assertIn("Marked not visible", loc_labels)

        # 4. Morphology Picker takes the lead (+160 pts)
        for i in range(4):
            MorphGameAnswer.objects.create(
                player=self.user,
                question=f"q-pair-{i}",
                format=MorphGameAnswer.Format.MATCH_BEETLE,
                subject="species:T-1",
                body_part="declivity",
                beetle_id=str(roi1.id),
                choice=MorphGameAnswer.Choice.MATCH if i < 3 else MorphGameAnswer.Choice.NOT_VISIBLE,
                right=True if i < 3 else None,
                points_first=40.0,
                points=40.0,
                answered_at=timezone.now(),
            )
        s4 = game_mode_stats.mode_summaries(self.user)
        self.assertEqual(s4["top_earning_mode"]["key"], "morph_pair")
        self.assertEqual(s4["top_earning_mode"]["net_points"], 160)
        pair_labels = [b["label"] for b in s4["top_earning_mode"]["bars"]]
        self.assertIn("Validated checks", pair_labels)
        self.assertIn("Matched traits", pair_labels)
        self.assertIn("Part not visible", pair_labels)

        # 5. Fact Check takes the lead (+225 pts)
        for i in range(5):
            FactGameAnswer.objects.create(
                player=self.user,
                question=f"fq-{i}",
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
                answered_at=timezone.now(),
            )
        s5 = game_mode_stats.mode_summaries(self.user)
        self.assertEqual(s5["top_earning_mode"]["key"], "source")
        self.assertEqual(s5["top_earning_mode"]["net_points"], 225)
        self.assertEqual(s5["top_earning_mode"]["bar_width_pct"], 100)
        src_labels = [b["label"] for b in s5["top_earning_mode"]["bars"]]
        self.assertIn("Reading checks", src_labels)
        self.assertTrue(s5["top_earning_mode"]["has_by_kind"])


class AllModeLossesTests(ScoringCase):
    """Verify all_mode_losses() across all 8 modes, worst_mode, window filtering, and UI rendering."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_classic_only_keeps_beetle_copy_and_backward_compatibility(self):
        ans = self.answer(self.user, self.roi(self.t_affinis), dict(AFFINIS, species="nope"))
        self.points(ans)

        losses = game_mode_stats.all_mode_losses(self.user, days=30)
        self.assertEqual(losses["answers"], 1)
        self.assertGreater(losses["lost"], 0)
        self.assertFalse(losses["has_non_beetle"])
        self.assertEqual(losses["worst_mode"]["key"], "classify")
        self.assertEqual(losses["ranks"][0]["rank"], "species")
        self.assertEqual(losses["by_mode"][0]["bar_width_pct"], 100)
        self.assertTrue(losses["by_mode"][0]["is_top"])
        self.assertEqual(losses["by_mode"][0]["share_pct"], 100)

        html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn('data-testid="losses-by-mode"', html)
        self.assertIn('data-testid="loss-mode-classify"', html)
        self.assertIn('bg-red-700" data-testid="loss-bar-classify"', html)
        self.assertIn("Points lost by game mode", html)
        self.assertIn('data-testid="losses-info-btn"', html)
        self.assertIn('data-testid="losses-info-dialog"', html)
        self.assertEqual(html.count('<dialog id="losses-info-dialog"'), 1)
        self.assertIn("How points can be lost", html)
        self.assertIn("Stopping before species also counts", html)
        self.assertIn("checked beetle", html)
        for removed in (
            'data-testid="losses-worst-mode"',
            "Most points lost in:",
            'data-testid="losses-items"',
            'data-testid="losses-odd"',
            'data-testid="losses-select"',
            ">Validated</th>",
            ">Wrong</th>",
        ):
            self.assertNotIn(removed, html)

    def test_all_eight_modes_losses_and_worst_mode_ranking(self):
        now = timezone.now()
        roi = self.roi(self.t_affinis)

        # Classic: stopped early on species (-8 pts)
        ans = self.answer(self.user, roi, dict(AFFINIS, species=""))
        self.points(ans)

        # Orientation: 2 wrong gold checks (-9 pts total)
        for _ in range(2):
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

        # Morphology Map: 1 missed pin check (-15 pts)
        MorphGameAnswer.objects.create(
            player=self.user,
            question="ml-loss-1",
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

        # Morphology Picker: 1 wrong grid (-20 pts)
        MorphGameAnswer.objects.create(
            player=self.user,
            question="mp-loss-1",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            subject="species:T-1",
            body_part="elytra",
            beetle_id=str(roi.id),
            choice=MorphGameAnswer.Choice.WRONG_OPT,
            right=False,
            points_first=-20.0,
            points=-20.0,
            answered_at=now,
        )

        # Fact Check: 1 failed check (-45 pts) + 1 older failed check (outside 30-day window)
        FactGameAnswer.objects.create(
            player=self.user,
            question="fc-loss-recent",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.MADE,
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id="src:1",
            choice=FactGameAnswer.Choice.YES,
            right=False,
            proof=False,
            points_first=-45.0,
            points=-45.0,
            answered_at=now,
        )
        old_fc = FactGameAnswer.objects.create(
            player=self.user,
            question="fc-loss-old",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.MADE,
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id="src:1",
            choice=FactGameAnswer.Choice.YES,
            right=False,
            proof=False,
            points_first=-45.0,
            points=-45.0,
            answered_at=now - timedelta(days=60),
        )
        FactGameAnswer.objects.filter(pk=old_fc.pk).update(
            answered_at=now - timedelta(days=60),
            created_at=now - timedelta(days=60),
        )

        losses_30 = game_mode_stats.all_mode_losses(self.user, days=30)
        self.assertTrue(losses_30["has_non_beetle"])
        self.assertEqual(losses_30["worst_mode"]["key"], "source")
        self.assertEqual(losses_30["worst_mode"]["lost"], 45)
        self.assertEqual(
            [m["key"] for m in losses_30["by_mode"]],
            ["source", "morph_pair", "morph_locate", "orient", "classify"],
        )
        self.assertEqual(losses_30["answers"], 6)
        self.assertEqual(losses_30["lost"], 45 + 20 + 15 + 9 + 8)
        self.assertIn("Fact Check", losses_30["tip"])
        by_mode_30 = {m["key"]: m for m in losses_30["by_mode"]}
        self.assertEqual(by_mode_30["source"]["bar_width_pct"], 100)
        self.assertTrue(by_mode_30["source"]["is_top"])
        self.assertEqual(by_mode_30["morph_pair"]["bar_width_pct"], round(100 * 20 / 45))
        self.assertFalse(by_mode_30["morph_pair"]["is_top"])
        self.assertEqual(by_mode_30["morph_locate"]["bar_width_pct"], round(100 * 15 / 45))
        self.assertEqual(by_mode_30["orient"]["bar_width_pct"], round(100 * 9 / 45))
        self.assertEqual(by_mode_30["classify"]["bar_width_pct"], round(100 * 8 / 45))

        # All-time includes the 60-day-old Fact Check loss too
        losses_all = game_mode_stats.all_mode_losses(self.user, days=None)
        self.assertEqual(losses_all["worst_mode"]["lost"], 90)
        self.assertEqual(losses_all["answers"], 7)

        # Rendered Statistics & Report show clean red horizontal bar plot, borderless (i) info modal, and "checked item"
        for url in (reverse("game_leaderboard"), reverse("game_report")):
            html = self.client.get(url).content.decode()
            self.assertIn('data-testid="losses-by-mode"', html)
            self.assertIn("Points lost by game mode", html)
            self.assertIn("checked item", html)
            for key in ("source", "morph_pair", "morph_locate", "orient", "classify"):
                self.assertIn(f'data-testid="loss-mode-{key}"', html)
                self.assertIn(f'data-testid="loss-bar-{key}"', html)
            self.assertIn('bg-red-700" data-testid="loss-bar-source"', html)
            self.assertIn('bg-red-500" data-testid="loss-bar-morph_pair"', html)
            self.assertIn('data-testid="losses-info-btn"', html)
            self.assertIn('data-testid="losses-info-dialog"', html)
            self.assertEqual(html.count('<dialog id="losses-info-dialog"'), 1)
            for info_term in (
                "How points can be lost",
                "Stopping before species",
                "Similarity",
                "Odd One Out",
                "Find Them All",
                "Aspect",
                "Morphology Map",
                "Morphology Picker",
                "Fact Check",
                "Skipping",
            ):
                self.assertIn(info_term, html)
            for removed in (
                'data-testid="losses-worst-mode"',
                "Most points lost in:",
                'data-testid="losses-items"',
                'data-testid="losses-odd"',
                'data-testid="losses-select"',
                ">Validated</th>",
                ">Wrong</th>",
                "You often stopped before",
            ):
                self.assertNotIn(removed, html)


class RetroactiveSummaryTests(ScoringCase):
    """Verify retroactive_summary() aggregates all 4 validation sources and renders cleanly."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_empty_retroactive_summary_and_ui_placeholder(self):
        retro = game_mode_stats.retroactive_summary(self.user)
        self.assertEqual(retro["total_items"], 0)
        self.assertEqual(retro["total_points"], 0)
        self.assertEqual([s["key"] for s in retro["sources"]], ["beetles", "orient", "morph", "facts"])

        stats_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn('data-testid="stats-retroactive"', stats_html)
        self.assertIn("No retroactive points yet", stats_html)

    def test_retroactive_aggregates_all_four_validation_sources(self):
        now = timezone.now()

        # 1. Validated beetle IDs (RetroCredit: +15 on affinis, -5 on ferrugineus -> net +10, 2 validated)
        r1 = self.roi(self.t_affinis, validated=True)
        r2 = self.roi(self.t_ferr, validated=True)
        ga1 = self.answer(self.user, r1, AFFINIS, check=False)
        ga2 = self.answer(self.user, r2, AFFINIS, check=False)
        RetroCredit.objects.create(
            answer=ga1,
            player=self.user,
            points_before=0.0,
            points_after=15.0,
            validated_name="Xyleborus affinis",
            validated_at=now,
        )
        RetroCredit.objects.create(
            answer=ga2,
            player=self.user,
            points_before=5.0,
            points_after=0.0,
            validated_name="Xyleborus ferrugineus",
            validated_at=now,
        )

        # 2. Validated orientations: 2 OPEN votes settled in agreement (2.5 pts each vs 1.0 open_vote -> +3 pts)
        for _ in range(2):
            OrientGameAnswer.objects.create(
                player=self.user,
                beetle=self.roi(self.t_affinis),
                kind=OrientGameAnswer.Kind.OPEN,
                choice="dorsal",
                correct=True,
                points=2.5,
                answered_at=now,
            )
        # Unsettled open vote (1.0 pts) must NOT count as retroactive
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_ferr),
            kind=OrientGameAnswer.Kind.OPEN,
            choice="dorsal",
            correct=None,
            points=1.0,
            answered_at=now,
        )

        # 3. Validated morphology pins: points > points_first (+6 pts)
        MorphGameAnswer.objects.create(
            player=self.user,
            question="retro-morph-1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            subject="species:T-1",
            body_part="pronotum",
            beetle_id=str(r1.id),
            pin_x=0.5,
            pin_y=0.5,
            pin_hit=True,
            choice=MorphGameAnswer.Choice.MATCH,
            points_first=3.0,
            points=9.0,
            answered_at=now,
        )

        # 4. Validated facts: points > points_first (+15 pts)
        FactGameAnswer.objects.create(
            player=self.user,
            question="retro-fact-1",
            round=1,
            source_shown=True,
            kind=FactGameAnswer.Kind.REAL,
            subject="species:T-1",
            section="hosts",
            predicate="has_host",
            source_id="src:1",
            choice=FactGameAnswer.Choice.YES,
            right=True,
            settled=FactGameAnswer.Settled.EDITOR,
            points_first=45.0,
            points=60.0,
            answered_at=now,
        )

        retro = game_mode_stats.retroactive_summary(self.user)
        by_key = {s["key"]: s for s in retro["sources"]}
        self.assertEqual((by_key["beetles"]["count"], by_key["beetles"]["points"]), (2, 10))
        self.assertEqual((by_key["orient"]["count"], by_key["orient"]["points"]), (2, 3))
        self.assertEqual((by_key["morph"]["count"], by_key["morph"]["points"]), (1, 6))
        self.assertEqual((by_key["facts"]["count"], by_key["facts"]["points"]), (1, 15))
        self.assertEqual(retro["total_items"], 6)
        self.assertEqual(retro["total_points"], 34)
        self.assertEqual(len(retro["recent_beetles"]), 2)
        # Share and bar-width percentages for the green horizontal validation bar plot
        self.assertEqual(by_key["facts"]["share_pct"], round(100 * 15 / 34))
        self.assertEqual(by_key["facts"]["bar_width_pct"], 100)
        self.assertTrue(by_key["facts"]["is_top"])
        self.assertEqual(by_key["beetles"]["share_pct"], round(100 * 10 / 34))
        self.assertEqual(by_key["beetles"]["bar_width_pct"], round(100 * 10 / 15))
        self.assertFalse(by_key["beetles"]["is_top"])
        self.assertEqual(by_key["morph"]["share_pct"], round(100 * 6 / 34))
        self.assertEqual(by_key["orient"]["share_pct"], round(100 * 3 / 34))

        stats_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn('data-testid="stats-retroactive"', stats_html)
        self.assertIn('data-testid="retro-points-chart"', stats_html)
        self.assertIn('data-testid="retro-badge"', stats_html)
        self.assertIn("+<span class=\"digit-group\">34</span> pts", stats_html)
        self.assertIn("6</span> validated", stats_html)
        for key in ("beetles", "orient", "morph", "facts"):
            self.assertIn(f'data-testid="retro-source-{key}"', stats_html)
            self.assertIn(f'data-testid="retro-bar-{key}"', stats_html)
        self.assertIn('bg-green-700" data-testid="retro-bar-facts"', stats_html)
        self.assertIn('bg-green-500" data-testid="retro-bar-beetles"', stats_html)
        self.assertNotIn("monthly trend", stats_html)
        self.assertIn("<em>Xyleborus affinis</em>", stats_html)

        # Staff viewing another player's report sees expanded retroactive section and hides Play buttons in modals
        self.client.force_login(self.staff)
        staff_report = self.client.get(reverse("game_player_report", args=[self.user.id])).content.decode()
        self.assertIn('data-testid="stats-retroactive"', staff_report)
        self.assertIn("Validated morphology pins", staff_report)
        self.assertNotIn('data-testid="mode-modal-play-orient"', staff_report)


class CrossPrTiltedAndPinReviewStatsTests(ScoringCase):
    """Verify #809 Tilted multi-angle orientation & #810 Morphology Map pin_review integrate with stats & losses."""

    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.user, defaults={"granted_perks": ["all"]})
        self.client.force_login(self.user)

    def test_tilted_compound_labels_partial_credit_and_pin_review_in_stats_and_losses(self):
        now = timezone.now()
        since = now - timedelta(minutes=5)
        roi = self.roi(self.t_affinis)

        # Partial credit Tilted answer (0 < overlap < 0.5 -> correct=None, positive points): MUST NOT count as loss
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal+lateral+posterior",
            choice="dorsal",
            correct=None,
            points=0.67,
            answered_at=now,
        )
        # Exact compound Tilted answer: MUST appear in Orientation mode breakdown bars with human label
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_ferr),
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal+lateral",
            choice="dorsal+lateral",
            correct=True,
            points=2.0,
            answered_at=now,
        )
        # Wrong compound Tilted check: MUST format both labels cleanly in session loss items
        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=self.roi(self.t_affinis),
            kind=OrientGameAnswer.Kind.CHECK,
            expected="ventral",
            choice="dorsal+lateral",
            correct=False,
            points=-4.5,
            answered_at=now,
        )
        # Morphology Map pin_review miss: MUST appear under Morphology Map in summaries & session losses
        MorphGameAnswer.objects.create(
            player=self.user,
            question="pr-810-miss",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject="species:T-1",
            body_part="pronotum",
            beetle_id=str(roi.id),
            shown={"mode": "pin_review", "body_part_display": "pronotum", "chosen_slot": 1},
            pin_x=0.2,
            pin_y=0.2,
            pin_check=True,
            pin_hit=False,
            choice=MorphGameAnswer.Choice.MATCH,
            right=False,
            points_first=-5.0,
            points=-5.0,
            answered_at=now,
        )

        summaries = game_mode_stats.mode_summaries(self.user)
        by_key = {m["key"]: m for m in summaries["modes"]}
        orient_bar_labels = [b["label"] for b in by_key["orient"]["bars"]]
        self.assertIn("Tilted: Dorsal + Lateral", orient_bar_labels)
        self.assertEqual(by_key["morph_locate"]["played"], 1)
        self.assertEqual(by_key["morph_locate"]["points_lost"], 5)

        losses = game_mode_stats.all_mode_losses(self.user, since=since, include_items=True)
        loss_by_mode = {m["key"]: m for m in losses["by_mode"]}
        self.assertEqual(loss_by_mode["orient"]["wrong"], 1)
        self.assertEqual(loss_by_mode["orient"]["lost"], 4.5)
        self.assertEqual(loss_by_mode["morph_locate"]["wrong"], 1)
        self.assertEqual(loss_by_mode["morph_locate"]["lost"], 5)

        orient_items = [it for it in losses["items"] if it["mode"] == "orient"]
        self.assertEqual(len(orient_items), 1)
        self.assertIn("You said Tilted: Dorsal + Lateral", orient_items[0]["detail"])
        self.assertIn("Validated: Ventral", orient_items[0]["detail"])

        morph_items = [it for it in losses["items"] if it["mode"] == "morph_locate"]
        self.assertEqual(len(morph_items), 1)
        self.assertEqual(morph_items[0]["detail"], "Pronotum: picked point missed target area")


class LeaderboardDropdownAndHeadlineCardsTests(ScoringCase):
    """Verify collapsible top Leaderboard dropdown, removed Full report link, Difficulty level, and Submitted for review."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def _details_open_tag(self, html):
        body = html[html.index('<div id="game-board"'):]
        idx = body.index('data-testid="stats-leaderboard-details"')
        start = body.rindex("<details", 0, idx)
        return body[start:body.index(">", idx) + 1]

    def test_leaderboard_dropdown_at_top_closed_by_default_and_auto_opens_on_query_params(self):
        res = self.client.get(reverse("game_leaderboard"))
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.context["leaderboard_open"])
        html = res.content.decode()
        body = html[html.index('<div id="game-board"'):]

        # Positioned at the top of Statistics (after page title, before Your performance / plots)
        self.assertLess(body.index('<h1 class="page-title">Statistics</h1>'), body.index('data-testid="stats-leaderboard-details"'))
        self.assertLess(body.index('data-testid="stats-leaderboard-details"'), body.index('data-testid="stats-personal"'))
        self.assertLess(body.index('data-testid="board-table"'), body.index('data-testid="stats-personal"'))

        # Closed by default; no class="group" on outer <details> so inner row chevrons stay independent
        opening = self._details_open_tag(html)
        self.assertNotIn(" open", opening)
        self.assertIn('id="board"', opening)
        self.assertNotIn('class="group', opening)
        self.assertIn("lb-chevron", html)

        # Unrelated query parameter keeps it closed
        res_other = self.client.get(reverse("game_leaderboard"), {"utm": "1"})
        self.assertFalse(res_other.context["leaderboard_open"])
        self.assertNotIn(" open", self._details_open_tag(res_other.content.decode()))

        # Each leaderboard query parameter auto-opens the dropdown
        for params in (
            {"q": "ann"},
            {"q": ""},
            {"tab": "reading"},
            {"period": "all"},
            {"sort": "identification"},
            {"rank": "genus"},
            {"branch": "Xyleborus"},
        ):
            with self.subTest(params=params):
                qres = self.client.get(reverse("game_leaderboard"), params)
                self.assertEqual(qres.status_code, 200)
                self.assertTrue(qres.context["leaderboard_open"])
                self.assertIn(" open", self._details_open_tag(qres.content.decode()))

    def test_board_pin_me_guards_collapsed_details_and_listens_to_toggle(self):
        lb = (TEMPLATES_DIR / "beetles" / "game_leaderboard.html").read_text(encoding="utf-8")
        self.assertIn('const boardDetails = document.querySelector(\'[data-testid="stats-leaderboard-details"]\');', lb)
        self.assertIn("if (boardDetails && !boardDetails.open)", lb)
        self.assertIn("br.height > 0 && br.top < vh - 64 && br.bottom > 64", lb)
        self.assertIn('boardDetails.addEventListener("toggle", updatePin)', lb)

    def test_full_report_link_removed_from_statistics_while_report_route_remains_intact(self):
        stats_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertNotIn("Full report", stats_html)
        self.assertNotIn(f'href="{reverse("game_report")}"', stats_html)

        report_res = self.client.get(reverse("game_report"))
        self.assertEqual(report_res.status_code, 200)
        self.assertIn("My performance", report_res.content.decode())

    def test_difficulty_level_renames_challenge_across_statistics_and_report(self):
        stats_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn('data-testid="stats-difficulty-level"', stats_html)
        self.assertIn('<div class="card-label">Difficulty level</div>', stats_html)
        self.assertIn(" / 100", stats_html)
        self.assertIn("15 to 90 out of 100", stats_html)
        self.assertNotIn('<div class="card-label">Challenge</div>', stats_html)

        report_html = self.client.get(reverse("game_report")).content.decode()
        self.assertIn(">Difficulty level</h2>", report_html)
        self.assertIn('aria-label="Difficulty level"', report_html)
        self.assertNotIn("Challenge level", report_html)

    def test_submitted_for_review_counts_only_open_non_test_answers_across_all_eight_modes(self):
        # Empty player starts at 0 with 4 fast indexed COUNT(*) queries
        with self.assertNumQueries(4):
            empty = game_mode_stats.submitted_for_review_counts(self.user)
        self.assertEqual(empty, {"beetles": 0, "aspects": 0, "morphology": 0, "facts": 0, "total": 0})

        now = timezone.now()
        other = self.player("other_submitter")
        roi_open = self.roi(self.t_affinis, validated=False)
        roi_val = self.roi(self.t_ferr, validated=True)

        # 1. Classic 4 modes: 5 counted (open classify, pair, odd, select, and open classify validated_later)
        for mode in ("classify", "pair", "odd", "select"):
            rnd = GameRound.objects.create(player=self.user, mode=mode, items=[])
            GameAnswer.objects.create(round=rnd, player=self.user, mode=mode, index=0, roi=roi_open, is_check=False, skipped=False)
        rnd_later = GameRound.objects.create(player=self.user, mode="classify", items=[])
        GameAnswer.objects.create(
            round=rnd_later, player=self.user, mode="classify", index=0, roi=roi_val,
            is_check=False, validated_later=True, skipped=False,
        )
        # Excluded classic: check answer, skipped open answer, another player's open answer
        rnd_excl = GameRound.objects.create(player=self.user, mode="classify", items=[])
        GameAnswer.objects.create(round=rnd_excl, player=self.user, mode="classify", index=0, roi=roi_val, is_check=True, skipped=False)
        GameAnswer.objects.create(round=rnd_excl, player=self.user, mode="classify", index=1, roi=roi_open, is_check=False, skipped=True)
        rnd_other = GameRound.objects.create(player=other, mode="classify", items=[])
        GameAnswer.objects.create(round=rnd_other, player=other, mode="classify", index=0, roi=roi_open, is_check=False, skipped=False)

        # 2. Aspect (orient): 3 counted (OPEN with judged choices including tilted & unclear)
        for choice in ("dorsal", "dorsal+lateral", "unclear"):
            OrientGameAnswer.objects.create(
                player=self.user, beetle=self.roi(self.t_affinis, validated=False),
                kind=OrientGameAnswer.Kind.OPEN, choice=choice, answered_at=now,
            )
        # Excluded aspects: CHECK, SETTLED, skipped OPEN, pending OPEN
        OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi(self.t_ferr),
            kind=OrientGameAnswer.Kind.CHECK, expected="dorsal", choice="dorsal", correct=True, answered_at=now,
        )
        OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi(self.t_ferr),
            kind=OrientGameAnswer.Kind.SETTLED, expected="lateral", choice="lateral", correct=True, answered_at=now,
        )
        OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi(self.t_affinis, validated=False),
            kind=OrientGameAnswer.Kind.OPEN, choice="skip", answered_at=now,
        )
        OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi(self.t_affinis, validated=False),
            kind=OrientGameAnswer.Kind.OPEN, choice="",
        )

        # 3. Morphology (Morphology Map + Morphology Picker): 7 counted
        morph_included = [
            # Open pin (REAL fact)
            dict(question="m-in-1", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={"mode": "pin"}, choice=MorphGameAnswer.Choice.MATCH),
            # Open pin on unsettled photo (SETTLED fact)
            dict(question="m-in-2", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.SETTLED,
                 pin_check=False, shown={"mode": "pin"}, choice=MorphGameAnswer.Choice.MATCH),
            # Open pin_review on unsettled photo (SURE fact)
            dict(question="m-in-3", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.SURE,
                 pin_check=False, shown={"mode": "pin_review"}, choice=MorphGameAnswer.Choice.MATCH),
            # Open MCQ (REAL fact)
            dict(question="m-in-4", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={"mode": "mcq"}, choice=MorphGameAnswer.Choice.MATCH),
            # Legacy/minimal shown={} with SETTLED fact & pin_check=False (must not drop under SQL NULL logic)
            dict(question="m-in-5", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.SETTLED,
                 pin_check=False, shown={}, choice=MorphGameAnswer.Choice.NOT_VISIBLE),
            # Open Morphology Picker (MATCH_BEETLE, REAL)
            dict(question="m-in-6", format=MorphGameAnswer.Format.MATCH_BEETLE, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={}, choice=MorphGameAnswer.Choice.MATCH),
            dict(question="m-in-7", format=MorphGameAnswer.Format.MATCH_BEETLE, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={}, choice=MorphGameAnswer.Choice.NOT_VISIBLE),
        ]
        morph_excluded = [
            # Settled pin check
            dict(question="m-ex-1", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=True, shown={"mode": "pin"}, choice=MorphGameAnswer.Choice.MATCH),
            # Settled pin_review check
            dict(question="m-ex-2", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.SETTLED,
                 pin_check=True, shown={"mode": "pin_review"}, choice=MorphGameAnswer.Choice.MATCH),
            # Settled MCQ check
            dict(question="m-ex-3", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.SETTLED,
                 pin_check=False, shown={"mode": "mcq"}, choice=MorphGameAnswer.Choice.MATCH),
            # High-confidence MCQ check
            dict(question="m-ex-4", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.SURE,
                 pin_check=False, shown={"mode": "mcq"}, choice=MorphGameAnswer.Choice.MATCH),
            # Skipped & pending open pin
            dict(question="m-ex-5", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={"mode": "pin"}, choice=MorphGameAnswer.Choice.SKIP),
            dict(question="m-ex-6", format=MorphGameAnswer.Format.CHECK_PHOTO, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={"mode": "pin"}, choice=""),
            # Morphology Picker checks, skips, pending
            dict(question="m-ex-7", format=MorphGameAnswer.Format.MATCH_BEETLE, kind=MorphGameAnswer.Kind.SETTLED,
                 pin_check=False, shown={}, choice=MorphGameAnswer.Choice.MATCH),
            dict(question="m-ex-8", format=MorphGameAnswer.Format.MATCH_BEETLE, kind=MorphGameAnswer.Kind.SURE,
                 pin_check=False, shown={}, choice=MorphGameAnswer.Choice.MATCH),
            dict(question="m-ex-9", format=MorphGameAnswer.Format.MATCH_BEETLE, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={}, choice=MorphGameAnswer.Choice.SKIP),
            dict(question="m-ex-10", format=MorphGameAnswer.Format.MATCH_BEETLE, kind=MorphGameAnswer.Kind.REAL,
                 pin_check=False, shown={}, choice=""),
        ]
        for spec in (*morph_included, *morph_excluded):
            MorphGameAnswer.objects.create(
                player=self.user,
                subject="species:T-1",
                body_part="pronotum",
                beetle_id=str(roi_open.id),
                answered_at=now if spec["choice"] else None,
                **spec,
            )

        # 4. Fact Check: 3 counted (REAL, source_shown=True, judged choice)
        for i, choice in enumerate((FactGameAnswer.Choice.YES, FactGameAnswer.Choice.NO, FactGameAnswer.Choice.ABSENT)):
            FactGameAnswer.objects.create(
                player=self.user, question=f"f-in-{i}", round=1, source_shown=True,
                kind=FactGameAnswer.Kind.REAL, subject="species:T-1", section="hosts",
                predicate="has_host", source_id="src:1", choice=choice, answered_at=now,
            )
        # Excluded facts: MADE/SETTLED/SURE checks, memory recall (source_shown=False), SKIP, NO_ACCESS, pending
        fact_excluded = [
            dict(question="f-ex-1", round=1, source_shown=True, kind=FactGameAnswer.Kind.MADE, choice=FactGameAnswer.Choice.NO),
            dict(question="f-ex-2", round=1, source_shown=True, kind=FactGameAnswer.Kind.SETTLED, choice=FactGameAnswer.Choice.YES),
            dict(question="f-ex-3", round=1, source_shown=True, kind=FactGameAnswer.Kind.SURE, choice=FactGameAnswer.Choice.YES),
            dict(question="f-ex-4", round=2, source_shown=False, kind=FactGameAnswer.Kind.REAL, choice=FactGameAnswer.Choice.YES),
            dict(question="f-ex-5", round=1, source_shown=True, kind=FactGameAnswer.Kind.REAL, choice=FactGameAnswer.Choice.SKIP),
            dict(question="f-ex-6", round=1, source_shown=True, kind=FactGameAnswer.Kind.REAL, choice=FactGameAnswer.Choice.NO_ACCESS),
            dict(question="f-ex-7", round=1, source_shown=True, kind=FactGameAnswer.Kind.REAL, choice=""),
        ]
        for spec in fact_excluded:
            FactGameAnswer.objects.create(
                player=self.user, subject="species:T-1", section="hosts",
                predicate="has_host", source_id="src:1",
                answered_at=now if spec["choice"] else None,
                **spec,
            )

        with self.assertNumQueries(4):
            counts = game_mode_stats.submitted_for_review_counts(self.user)
        self.assertEqual(counts, {"beetles": 5, "aspects": 3, "morphology": 7, "facts": 3, "total": 18})

        # Verify rendered headline card + breakdown tooltip on both Statistics and Report
        for url in (reverse("game_leaderboard"), reverse("game_report")):
            with self.subTest(url=url):
                html = self.client.get(url).content.decode()
                start = html.index('data-testid="stats-submitted-for-review"')
                card = html[start:html.index('<div class="card-label">Accuracy</div>', start)]
                self.assertIn("Submitted for review", card)
                self.assertIn(">18<", card)
                self.assertIn("5 beetles, 3 aspects, 7 morphology, 3 facts", card)
