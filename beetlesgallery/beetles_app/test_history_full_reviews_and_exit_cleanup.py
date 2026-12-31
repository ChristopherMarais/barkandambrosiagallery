"""
Tests for:
1. Exit modal "Where I lost points" cleanup (no redundant "X checked ... this session" subtitle)
   and "Today's history" link (/game/history/?day=today) gated on GAME_HISTORY.
2. Round Review (/game/rounds/<id>/) cleanup: no back_link.html (<- History), no Keep playing /
   My performance buttons, compact icon-only Report a problem & curator edit buttons, all answers
   (right, partial, wrong, in review, skipped) visible by default with images.
3. Full visual reviews with specimen images for ALL 8 game modes on /game/history/:
   - Mixed Classic + Aspect / Morphology Map / Morphology Picker / Fact Check on /game/rounds/<id>/
   - Standalone Aspect, Morphology Map, Morphology Picker, and Fact Check sittings via
     /game/history/review/<mode>/<anchor_id>/ with strict owner isolation and XSS-safe URLs.
"""
import json
import re
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import access_switches, areas, game_scoring
from beetlesgallery.beetles_app.access_switches import EVERYONE, TAKEN
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import (
    GameAnswer,
    GameRound,
    MorphGameAnswer,
    MorphPartConsensus,
    OrientGameAnswer,
)
from beetlesgallery.beetles_app.test_aspect_terminology_sitewide import _visible_copy
from beetlesgallery.beetles_app.test_game import AFFINIS, FERR, GameCase
from beetlesgallery.beetles_app.testing import make_beetle, make_image

User = get_user_model()
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
STATIC_JS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "js"


def _extract_json_script(html, script_id):
    m = re.search(
        rf'<script id="{re.escape(script_id)}" type="application/json">(.*?)</script>',
        html,
        flags=re.DOTALL,
    )
    assert m is not None, f"Missing json_script #{script_id}"
    return json.loads(m.group(1))


class ExitModalCleanupAndTodayHistoryLinkTests(GameCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_exit_modal_links_to_todays_history_not_full_report_and_respects_game_history_switch(self):
        html = self.client.get(reverse("game_play", args=["mixed"])).content.decode("utf-8")
        dlg_start = html.index('id="recap-losses-dialog"')
        dlg_html = html[dlg_start:html.index("</dialog>", dlg_start) + len("</dialog>")]

        expected_href = f'{reverse("game_history")}?day=today'
        self.assertIn('data-testid="recap-losses-today-history"', dlg_html)
        self.assertIn(f'href="{expected_href}"', dlg_html)
        self.assertIn("Today's history", dlg_html)
        self.assertNotIn("Full performance report", dlg_html)
        self.assertNotIn('data-testid="recap-losses-full-report"', dlg_html)

        # Taking away GAME_HISTORY hides the Today's history link cleanly while keeping Close
        access_switches.set_person(
            self.user, {areas.GAME_HISTORY: TAKEN}, self.superuser, access_switches.ACCOUNT,
        )
        try:
            self.client.force_login(User.objects.get(pk=self.user.pk))
            html_no_hist = self.client.get(reverse("game_play", args=["mixed"])).content.decode("utf-8")
            s2 = html_no_hist.index('id="recap-losses-dialog"')
            dlg_no_hist = html_no_hist[s2:html_no_hist.index("</dialog>", s2) + len("</dialog>")]
            self.assertNotIn('data-testid="recap-losses-today-history"', dlg_no_hist)
            self.assertIn("data-recap-losses-close", dlg_no_hist)
        finally:
            access_switches.set_person(
                self.user, {areas.GAME_HISTORY: EVERYONE}, self.superuser, access_switches.ACCOUNT,
            )

    def test_exit_modal_js_removes_redundant_session_checked_subtitle(self):
        js = (STATIC_JS / "game_exit_modal.js").read_text(encoding="utf-8")
        fn = js[js.index("function renderLossesModal"):js.index("function init")]
        self.assertNotIn("this session", fn)
        self.assertNotIn("checked \" + (answersCount === 1", fn)
        self.assertIn("Points lost by game mode", fn)
        self.assertIn("makeLossesInfoButton()", fn)


class RoundReviewCleanupAndMixedVisualTests(GameCase):
    def setUp(self):
        super().setUp()
        self.img1 = make_image(image_file="tests/hist_r1.jpg", image_width=800, image_height=600, is_validated=True)
        self.img2 = make_image(image_file="tests/hist_r2.jpg", image_width=800, image_height=600, is_validated=True)
        self.roi1 = make_beetle(image=self.img1, taxon=self.t_affinis, bbox="validated", aspect="dorsal")
        self.roi2 = make_beetle(image=self.img2, taxon=self.t_ferr, bbox="validated", aspect="lateral")
        self.other = User.objects.create_user("hist_other_user", password="pw")
        self.client.force_login(self.user)

    def test_round_review_drops_back_link_and_bottom_buttons_and_uses_icon_only_flag(self):
        now = timezone.now().replace(microsecond=0)
        rnd = GameRound.objects.create(
            player=self.user,
            mode="classify",
            started_at=now - timedelta(seconds=30),
            finished_at=now,
            items=[
                {"a": str(self.roi1.id), "b": None, "check": True, "mode": "classify"},
                {"a": str(self.roi2.id), "b": None, "check": True, "mode": "classify"},
            ],
        )
        ans_right = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=0, roi=self.roi1, is_check=True,
            ref_subfamily="Scolytinae", ref_tribe="Xyleborini", ref_genus="Xyleborus", ref_species="affinis",
            correct_subfamily=True, correct_tribe=True, correct_genus=True, correct_species=True,
            **AFFINIS,
        )
        ans_wrong = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=1, roi=self.roi2, is_check=True,
            ref_subfamily="Scolytinae", ref_tribe="Xyleborini", ref_genus="Xyleborus", ref_species="ferrugineus",
            correct_subfamily=True, correct_tribe=True, correct_genus=True, correct_species=False,
            **AFFINIS,
        )
        GameAnswer.objects.filter(pk=ans_right.pk).update(answered_at=now - timedelta(seconds=20))
        GameAnswer.objects.filter(pk=ans_wrong.pk).update(answered_at=now - timedelta(seconds=10))
        game_scoring.score_new_answer(ans_right)
        game_scoring.score_new_answer(ans_wrong)

        res = self.client.get(reverse("game_round_review", args=[rnd.id]))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")

        # Zero back button (<- History) and zero redundant bottom action buttons
        self.assertNotIn("&larr;", html)
        self.assertNotIn("← History", html)
        self.assertNotIn(">Keep playing</a>", html)
        self.assertNotIn(">My performance</a>", html)

        # Compact icon-only flag button only (no verbose label and no edit / Open in annotator button in History)
        self.assertIn('aria-label="Report a problem" title="Report a problem"><i class="fi fi-rr-flag" aria-hidden="true"></i></button>', html)
        self.assertNotIn("> Report a problem</button>", html)
        self.assertNotIn("Open in annotator", html)
        self.assertNotIn("open-in-annotator", html)
        self.assertNotIn("fi-rr-edit", html)

        # Fully correct group is open by default so all answers show with images immediately
        self.assertIn('<details id="correct-group" open ', html)
        self.assertIn("if (correct) group.open = true;", html)

        # Uses "Submitted for review" rather than stale "Not verified yet" / "In review", zero stale "Orientation" copy
        self.assertIn('"Submitted for review"', html)
        self.assertNotIn("Not verified yet", html)
        self.assertNotIn("orientation", _visible_copy(html).lower())

        # No prose em-dashes, no text-gray-400 on <button>, no margin classes on <i>
        tpl_src = (TEMPLATES / "game_round_review.html").read_text(encoding="utf-8")
        self.assertNotIn("back_link.html", tpl_src)
        self.assertIsNone(re.search(r"<button[^>]*text-gray-400", tpl_src))
        self.assertIsNone(re.search(r'<i\s+class="[^"]*\bm[trblxy]?-\d', tpl_src))

    def test_mixed_round_review_interleaves_all_non_classic_modes_with_images_and_losses(self):
        now = timezone.now().replace(microsecond=0)
        rnd = GameRound.objects.create(
            player=self.user,
            mode="mixed",
            started_at=now - timedelta(seconds=60),
            finished_at=now,
            items=[{"a": str(self.roi1.id), "b": None, "check": True, "mode": "classify"}],
        )
        c_ans = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=0, roi=self.roi1, is_check=True,
            ref_subfamily="Scolytinae", ref_tribe="Xyleborini", ref_genus="Xyleborus", ref_species="affinis",
            correct_subfamily=True, correct_tribe=True, correct_genus=True, correct_species=False,
            **FERR,
        )
        GameAnswer.objects.filter(pk=c_ans.pk).update(answered_at=now - timedelta(seconds=40))
        game_scoring.score_new_answer(c_ans)

        # Interleaved Aspect, Morphology Map, Morphology Picker, and Fact Check inside the same sitting
        o_ans = OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi1, kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal", choice="lateral", correct=False, points=-4.5,
            answered_at=now - timedelta(seconds=30),
        )
        MorphPartConsensus.objects.create(
            beetle_id=str(self.roi1.id), subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum", x=0.52, y=0.38, settled=True, curator_verified=True, n_pins=3,
        )
        ml_ans = MorphGameAnswer.objects.create(
            player=self.user, question="mix-ml-1", format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SETTLED, subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum", beetle_id=str(self.roi1.id),
            shown={"mode": "pin", "body_part_display": "pronotum", "species_name": "Xyleborus affinis", "crop_v": "v1"},
            pin_x=0.50, pin_y=0.40, pin_hit=True, pin_check=True,
            choice=MorphGameAnswer.Choice.MATCH, right=True, points=5.0,
            answered_at=now - timedelta(seconds=20),
        )
        mp_ans = MorphGameAnswer.objects.create(
            player=self.user, question="mix-mp-1", format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SURE, subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum",
            shown={
                "body_part_display": "pronotum",
                "character_label": "shape",
                "recorded_state": "quadrate",
                "target_slots": [0],
                "picked_slots": [1],
                "slots": [
                    {"beetle_id": str(self.roi1.id), "species_id": self.t_affinis.valid_species_id, "species_name": "Xyleborus affinis", "state": "quadrate", "crop_v": "a"},
                    {"beetle_id": str(self.roi2.id), "species_id": self.t_ferr.valid_species_id, "species_name": "Xyleborus ferrugineus", "state": "elongate", "crop_v": "b"},
                ],
            },
            choice=MorphGameAnswer.Choice.WRONG_OPT, right=False, points=-10.0,
            answered_at=now - timedelta(seconds=10),
        )
        fc_ans = FactGameAnswer.objects.create(
            player=self.user, question="mix-fc-1", round=1, source_shown=True,
            kind=FactGameAnswer.Kind.SETTLED, subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts", predicate="has_host", source_id="src:mix-1",
            shown={
                "name": "Xyleborus affinis",
                "citation": "Smith et al. (2025) Ambrosia beetle hosts.",
                "where": "p. 12",
                "link": "https://example.org/paper/mix",
                "statement": {"text": "Pinus sylvestris"},
            },
            choice=FactGameAnswer.Choice.YES, proof=True, right=True, points=45.0,
            answered_at=now + timedelta(seconds=10),
        )

        res = self.client.get(reverse("game_round_review", args=[rnd.id]))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        items = _extract_json_script(html, "feedback-data")

        self.assertEqual([it["mode"] for it in items], ["classify", "orient", "morph_locate", "morph_pair", "source"])
        # Aspect has crop URL + recorded aspect
        self.assertIn(reverse("orient_game_crop", args=[o_ans.pk, "small"]), items[1]["orient"]["crop_small"])
        self.assertEqual(items[1]["orient"]["expected_label"], "Dorsal")
        # Morphology Map has crop URL + user_pin + consensus_pin
        self.assertIn(reverse("morph_game_crop", args=[ml_ans.pk, 0, "small"]), items[2]["morph_locate"]["crop_small"])
        self.assertEqual(items[2]["morph_locate"]["user_pin"], {"x": 0.5, "y": 0.4})
        self.assertAlmostEqual(items[2]["morph_locate"]["consensus_pin"]["x"], 0.52)
        # Morphology Picker has tile thumbnails + target/mine/missed flags
        tiles = items[3]["morph_pair"]["tiles"]
        self.assertEqual(len(tiles), 2)
        self.assertIn(reverse("morph_game_crop", args=[mp_ans.pk, 0, "small"]), tiles[0]["crop_small"])
        self.assertTrue(tiles[0]["is_target"] and tiles[0]["is_missed"])
        self.assertTrue(tiles[1]["is_mine"] and not tiles[1]["is_target"])
        # Fact Check has citation + validated https source link
        self.assertEqual(items[4]["fact"]["row_id"], fc_ans.pk)
        self.assertEqual(items[4]["fact"]["source_link"], "https://example.org/paper/mix")
        self.assertIn("Smith et al. (2025)", items[4]["fact"]["citation"])

        # Sidebar losses list includes Naming, Aspect, and Morphology Picker numbers directly without cramped bars
        self.assertIn('data-testid="losses-by-mode"', html)
        self.assertIn('data-testid="loss-mode-classify"', html)
        self.assertIn('data-testid="loss-mode-orient"', html)
        self.assertIn('data-testid="loss-mode-morph_pair"', html)
        self.assertNotIn('data-testid="loss-bar-', html)

        # Single classic mode filter (?game=classify) still restricts strictly to classic Naming
        only_res = self.client.get(reverse("game_round_review", args=[rnd.id]) + "?game=classify")
        only_items = _extract_json_script(only_res.content.decode("utf-8"), "feedback-data")
        self.assertEqual([it["mode"] for it in only_items], ["classify"])


class StandaloneSittingVisualReviewTests(GameCase):
    def setUp(self):
        # Always noon: History opens with today, and just after midnight the answers of a few minutes ago are yesterday's.
        noon = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        clock = mock.patch("django.utils.timezone.now", return_value=noon)
        clock.start()
        self.addCleanup(clock.stop)
        super().setUp()
        self.img1 = make_image(image_file="tests/sit_1.jpg", image_width=800, image_height=600, is_validated=True)
        self.img2 = make_image(image_file="tests/sit_2.jpg", image_width=800, image_height=600, is_validated=True)
        self.img3 = make_image(image_file="tests/sit_3.jpg", image_width=800, image_height=600, is_validated=True)
        self.img4 = make_image(image_file="tests/sit_4.jpg", image_width=800, image_height=600, is_validated=True)
        self.roi1 = make_beetle(image=self.img1, taxon=self.t_affinis, bbox="validated", aspect="dorsal")
        self.roi2 = make_beetle(image=self.img2, taxon=self.t_ferr, bbox="validated", aspect="lateral")
        self.roi3 = make_beetle(image=self.img3, taxon=self.t_plat, bbox="validated", aspect="")
        self.roi4 = make_beetle(image=self.img4, taxon=self.t_affinis, bbox="validated", aspect="dorsal+lateral")
        self.other = User.objects.create_user("sitting_other", password="pw")
        self.client.force_login(self.user)

    def test_aspect_sitting_review_shows_right_partial_wrong_open_with_crops_and_owner_isolation(self):
        base = timezone.now().replace(microsecond=0) - timedelta(minutes=5)
        a1 = OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi1, kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal", choice="dorsal", correct=True, points=2.0, answered_at=base,
        )
        a2 = OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi4, kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal+lateral", choice="dorsal", correct=True, points=1.0, answered_at=base + timedelta(seconds=10),
        )
        a3 = OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi2, kind=OrientGameAnswer.Kind.CHECK,
            expected="lateral", choice="ventral", correct=False, points=-4.5, answered_at=base + timedelta(seconds=20),
        )
        a4 = OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi3, kind=OrientGameAnswer.Kind.OPEN,
            expected="", choice="ventral", correct=None, points=1.0, answered_at=base + timedelta(seconds=30),
        )

        hist = self.client.get(reverse("game_history") + "?game=orient")
        self.assertEqual(hist.status_code, 200)
        sessions = list(hist.context["sessions"])
        self.assertEqual(len(sessions), 1)
        review_url = sessions[0].review_url
        self.assertIsNotNone(review_url)
        self.assertIn(reverse("game_sitting_review", args=["orient", a1.pk]), review_url)
        self.assertNotIn('data-testid="session-header-static"', hist.content.decode("utf-8"))

        res = self.client.get(review_url)
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        self.assertNotIn("&larr;", html)
        self.assertNotIn(">Keep playing</a>", html)
        self.assertNotIn(">My performance</a>", html)
        self.assertNotIn("orientation", _visible_copy(html).lower())
        self.assertIn('data-testid="loss-mode-orient"', html)
        self.assertNotIn('data-testid="loss-bar-orient"', html)

        items = _extract_json_script(html, "feedback-data")
        self.assertEqual(len(items), 4)
        self.assertEqual([it["verdict"] for it in items], ["right", "partly", "wrong", None])
        self.assertEqual(items[3]["status_label"], "Submitted for review")
        for row, item in zip((a1, a2, a3, a4), items):
            self.assertIn(reverse("orient_game_crop", args=[row.pk, "small"]), item["orient"]["crop_small"])
            self.assertIn(reverse("orient_game_crop", args=[row.pk, "large"]), item["orient"]["crop_large"])

        # Strict owner isolation: another user gets 404 on sitting review AND crop
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(review_url).status_code, 404)
        self.assertEqual(self.client.get(reverse("orient_game_crop", args=[a1.pk, "small"])).status_code, 404)

        # Anonymous user redirects to login
        self.client.logout()
        self.assertEqual(self.client.get(review_url).status_code, 302)

        # Invalid mode returns 404
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("game_sitting_review", args=["bogus", a1.pk])).status_code, 404)

    def test_morph_locate_and_morph_pair_sittings_render_pins_tiles_and_crops(self):
        base = timezone.now().replace(microsecond=0) - timedelta(minutes=4)
        MorphPartConsensus.objects.create(
            beetle_id=str(self.roi1.id), subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum", x=0.45, y=0.35, settled=True, curator_verified=False, n_pins=4,
        )
        ml_hit = MorphGameAnswer.objects.create(
            player=self.user, question="sit-ml-1", format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SETTLED, subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="pronotum", beetle_id=str(self.roi1.id),
            shown={"mode": "pin", "body_part_display": "pronotum", "species_name": "Xyleborus affinis"},
            pin_x=0.46, pin_y=0.34, pin_hit=True, pin_check=True,
            choice=MorphGameAnswer.Choice.MATCH, right=True, points=5.0, answered_at=base,
        )
        ml_open = MorphGameAnswer.objects.create(
            player=self.user, question="sit-ml-2", format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL, subject=f"species:{self.t_ferr.valid_species_id}",
            body_part="scutellum", beetle_id=str(self.roi2.id),
            shown={"mode": "pin", "body_part_display": "scutellum", "species_name": "Xyleborus ferrugineus"},
            pin_x=0.51, pin_y=0.48, pin_hit=None, pin_check=False,
            choice=MorphGameAnswer.Choice.MATCH, right=None, points=3.0, answered_at=base + timedelta(seconds=10),
        )
        mp_row = MorphGameAnswer.objects.create(
            player=self.user, question="sit-mp-1", format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SURE, subject=f"species:{self.t_affinis.valid_species_id}",
            body_part="elytra",
            shown={
                "body_part_display": "elytra",
                "character_label": "declivity",
                "recorded_state": "steeply sloped",
                "target_slots": [0, 2],
                "picked_slots": [0],
                "not_visible_slots": [3],
                "slots": [
                    {"beetle_id": str(self.roi1.id), "species_id": self.t_affinis.valid_species_id, "species_name": "Xyleborus affinis", "state": "steeply sloped"},
                    {"beetle_id": str(self.roi2.id), "species_id": self.t_ferr.valid_species_id, "species_name": "Xyleborus ferrugineus", "state": "rounded"},
                    {"beetle_id": str(self.roi3.id), "species_id": self.t_plat.valid_species_id, "species_name": "Platypus cylindrus", "state": "steeply sloped"},
                    {"beetle_id": str(self.roi4.id), "species_id": self.t_affinis.valid_species_id, "species_name": "Xyleborus affinis", "state": "flat"},
                ],
            },
            choice=MorphGameAnswer.Choice.MATCH, right=True, points=10.0,
            answered_at=base + timedelta(seconds=20),
        )

        # Unfiltered History merges both morph modes into one standalone sitting with clickable review URL
        hist_all = self.client.get(reverse("game_history"))
        sessions = list(hist_all.context["sessions"])
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].games_label, "2 game types")
        review_all = self.client.get(sessions[0].review_url)
        self.assertEqual(review_all.status_code, 200)
        items = _extract_json_script(review_all.content.decode("utf-8"), "feedback-data")
        self.assertEqual([it["mode"] for it in items], ["morph_locate", "morph_locate", "morph_pair"])

        # Morphology Map items include crop URLs, user pins, consensus pin, and In review status
        self.assertIn(reverse("morph_game_crop", args=[ml_hit.pk, 0, "small"]), items[0]["morph_locate"]["crop_small"])
        self.assertEqual(items[0]["morph_locate"]["user_pin"], {"x": 0.46, "y": 0.34})
        self.assertAlmostEqual(items[0]["morph_locate"]["consensus_pin"]["x"], 0.45)
        self.assertEqual(items[0]["verdict"], "right")
        self.assertIn(reverse("morph_game_crop", args=[ml_open.pk, 0, "small"]), items[1]["morph_locate"]["crop_small"])
        self.assertIsNone(items[1]["verdict"])
        self.assertEqual(items[1]["status_label"], "Submitted for review")

        # Morphology Picker item includes all 4 crop URLs and Match / Your pick / Missed / Not visible flags
        self.assertEqual(items[2]["verdict"], "partly")
        tiles = items[2]["morph_pair"]["tiles"]
        self.assertEqual(len(tiles), 4)
        for idx, t in enumerate(tiles):
            self.assertIn(reverse("morph_game_crop", args=[mp_row.pk, idx, "small"]), t["crop_small"])
        self.assertTrue(tiles[0]["is_target"] and tiles[0]["is_mine"] and not tiles[0]["is_missed"])
        self.assertTrue(tiles[2]["is_target"] and not tiles[2]["is_mine"] and tiles[2]["is_missed"])
        self.assertTrue(tiles[3]["is_not_visible"])

        # Mode-filtered History links to ?game=morph_pair and renders "Show all" banner
        hist_mp = self.client.get(reverse("game_history") + "?game=morph_pair")
        mp_url = list(hist_mp.context["sessions"])[0].review_url
        res_mp = self.client.get(mp_url)
        self.assertEqual(res_mp.status_code, 200)
        mp_only_items = _extract_json_script(res_mp.content.decode("utf-8"), "feedback-data")
        self.assertEqual([it["mode"] for it in mp_only_items], ["morph_pair"])

    def test_fact_check_sitting_review_renders_mcq_citation_and_sanitizes_unsafe_links(self):
        base = timezone.now().replace(microsecond=0) - timedelta(minutes=3)
        f1 = FactGameAnswer.objects.create(
            player=self.user, question="sit-fc-1", round=1, source_shown=True,
            kind=FactGameAnswer.Kind.SETTLED, subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts", predicate="has_host", source_id="src:fc-1",
            shown={
                "name": "Xyleborus affinis",
                "citation": "Doe (2024) Scolytinae Hosts.",
                "where": "Table 2",
                "link": "https://example.org/doe-2024",
                "style": "mcq",
                "candidate_index": 0,
                "picked_index": 1,
                "options": [
                    {"species": "Xyleborus affinis", "section": "hosts", "predicate": "has_host", "value": "Pinus sylvestris"},
                    {"species": "Xyleborus affinis", "section": "hosts", "predicate": "has_host", "value": "Quercus robur"},
                ],
            },
            choice=FactGameAnswer.Choice.WRONG_OPT, picked="Quercus robur",
            proof=False, right=False, points=-15.0, answered_at=base,
        )
        FactGameAnswer.objects.create(
            player=self.user, question="sit-fc-2", round=1, source_shown=True,
            kind=FactGameAnswer.Kind.REAL, subject=f"species:{self.t_ferr.valid_species_id}",
            section="places", predicate="occurs_in", source_id="src:fc-2",
            shown={
                "name": "Xyleborus ferrugineus",
                "citation": "Unsafe link test",
                "where": "",
                "link": "javascript:alert(1)",
                "statement": {"text": "Brazil"},
            },
            choice=FactGameAnswer.Choice.YES, proof=None, right=None, points=0.0,
            answered_at=base + timedelta(seconds=10),
        )

        hist = self.client.get(reverse("game_history") + "?game=source")
        review_url = list(hist.context["sessions"])[0].review_url
        self.assertIn(reverse("game_sitting_review", args=["source", f1.pk]), review_url)

        res = self.client.get(review_url)
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        self.assertIn('data-testid="loss-mode-source"', html)
        self.assertNotIn('data-testid="loss-bar-source"', html)
        items = _extract_json_script(html, "feedback-data")
        self.assertEqual(len(items), 2)

        # MCQ item renders options with mine/is_candidate and valid https link
        self.assertEqual(items[0]["verdict"], "wrong")
        self.assertTrue(items[0]["fact"]["is_mcq"])
        self.assertEqual(items[0]["fact"]["source_link"], "https://example.org/doe-2024")
        opts = items[0]["fact"]["mcq_options"]
        self.assertTrue(opts[0]["is_candidate"])
        self.assertTrue(opts[1]["mine"])

        # Open item stays Submitted for review and strips javascript: link completely
        self.assertIsNone(items[1]["verdict"])
        self.assertEqual(items[1]["status_label"], "Submitted for review")
        self.assertEqual(items[1]["fact"]["source_link"], "")
        self.assertNotIn("javascript:alert", html)

    def test_game_history_switch_controls_sitting_review_and_crops_work_without_game_play(self):
        ans = OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi1, kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal", choice="dorsal", correct=True, points=2.0,
            answered_at=timezone.now(),
        )
        url = reverse("game_sitting_review", args=["orient", ans.pk])

        # Revoking GAME_HISTORY blocks sitting review with 403
        access_switches.set_person(
            self.user, {areas.GAME_HISTORY: TAKEN}, self.superuser, access_switches.ACCOUNT,
        )
        try:
            self.client.force_login(User.objects.get(pk=self.user.pk))
            self.assertEqual(self.client.get(url).status_code, 403)
        finally:
            access_switches.set_person(
                self.user, {areas.GAME_HISTORY: EVERYONE}, self.superuser, access_switches.ACCOUNT,
            )

        # Revoking GAME_PLAY while keeping GAME_HISTORY still allows reviewing own history + crops
        access_switches.set_person(
            self.user, {areas.GAME_PLAY: TAKEN}, self.superuser, access_switches.ACCOUNT,
        )
        try:
            self.client.force_login(User.objects.get(pk=self.user.pk))
            self.assertEqual(self.client.get(url).status_code, 200)
            with mock.patch("beetlesgallery.beetles_app.game_crops.ensure", return_value=None):
                # Reaches crop logic (404 "No crop", NOT 403 forbidden!)
                self.assertEqual(self.client.get(reverse("orient_game_crop", args=[ans.pk, "small"])).status_code, 404)
        finally:
            access_switches.set_person(
                self.user, {areas.GAME_PLAY: EVERYONE}, self.superuser, access_switches.ACCOUNT,
            )

    def test_history_sessions_open_in_new_tab_and_show_start_and_end_time(self):
        # 1. Classic round spanning 12 minutes at midday (deterministic same-day span)
        midday = timezone.localtime().replace(hour=14, minute=20, second=0, microsecond=0) - timedelta(days=1)
        end_classic = midday
        start_classic = end_classic - timedelta(minutes=12)
        rnd = GameRound.objects.create(
            player=self.user,
            mode="classify",
            finished_at=end_classic,
            items=[{"a": str(self.roi1.id), "b": None, "check": True}],
        )
        GameRound.objects.filter(pk=rnd.pk).update(started_at=start_classic)
        ans = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="classify", index=0, roi=self.roi1, is_check=True,
            ref_subfamily="Scolytinae", ref_tribe="Xyleborini", ref_genus="Xyleborus", ref_species="affinis",
            correct_subfamily=True, correct_tribe=True, correct_genus=True, correct_species=True,
            **AFFINIS,
        )
        GameAnswer.objects.filter(pk=ans.pk).update(answered_at=start_classic + timedelta(minutes=5))
        game_scoring.score_new_answer(ans)

        # 2. Standalone Aspect sitting spanning 8 minutes earlier that day (outside merge window)
        start_orient = start_classic - timedelta(hours=2)
        end_orient = start_orient + timedelta(minutes=8)
        o1 = OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi1, kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal", choice="dorsal", correct=True, points=2.0,
            answered_at=start_orient,
        )
        OrientGameAnswer.objects.create(
            player=self.user, beetle=self.roi2, kind=OrientGameAnswer.Kind.CHECK,
            expected="lateral", choice="lateral", correct=True, points=2.0,
            answered_at=end_orient,
        )

        hist_res = self.client.get(reverse("game_history") + "?day=all")
        self.assertEqual(hist_res.status_code, 200)
        hist_html = hist_res.content.decode("utf-8")

        # Session links open in a new tab with rel="noopener"
        classic_url = reverse("game_round_review", args=[rnd.id])
        orient_url = reverse("game_sitting_review", args=["orient", o1.pk])
        self.assertIn(f'href="{classic_url}" target="_blank" rel="noopener"', hist_html)
        self.assertIn(f'href="{orient_url}" target="_blank" rel="noopener"', hist_html)

        # Start and end times render on both History and the opened review tabs
        sc_loc, ec_loc = timezone.localtime(start_classic), timezone.localtime(end_classic)
        so_loc, eo_loc = timezone.localtime(start_orient), timezone.localtime(end_orient)
        self.assertIn(f'data-testid="session-time">{sc_loc.strftime("%H:%M")} to {ec_loc.strftime("%H:%M")}</span>', hist_html)
        self.assertIn(f'data-testid="session-time">{so_loc.strftime("%H:%M")} to {eo_loc.strftime("%H:%M")}</span>', hist_html)

        classic_review = self.client.get(classic_url).content.decode("utf-8")
        orient_review = self.client.get(orient_url).content.decode("utf-8")
        self.assertIn(f"{sc_loc.strftime('%H:%M')} to {ec_loc.strftime('%H:%M')}", classic_review)
        self.assertIn(f"{so_loc.strftime('%H:%M')} to {eo_loc.strftime('%H:%M')}", orient_review)
