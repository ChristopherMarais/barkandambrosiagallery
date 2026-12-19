"""
Tests for superuser-only Expertise metrics in Game Settings (/game/settings/#expertise) and the
newly exposed cross-mode expertise and consensus tunables in Game Scoring (/game/scoring/).
Uses only synthetic test taxa/answers (never real knowledge-graph data).
"""
import html as html_mod

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import (
    areas,
    fact_game_scores,
    game,
    game_scoring,
    game_trust,
    game_tuning,
    morph_game_scores,
    orient_game_scores,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    GameAnswer,
    GameRound,
    GameTuning,
    OrientGameAnswer,
    OrientGamePlayer,
    PlayerSkill,
)
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer, MorphGamePlayer
from beetlesgallery.beetles_app.test_game import GameCase

User = get_user_model()


def _visible_text(markup):
    return " ".join(html_mod.unescape(strip_tags(markup)).split())

NEW_EXPERTISE_TUNABLES = {
    "GAME_EXPERT_MIN_PLAYERS": 12,
    "GAME_TRUST_SIBLINGS": 3,
    "GAME_TRUST_MIN_VOTES": 2,
    "GAME_LIT_EXPERT_MIN_CHECKED": 25,
    "GAME_LIT_EXPERT_MIN_JUDGED": 12,
    "GAME_SOURCE_CHECKS_LAST": 30,
    "GAME_SOURCE_CHECKS_RIGHT": 0.85,
    "GAME_SOURCE_CHECKS_GRACE": 6,
    "GAME_ORIENT_PROVEN_MIN_CHECKS": 10,
    "GAME_ORIENT_PROVEN_ACCURACY": 0.9,
    "GAME_ORIENT_MIN_AGREE": 4,
    "GAME_ORIENT_MIN_SUPPORT": 0.8,
    "GAME_MORPH_PROVEN_MIN_CHECKS": 7,
    "GAME_MORPH_PROVEN_ACCURACY": 0.85,
    "GAME_MORPH_MIN_PLAYERS": 4,
    "GAME_MORPH_CONSENSUS_SHARE": 0.8,
    "GAME_MORPH_CHECKS_LAST": 25,
    "GAME_MORPH_CHECKS_RIGHT": 0.85,
    "GAME_MORPH_CHECKS_GRACE": 6,
}


class GameSettingsExpertiseMetricsTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        game_tuning.forget()
        self.addCleanup(game_tuning.forget)
        self.addCleanup(cache.clear)

    def test_strict_superuser_gating_preserves_game_admin_staff_access(self):
        url = reverse("game_settings")

        # Logged out -> redirect to login
        self.assertRedirectsToLogin(self.client.get(url))

        # Regular player and ordinary staff without GAME_ADMIN -> 404
        for account in (self.user, self.staff):
            self.client.force_login(account)
            self.assertEqual(self.client.get(url).status_code, 404)

        # Non-superuser staff WITH GAME_ADMIN -> 200 on Settings, existing sections visible,
        # but Expertise metrics tab/panel strictly hidden and absent from context.
        game_admin_staff = User.objects.create_user("game_admin_staff", password="pw", is_staff=True)
        AreaGrant.objects.create(user=game_admin_staff, area=areas.GAME_ADMIN)
        self.client.force_login(game_admin_staff)
        staff_resp = self.client.get(url)
        self.assertEqual(staff_resp.status_code, 200)
        self.assertNotIn("expertise_metrics", staff_resp.context)
        staff_html = staff_resp.content.decode("utf-8")
        self.assertIn('data-testid="settings-review"', staff_html)
        self.assertIn('data-testid="settings-unlocks"', staff_html)
        self.assertNotIn('data-testid="settings-tab-expertise"', staff_html)
        self.assertNotIn('data-testid="settings-expertise-panel"', staff_html)

        # Superuser -> 200 and sees Expertise metrics tab, panel, and Scoring link
        self.client.force_login(self.superuser)
        super_resp = self.client.get(url)
        self.assertEqual(super_resp.status_code, 200)
        self.assertIn("expertise_metrics", super_resp.context)
        super_html = super_resp.content.decode("utf-8")
        self.assertIn('data-testid="settings-tab-expertise"', super_html)
        self.assertIn('href="#expertise"', super_html)
        self.assertIn('data-testid="settings-expertise-panel"', super_html)
        self.assertIn('data-testid="settings-expertise-systems"', super_html)
        self.assertIn('data-testid="settings-expertise-players"', super_html)
        self.assertIn(f'href="{reverse("game_scoring")}#tune"', super_html)

    def test_all_five_systems_and_eight_modes_show_live_thresholds_and_follow_tuning(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("game_settings")).content.decode("utf-8")
        panel = html[html.index('data-testid="settings-expertise-panel"'):]

        for system_name in (
            "Naming Expert",
            "Distinction Expert",
            "Literature Expert and Proven Reader",
            "Proven Aspect Player",
            "Proven Morphology Annotator",
        ):
            self.assertIn(system_name, panel)

        for mode_name in (
            "Naming",
            "Find Them All",
            "Similarity",
            "Odd One Out",
            "Fact Check",
            "Aspect",
            "Morphology Map",
            "Morphology Picker",
        ):
            self.assertIn(mode_name, panel)

        # Default live thresholds render on Settings
        panel_text = _visible_text(panel)
        self.assertIn("5 validated images per child covering 75% of children", panel_text)
        self.assertIn("at least 10 judged answers, and 90% accuracy", panel_text)
        self.assertIn("at least 20 sources checked and 10 reading checks at 90% accuracy", panel_text)
        self.assertIn("at least 8 known checks at 85% accuracy", panel_text)
        self.assertIn("at least 5 verified checks at 80% accuracy", panel_text)

        # @override_settings reflects immediately when no DB overrides exist
        with override_settings(
            GAME_TRUST_MIN_JUDGED=14,
            GAME_TRUST_MIN_ACCURACY=0.92,
            GAME_ORIENT_PROVEN_MIN_CHECKS=11,
            GAME_MORPH_PROVEN_MIN_CHECKS=9,
        ):
            override_html = self.client.get(reverse("game_settings")).content.decode("utf-8")
            override_panel = _visible_text(override_html[override_html.index('data-testid="settings-expertise-panel"'):])
            self.assertIn("at least 14 judged answers, and 92% accuracy", override_panel)
            self.assertIn("at least 11 known checks", override_panel)
            self.assertIn("at least 9 verified checks", override_panel)

        # Every newly exposed expertise/consensus tunable appears on /game/scoring/ and saves live
        scoring_html = self.client.get(reverse("game_scoring")).content.decode("utf-8")
        for key in NEW_EXPERTISE_TUNABLES:
            self.assertIn(f'data-testid="tunable-{key}"', scoring_html)

        post_data = {key: str(val) for key, val in NEW_EXPERTISE_TUNABLES.items()}
        res = self.client.post(reverse("game_scoring"), post_data)
        self.assertRedirects(res, reverse("game_scoring"))

        # Underlying game modules read the tuned values immediately
        self.assertEqual(fact_game_scores.lit_expert_thresholds(), (25, 12, 0.9))
        self.assertEqual(fact_game_scores.guard(), (30, 0.85, 6))
        self.assertEqual(orient_game_scores.proven_thresholds(), (10, 0.9))
        self.assertEqual(orient_game_scores.consensus_thresholds(), (4, 0.8))
        self.assertEqual(morph_game_scores.trust(), (7, 0.85))
        self.assertEqual(morph_game_scores.consensus_thresholds(), (4, 0.8))
        self.assertEqual(morph_game_scores.guard(), (25, 0.85, 6))
        self.assertEqual(game.game_setting("GAME_EXPERT_MIN_PLAYERS", 10), 12)
        self.assertEqual(game.game_setting("GAME_TRUST_SIBLINGS", 2), 3)
        self.assertEqual(game.game_setting("GAME_TRUST_MIN_VOTES", 1), 2)

        # Live tuned values immediately show up in /game/settings/#expertise
        tuned_html = self.client.get(reverse("game_settings")).content.decode("utf-8")
        tuned_panel = _visible_text(tuned_html[tuned_html.index('data-testid="settings-expertise-panel"'):])
        self.assertIn("at least 25 sources checked and 12 reading checks at 90% accuracy", tuned_panel)
        self.assertIn("at least 10 known checks at 90% accuracy", tuned_panel)
        self.assertIn("4 reliable players at 80% support", tuned_panel)
        self.assertIn("at least 7 verified checks at 85% accuracy", tuned_panel)
        self.assertIn("4 proven players at 80% agreement", tuned_panel)
        self.assertIn("gate activates at 12 rated", tuned_panel)
        self.assertIn("3 sibling branches when untestable", tuned_panel)
        self.assertIn("2 expert", tuned_panel)
        self.assertEqual(GameTuning.objects.filter(key__in=NEW_EXPERTISE_TUNABLES).count(), len(NEW_EXPERTISE_TUNABLES))

    @override_settings(
        GAME_TRUST_MIN_JUDGED=2,
        GAME_TRUST_IMAGES_PER_SPECIES=1,
        GAME_TRUST_CHILDREN_SHARE=0.5,
        GAME_TRUST_MIN_ACCURACY=0.8,
        GAME_LIT_EXPERT_MIN_CHECKED=2,
        GAME_LIT_EXPERT_MIN_JUDGED=2,
        GAME_ORIENT_PROVEN_MIN_CHECKS=2,
        GAME_ORIENT_PROVEN_ACCURACY=0.8,
        GAME_MORPH_PROVEN_MIN_CHECKS=2,
        GAME_MORPH_PROVEN_ACCURACY=0.8,
        GAME_EXPERT_MIN_PLAYERS=1,
        GAME_RATER_MIN_JUDGED=1,
    )
    def test_cross_mode_player_table_aggregates_all_modes_and_excludes_recall(self):
        ace = User.objects.create_user("ace@example.org", password="pw")
        novice = User.objects.create_user("novice_player", password="pw")

        # Validated ROIs across two species in Xyleborus for Distinction coverage
        r_aff = self.roi(self.t_affinis, validated=True)
        r_ferr = self.roi(self.t_ferr, validated=True)
        r_plat = self.roi(self.t_plat, validated=True)

        # 1. Naming Expert (PlayerSkill from Naming / Find Them All)
        PlayerSkill.objects.create(
            player=ace,
            rank="species",
            branch="Xyleborus",
            correct=9,
            judged=10,
            proven=True,
            required=2,
            covered=2,
            children_total=2,
            children_needed=1,
            children_done=2,
        )

        # 2. Distinction Expert (Similarity + Odd One Out answers)
        rnd_pair = GameRound.objects.create(player=ace, mode="pair", items=[], finished_at=timezone.now())
        GameAnswer.objects.create(
            round=rnd_pair,
            player=ace,
            mode="pair",
            index=0,
            roi=r_aff,
            roi_b=r_ferr,
            is_check=True,
            correct_subfamily=True,
            correct_tribe=True,
            correct_genus=True,
            correct_species=True,
        )
        rnd_odd = GameRound.objects.create(player=ace, mode="odd", items=[], finished_at=timezone.now())
        GameAnswer.objects.create(
            round=rnd_odd,
            player=ace,
            mode="odd",
            index=0,
            roi=r_aff,
            roi_b=r_ferr,
            is_check=True,
            grid_rank="species",
            grid_group={"subfamily": "Scolytinae", "tribe": "Xyleborini", "genus": "Xyleborus", "species": "Xyleborus affinis"},
            correct_species=True,
        )
        # Seed a verified classify answer so ace is rated & eligible for elite gate (min_players=1)
        rnd_cls = GameRound.objects.create(player=ace, mode="classify", items=[], finished_at=timezone.now())
        GameAnswer.objects.create(
            round=rnd_cls,
            player=ace,
            mode="classify",
            index=0,
            roi=r_plat,
            is_check=True,
            ref_subfamily="Platypodinae",
            ref_tribe="Platypodini",
            ref_genus="Platypus",
            ref_species="cylindrus",
            correct_subfamily=True,
            correct_tribe=True,
            correct_genus=True,
            correct_species=True,
        )
        game_scoring.store_ratings(game_scoring.ratings())

        # 3. Literature Expert & Proven Reader (Fact Check reading checks only; memory recall excluded!)
        now = timezone.now()
        for i in range(2):
            FactGameAnswer.objects.create(
                player=ace,
                question=f"q-read-{i}",
                round=1,
                source_shown=True,
                kind=FactGameAnswer.Kind.SETTLED,
                subject=f"species:{self.t_affinis.valid_species_id}",
                section="hosts",
                predicate="has_host",
                source_id="src-1",
                choice=FactGameAnswer.Choice.YES,
                proof=True,
                right=True,
                points=45.0,
                answered_at=now,
            )
        # Memory recall answers (source_shown=False, proof=None) must NOT be counted as reading checks
        for i in range(3):
            FactGameAnswer.objects.create(
                player=ace,
                question=f"q-recall-{i}",
                round=2,
                source_shown=False,
                kind=FactGameAnswer.Kind.SETTLED,
                subject=f"species:{self.t_affinis.valid_species_id}",
                section="hosts",
                predicate="has_host",
                source_id="src-1",
                choice=FactGameAnswer.Choice.YES,
                proof=None,
                right=True,
                points=12.0,
                answered_at=now,
            )
        fact_game_scores.count_again([ace.id])

        # 4. Proven Aspect Player
        for roi in (r_aff, r_ferr):
            OrientGameAnswer.objects.create(
                player=ace,
                beetle=roi,
                kind=OrientGameAnswer.Kind.CHECK,
                expected="dorsal",
                choice="dorsal",
                correct=True,
                points=2.0,
                answered_at=now,
            )
        orient_game_scores.count_again([ace.id])

        # 5. Proven Morphology Annotator (Morphology Map + Morphology Picker combined)
        MorphGameAnswer.objects.create(
            player=ace,
            question="m-map-1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            beetle_id=str(r_aff.id),
            pin_x=0.5,
            pin_y=0.5,
            pin_check=True,
            pin_hit=True,
            choice=MorphGameAnswer.Choice.MATCH,
            right=True,
            points=5.0,
            answered_at=now,
        )
        MorphGameAnswer.objects.create(
            player=ace,
            question="m-pick-1",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SETTLED,
            subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            beetle_id=str(r_ferr.id),
            choice=MorphGameAnswer.Choice.MATCH,
            right=True,
            points=20.0,
            answered_at=now,
        )
        morph_game_scores.count_again([ace.id])

        # Novice with minimal activity (not proven anywhere)
        OrientGamePlayer.objects.create(player=novice, answers=1, checks=1, checks_right=0, proven=False)

        metrics = game_trust.superuser_expertise_metrics()
        summary = metrics["summary"]
        self.assertEqual(summary["naming_expert_players"], 1)
        self.assertEqual(summary["naming_proven_branches"], 1)
        self.assertTrue(summary["elite_active"])
        self.assertEqual(summary["elite_count"], 1)
        self.assertEqual(summary["distinction_expert_players"], 1)
        self.assertGreaterEqual(summary["distinction_proven_branches"], 1)
        self.assertEqual(summary["proven_readers"], 1)
        self.assertEqual(summary["lit_expert_players"], 1)
        self.assertEqual(summary["lit_proven_groups"], 3)   # subfamily + tribe + genus
        self.assertEqual(summary["orient_proven_players"], 1)
        self.assertEqual(summary["morph_proven_players"], 1)

        # Ace sorts ahead of novice; memory recall excluded from reading checks (checks == 2, not 5)
        self.assertEqual([r["username"] for r in metrics["players"]], ["ace@example.org", "novice_player"])
        ace_row = metrics["players"][0]
        self.assertEqual(ace_row["handle"], "ace")
        self.assertTrue(ace_row["elite"])
        self.assertEqual((ace_row["naming"]["proven"], ace_row["naming"]["correct"], ace_row["naming"]["judged"]), (1, 9, 10))
        self.assertGreaterEqual(ace_row["distinction"]["proven"], 1)
        self.assertEqual(ace_row["distinction"]["judged"], sum(n for _, n, _, _ in game_trust.apart_counts(ace).values()))
        self.assertTrue(ace_row["literature"]["proven_reader"])
        self.assertEqual(ace_row["literature"]["proven_groups"], 3)
        self.assertEqual((ace_row["literature"]["checks_right"], ace_row["literature"]["checks"]), (2, 2))
        self.assertTrue(ace_row["aspect"]["proven"])
        self.assertEqual((ace_row["aspect"]["checks_right"], ace_row["aspect"]["checks"]), (2, 2))
        self.assertTrue(ace_row["morphology"]["proven"])
        self.assertEqual((ace_row["morphology"]["checks_right"], ace_row["morphology"]["checks"]), (2, 2))

        # Rendered HTML shows Ace's handle, Elite badge, and cross-mode status pills
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("game_settings")).content.decode("utf-8")
        table_text = _visible_text(html[html.index('data-testid="settings-expertise-players"'):])
        self.assertIn("ace@example.org", table_text)
        self.assertIn("(ace)", table_text)
        self.assertNotIn("ace@…", table_text)
        self.assertIn("Elite", table_text)
        self.assertIn("Proven reader", table_text)
        self.assertIn("3 groups", table_text)
        self.assertIn("novice_player", table_text)

    def test_expertise_metrics_uses_constant_batch_queries_without_n_plus_one(self):
        # Warm caches and seed 1 active player across all 5 systems
        r_aff = self.roi(self.t_affinis, validated=True)
        r_ferr = self.roi(self.t_ferr, validated=True)

        def seed_player(name):
            u = User.objects.create_user(name, password="pw")
            PlayerSkill.objects.create(player=u, rank="species", branch="Xyleborus", correct=5, judged=5, proven=False)
            rnd = GameRound.objects.create(player=u, mode="pair", items=[], finished_at=timezone.now())
            GameAnswer.objects.create(
                round=rnd, player=u, mode="pair", index=0, roi=r_aff, roi_b=r_ferr, is_check=True,
                correct_subfamily=True, correct_tribe=True, correct_genus=True, correct_species=False,
            )
            FactGameReader.objects.create(player=u, answers=3, checks=2, checks_right=2, proven=False)
            PlayerFactSkill.objects.create(player=u, rank="genus", branch="Xyleborus", checked=3, checks=2, checks_right=2, proven=False)
            OrientGamePlayer.objects.create(player=u, answers=3, checks=2, checks_right=2, proven=False)
            MorphGamePlayer.objects.create(player=u, answers=3, pins=2, checks=2, checks_right=2, proven=False)
            return u

        seed_player("batch_p0")
        game_tuning.overrides()
        game_scoring.store_ratings(game_scoring.ratings())
        with CaptureQueriesContext(connection) as q_one:
            game_trust.superuser_expertise_metrics()

        for i in range(1, 10):
            seed_player(f"batch_p{i}")
        game_scoring.store_ratings(game_scoring.ratings())
        with CaptureQueriesContext(connection) as q_ten:
            res = game_trust.superuser_expertise_metrics()

        self.assertEqual(res["players_total"], 10)
        self.assertEqual(len(q_one.captured_queries), len(q_ten.captured_queries))
        self.assertLessEqual(len(q_ten.captured_queries), 12)
