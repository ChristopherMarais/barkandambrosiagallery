"""
Regression tests for PR C (Beetle Detective UX, performance, and anti-farming / consensus fixes).
"""
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    game,
    game_board,
    game_checked,
    game_feedback,
    game_levels,
    game_rewards,
    game_scoring,
    game_trust,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader
from beetlesgallery.beetles_app.models import (
    Beetles,
    GameAnswer,
    GameReport,
    GameRound,
    PlayerScore,
    PlayerSkill,
    RetroCredit,
)
from beetlesgallery.beetles_app.test_game import AFFINIS, GameCase

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
JS_DIR = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js"


class TemplateAndUXTests(SimpleTestCase):
    def test_lighting_perk_renamed_and_no_stale_play_strings(self):
        self.assertEqual(game_levels.PERKS[game_levels.LIGHT][0], "Lighting")
        tour_js = (JS_DIR / "game_tour.js").read_text(encoding="utf-8")
        self.assertIn('el: "progress-btn"', tour_js)
        self.assertNotIn('el: "level-chip"', tour_js)

        how_html = (TEMPLATES / "game_how.html").read_text(encoding="utf-8")
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        scoring_html = (TEMPLATES / "game_scoring.html").read_text(encoding="utf-8")
        review_html = (TEMPLATES / "game_round_review.html").read_text(encoding="utf-8")
        lb_html = (TEMPLATES / "game_leaderboard.html").read_text(encoding="utf-8")
        report_html = (TEMPLATES / "game_report.html").read_text(encoding="utf-8")
        settings_html = (TEMPLATES / "game_settings.html").read_text(encoding="utf-8")

        for stale in ("named under the photos", "named below the photos", "named below, then Submit", "There are two kinds"):
            self.assertNotIn(stale, how_html)
            self.assertNotIn(stale, play_html)
        self.assertNotIn("request.user.is_superuser", how_html)
        self.assertIn("areas.game_admin", how_html)

        # Sticky headers clear the mobile nav bar
        for html in (how_html, scoring_html, review_html):
            self.assertIn("sticky top-14 lg:top-0", html)
            self.assertNotIn('class="sticky top-0', html)

        # Pinned leaderboard "· you" bar clears desktop sidebar
        self.assertIn("lg:left-20", lb_html)

        # Em-dashes instead of bare hyphens in leaderboard / report empty cells
        self.assertNotIn("> - <", lb_html)
        self.assertNotIn(">-<", report_html)
        self.assertIn("&mdash;", lb_html)
        self.assertIn("&mdash;", report_html)

        # Tool links gated on areas.boxes; Flag button on round review gated on areas.game_flag
        self.assertIn("areas.boxes", settings_html)
        self.assertIn("areas.game_flag", review_html)

        # showReview respects sharp_on_zoom and lean() when prefetching next crops
        self.assertIn("!it.sharp_on_zoom && !lean()", play_html)

        # First-load input race guarded before images finish loading
        self.assertIn('let phase = "next";', play_html)
        self.assertIn('let busy = true;', play_html)

    def test_top_level_tabs_drop_redundant_back_links_and_child_links_back_to_history(self):
        for name in ("game_leaderboard.html", "game_unlocks.html", "game_expertise.html",
                     "game_history.html", "game_settings.html", "game_round_review.html"):
            html = (TEMPLATES / name).read_text(encoding="utf-8")
            self.assertNotIn("fi-rr-arrow-left", html, f"Redundant back arrow left in {name}")
            self.assertNotIn("back_link.html", html, f"Redundant back_link.html left in {name}")


class GameHomeAndUnlocksTests(GameCase):
    def test_unseen_curator_reviews_promoted_above_tabs_and_stats_tab_renamed(self):
        roi = self.roi(self.t_affinis)
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        ans = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=0, roi=roi,
            is_check=False, validated_later=True, genus="Xyleborus", species="affinis",
            correct_genus=True, correct_species=True,
        )
        RetroCredit.objects.create(
            player=self.user, answer=ans, points_before=0.0, points_after=12.0, validated_name="Xyleborus affinis",
        )

        self.client.force_login(self.user)
        page = self.client.get(reverse("game_home")).content.decode()
        self.assertNotIn('data-testid="game-home-tabs"', page)
        self.assertIn('data-testid="checked-recap"', page)
        self.assertLess(page.index('data-testid="checked-recap"'), page.index('data-testid="home-games"'))

    def test_unlocks_copy_clarifies_points_vs_accuracy_and_checks(self):
        # Level 2 -> 3 requires points, 50% accuracy, and 10+ checks
        lvl3_pts, lvl3_acc, _, _ = game_levels.LEVELS[2]
        lvl3_checks = game_levels.min_checks_for_level(3)
        PlayerScore.objects.create(
            player=self.user, score=lvl3_pts - 25, rating=0.45, accuracy=lvl3_acc + 0.1, judged=lvl3_checks + 2,
        )
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_unlocks")).content.decode()
        start = page.index('data-testid="level-next"')
        line = page[start:page.index("</p>", start)]
        self.assertIn("pts to go", line)
        self.assertNotIn("accuracy needed", line)
        self.assertNotIn("more check", line)
        self.assertIn("60%</strong> accuracy", page)   # displays raw accuracy, NOT shrunken Wilson rating (45%)
        self.assertNotIn("reliability", page.lower())

        # When accuracy is short, clearly explain accuracy needed
        PlayerScore.objects.filter(player=self.user).update(accuracy=0.2, judged=lvl3_checks + 2)
        page2 = self.client.get(reverse("game_unlocks")).content.decode()
        start2 = page2.index('data-testid="level-next"')
        line2 = page2[start2:page2.index("</p>", start2)]
        self.assertIn("50% accuracy needed", line2)

        # When accuracy is high (2/2 = 100%) but checks are short, clearly explain remaining checks needed
        from django.utils.html import strip_tags

        PlayerScore.objects.filter(player=self.user).update(score=lvl3_pts + 50, accuracy=1.0, judged=2)
        page3 = self.client.get(reverse("game_unlocks")).content.decode()
        start3 = page3.index('data-testid="level-next"')
        line3 = strip_tags(page3[start3:page3.index("</p>", start3)])
        self.assertIn(f"{lvl3_checks - 2} more checks needed", line3)
        self.assertNotIn("accuracy needed", line3)

    def test_rescore_requires_game_admin_not_just_game_play(self):
        self.client.force_login(self.user)
        res = self.client.post(reverse("game_scoring_rescore"))
        self.assertEqual(res.status_code, 404)   # GAME_ADMIN hides admin endpoints from regular players
        self.client.force_login(self.superuser)
        res_admin = self.client.post(reverse("game_scoring_rescore"))
        self.assertEqual(res_admin.status_code, 302)


class ImageOnlyRanksAndRecapTests(GameCase):
    @override_settings(GAME_RANK_UNLOCK_ANSWERS=game_levels.RANK_STEPS)
    def test_fact_game_score_does_not_unlock_image_rank_ladder(self):
        # High unified score + high Check-the-Source reliability, but 0 image reliability -> image_level stays at 2 (< 3)
        PlayerScore.objects.create(player=self.user, score=5000.0, rating=0.0)
        FactGameReader.objects.create(
            player=self.user, points=5000.0, answers=50, checks=50, checks_right=50, proven=True,
        )
        prog = game_rewards.progress(self.user)
        self.assertGreaterEqual(prog["level"], game_levels.RANKS_ALL_FROM_LEVEL)   # unified level advances
        # Image-only rank unlock must stay at subfamily (not jump to species via fact_game reliability)
        self.assertEqual(prog["rank"], "subfamily")

    def test_recap_excludes_partial_naming_and_zero_validated_grids(self):
        now = timezone.now()
        since = now - timedelta(minutes=10)
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        roi = self.roi(self.t_affinis)
        # Partial Naming stop: answered subfamily only when ref has species
        GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=0, roi=roi, is_check=True,
            subfamily="Scolytinae", genus="", species="",
            ref_subfamily="Scolytinae", ref_tribe="Xyleborini", ref_genus="Xyleborus", ref_species="affinis",
            correct_subfamily=True,
        )
        # 0-validated grid: is_check=True but all correct_* are None
        GameAnswer.objects.create(
            round=rnd, player=self.user, mode="select", index=1, roi=roi, is_check=True,
            picks=[0], tiles=[str(roi.id)], grid_rank="species",
        )
        # Complete Naming right
        GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=2, roi=roi, is_check=True,
            subfamily="Scolytinae", tribe="Xyleborini", genus="Xyleborus", species="affinis",
            ref_subfamily="Scolytinae", ref_tribe="Xyleborini", ref_genus="Xyleborus", ref_species="affinis",
            correct_subfamily=True, correct_tribe=True, correct_genus=True, correct_species=True,
        )
        summary = game_rewards.recap(self.user, since)
        self.assertEqual(summary["scored"], 2)   # 0-validated grid excluded from scored
        self.assertEqual(summary["right"], 1)    # partial Naming stop excluded from right


class PerformanceAndBoardTests(GameCase):
    def test_game_history_sessions_tab_does_not_load_checked_items_list(self):
        self.client.force_login(self.user)
        with mock.patch.object(game_checked, "items", wraps=game_checked.items) as items_fn:
            res = self.client.get(reverse("game_history"))
            self.assertEqual(res.status_code, 200)
            items_fn.assert_not_called()

    def test_game_answer_does_not_recompute_progress_three_times(self):
        roi = self.roi(self.t_affinis)
        rnd = GameRound.objects.create(
            player=self.user, mode="classify",
            items=[{"a": str(roi.id), "b": None, "check": True, "mode": "classify"}],
        )
        self.client.force_login(self.user)
        with mock.patch.object(game_rewards, "progress", wraps=game_rewards.progress) as prog_fn:
            res = self.post("game_answer", dict(AFFINIS, index=0), rnd.id)
            self.assertEqual(res.status_code, 200)
            # Called once before scoring and once after scoring (reused for play_events + chip + late_level_events)
            self.assertLessEqual(prog_fn.call_count, 2)

    @override_settings(GAME_BOARD_CACHE_SECONDS=60)
    def test_board_caches_in_redis_and_invalidates_on_forget(self):
        cache.clear()
        PlayerScore.objects.create(player=self.user, score=120.0, rating=0.8, accuracy=0.9, judged=15, viewed=15)
        first = game_board.board(period="all", sort="score")
        self.assertEqual(len(first), 1)
        # Mutate returned dict (as views do) and confirm cached copy is protected
        first[0]["headline_accuracy"] = 0.5
        with CaptureQueriesContext(connection) as ctx:
            second = game_board.board(period="all", sort="score")
        self.assertEqual(len(ctx), 0)
        self.assertNotIn("headline_accuracy", second[0])

        # Updating DB + forget_board_cache refreshes the board
        PlayerScore.objects.filter(player=self.user).update(score=500.0)
        game_board.forget_board_cache()
        third = game_board.board(period="all", sort="score")
        self.assertEqual(third[0]["score"], 500)

    def test_reading_board_batches_by_kind_and_uses_accuracy_and_checks(self):
        User = get_user_model()
        users = [self.user, self.staff, self.superuser]
        for i in range(4):
            users.append(User.objects.create_user(username=f"reader{i}", password="pw"))
        now = timezone.now()
        # 12/20 has 60% accuracy across 20 checks -> hits Level 3 (150 pts, 50% acc, 10+ checks)
        for idx, u in enumerate(users):
            PlayerScore.objects.create(player=u, score=200.0, rating=0.0, accuracy=None, judged=0)
            FactGameReader.objects.create(
                player=u, points=200.0, answers=20, checks=20, checks_right=12, proven=True,
            )
            FactGameAnswer.objects.create(
                player=u, question=f"q-{idx}", section="hosts", predicate="host",
                subject="species:1", source_id="src:1", choice=FactGameAnswer.Choice.YES,
                source_shown=True, proof=True, answered_at=now,
            )
        with CaptureQueriesContext(connection) as ctx:
            rows = game_board.reading_board(period="all", sort="score")
        self.assertEqual(len(rows), len(users))
        fact_ans_queries = sum('fact_game_answer' in q["sql"].lower() for q in ctx.captured_queries)
        # Batched query: constant O(1) queries regardless of user count (7 users here)
        self.assertLessEqual(fact_ans_queries, 3)
        expected_level = game_levels.level_index(200.0, 12 / 20, checks=20) + 1
        self.assertEqual(expected_level, 3)
        self.assertEqual(rows[0]["level"], expected_level)
        self.assertEqual(rows[0]["level"], game_levels.for_player(users[0])["level"])
        # Internal Wilson rating helper remains intact for background consensus/judging math
        self.assertLess(game_scoring.wilson(12, 20), 0.60)


class AntiFarmingAndConsensusIntegrityTests(GameCase):
    @override_settings(GAME_POINTS_PARTICIPATION=0.0)
    def test_per_tile_seen_before_on_select_ignores_untouched_distractor(self):
        members = [self.roi(self.t_affinis) for _ in range(3)]
        distractors = [self.roi(self.t_ferr) for _ in range(3)]
        # Mark one distractor as recently seen
        old_rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        GameAnswer.objects.create(round=old_rnd, player=self.user, mode="classify", index=0,
                                  roi=distractors[0], is_check=True)

        tiles = [*members, *distractors]
        rnd = GameRound.objects.create(
            player=self.user, mode="select",
            items=[{
                "a": str(members[0].id), "b": None, "check": True, "mode": "select",
                "tiles": [str(t.id) for t in tiles], "rank": "species",
                "group": game.lineage(self.t_affinis, "species"),
            }],
        )
        self.client.force_login(self.user)
        res = self.post("game_answer", {"index": 0, "picks": [0, 1, 2]}, rnd.id)
        self.assertEqual(res.status_code, 200)
        ans = GameAnswer.objects.get(round=rnd)
        # Untouched distractor was seen, NOT the target/answered tiles -> seen_before stays False!
        self.assertFalse(ans.seen_before)

        # Now mark a target tile as recently seen -> seen_before becomes True
        members2 = [self.roi(self.t_affinis) for _ in range(3)]
        distractors2 = [self.roi(self.t_ferr) for _ in range(3)]
        GameAnswer.objects.create(round=old_rnd, player=self.user, mode="classify", index=1,
                                  roi=members2[0], is_check=True)
        tiles2 = [*members2, *distractors2]
        rnd2 = GameRound.objects.create(
            player=self.user, mode="select",
            items=[{
                "a": str(members2[0].id), "b": None, "check": True, "mode": "select",
                "tiles": [str(t.id) for t in tiles2], "rank": "species",
                "group": game.lineage(self.t_affinis, "species"),
            }],
        )
        res2 = self.post("game_answer", {"index": 0, "picks": [0, 1, 2]}, rnd2.id)
        self.assertEqual(res2.status_code, 200)
        ans2 = GameAnswer.objects.get(round=rnd2)
        self.assertTrue(ans2.seen_before)
        self.assertAlmostEqual(ans2.points.points, ans.points.points * 0.5, places=1)

    def test_consensus_deduplicates_votes_per_player_across_modes(self):
        target = self.roi(validated=False)
        partner = self.roi(self.t_affinis)
        rnd_c = GameRound.objects.create(player=self.user, mode="classify", items=[])
        rnd_p = GameRound.objects.create(player=self.user, mode="pair", items=[])
        GameAnswer.objects.create(
            round=rnd_c, player=self.user, mode="classify", index=0, roi=target,
            subfamily="Scolytinae", tribe="Xyleborini", genus="Xyleborus", species="affinis",
        )
        GameAnswer.objects.create(
            round=rnd_p, player=self.user, mode="pair", index=0, roi=target,
            roi_b=partner, pair_answer="genus",
        )
        [entry] = game.consensus(roi_ids=[target.id])
        self.assertEqual(entry["players"], 1)
        # Same player answered across classify + pair -> only 1 vote counted at genus!
        self.assertEqual(entry["ranks"]["genus"]["votes"], 1)

    def test_player_reliability_includes_validated_later(self):
        roi = self.roi(self.t_affinis)
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=0, roi=roi,
            is_check=False, validated_later=True, genus="Xyleborus", correct_genus=True,
        )
        rel = game.player_reliability([self.user.id])[self.user.id]["classify"]["genus"]
        self.assertEqual((rel["ok"], rel["n"]), (1, 1))

    @override_settings(GAME_AUTO_APPLY_EXPERT_LABELS=True, GAME_TRUST_QUORUM=2)
    def test_auto_apply_excludes_novices_and_sets_label_source_expert(self):
        User = get_user_model()
        experts = [
            User.objects.create_user(username="exp1", password="pw"),
            User.objects.create_user(username="exp2", password="pw"),
        ]
        novices = [User.objects.create_user(username=f"nov{i}", password="pw") for i in range(5)]
        for exp in experts:
            for rank, branch in (("subfamily", ""), ("tribe", "scolytinae"),
                                 ("genus", "xyleborini"), ("species", "xyleborus")):
                PlayerSkill.objects.create(
                    player=exp, rank=rank, branch=branch, proven=True, correct=20, judged=20,
                )
            PlayerScore.objects.create(player=exp, score=5000.0, rating=0.95)
        target = self.roi(validated=False)
        for exp in experts:
            rnd = GameRound.objects.create(player=exp, mode="classify", items=[])
            GameAnswer.objects.create(
                round=rnd, player=exp, mode="classify", index=0, roi=target,
                subfamily="Scolytinae", tribe="Xyleborini", genus="Xyleborus", species="affinis",
            )
        # 5 novices vote differently — must NOT outvote the 2 experts
        for nov in novices:
            rnd = GameRound.objects.create(player=nov, mode="classify", items=[])
            GameAnswer.objects.create(
                round=rnd, player=nov, mode="classify", index=0, roi=target,
                subfamily="Platypodinae", tribe="Platypodini", genus="Platypus", species="cylindrus",
            )
        applied = game_trust.auto_apply_expert_labels()
        self.assertEqual(applied, [target.id])
        target.refresh_from_db()
        self.assertEqual(target.taxon_id, self.t_affinis.id)
        self.assertEqual(target.label_source, Beetles.LabelSource.EXPERT)
        self.assertIn("Auto-applied: 2 Naming experts", target.label_source_detail)

    def test_resolve_reports_recomputes_player_scores(self):
        roi = self.roi(self.t_affinis)
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        ans = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=0, roi=roi,
            is_check=True, score_hold=True,
            subfamily="Scolytinae", tribe="Xyleborini", genus="Xyleborus",
            correct_subfamily=True, correct_tribe=True, correct_genus=True,
        )
        game_scoring.recompute([self.user.id])
        before_score = PlayerScore.objects.get(player=self.user).score
        self.assertEqual(before_score, 0.0)   # held answer earns 0

        GameReport.objects.create(
            roi=roi, reporter=self.user, reason=GameReport.Reason.WRONG_LABEL, answer=ans,
        )
        # Resolving as CONFIRMED releases score_hold and recomputes AnswerPoints + PlayerScore
        game_feedback.resolve_reports(roi, GameReport.Status.CONFIRMED, self.staff)
        after_score = PlayerScore.objects.get(player=self.user).score
        self.assertGreater(after_score, before_score)
