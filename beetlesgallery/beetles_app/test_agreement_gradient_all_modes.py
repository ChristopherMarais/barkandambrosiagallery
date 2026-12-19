"""Tests for unified agreement crediting and smooth red-to-grey-to-green result dots across all 8 game modes."""
import json
import re
import shutil
import subprocess
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from beetlesgallery.beetles_app import (
    fact_game,
    fact_game_scores,
    game_agreement,
    game_answer_review,
    game_history_rounds,
    game_history_unified,
    game_reference,
    game_scoring,
    game_session_review,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.models import (
    AnswerPoints,
    GameAnswer,
    GameRound,
    ModelPrediction,
)
from beetlesgallery.beetles_app.morph_game_models import (
    MorphGameAnswer,
    MorphGamePlayer,
)
from beetlesgallery.beetles_app.orient_game_models import (
    OrientGameAnswer,
    OrientGamePlayer,
)
from beetlesgallery.beetles_app.test_fact_game import BONUS, SCHEDL, WORK, ReadingCase
from beetlesgallery.beetles_app.test_game import AFFINIS, FERR, FeedbackCase
from beetlesgallery.beetles_app.test_game_scoring import PLAT, ScoringCase

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
STATIC_CSS = BASE / "static" / "css"
HSL_RE = re.compile(r"^hsl\(\s*(\d+)\s*,\s*(\d+)%\s*,\s*(\d+)%\s*\)$")


def _parse_hsl(color_str):
    match = HSL_RE.match(color_str or "")
    if not match:
        raise AssertionError(f"Expected hsl(H, S%, L%) color, got {color_str!r}")
    return tuple(int(part) for part in match.groups())


def _extract_js_function(script_text, name):
    marker = f"function {name}("
    start = script_text.index(marker)
    brace_start = script_text.index("{", start)
    depth = 0
    for idx in range(brace_start, len(script_text)):
        ch = script_text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return script_text[start : idx + 1]
    raise AssertionError(f"Unclosed function {name}")


class GameAgreementPureTests(SimpleTestCase):
    """Pure unit tests for shared agreement math, progressive crediting, and red-grey-green gradient."""

    def test_agreement_balance_score_and_credit_properties(self):
        self.assertEqual(game_agreement.agreement_balance(0, 0), 0.0)
        self.assertIsNone(game_agreement.agreement_score(0, 0))
        self.assertEqual(game_agreement.agreement_credit(10.0, 0, 0), 0.0)

        # Pure disagreement never deducts points
        self.assertLess(game_agreement.agreement_balance(0, 3), 0.0)
        self.assertLess(game_agreement.agreement_score(0, 3), 0.5)
        self.assertEqual(game_agreement.agreement_credit(10.0, 0, 3), 0.0)

        # Progressive agreement credit increases monotonically and stays capped below full consensus bonus
        c1 = game_agreement.agreement_credit(10.0, 1.0, 0.0)
        c2 = game_agreement.agreement_credit(10.0, 2.0, 0.0)
        c3 = game_agreement.agreement_credit(10.0, 10.0, 0.0)
        self.assertGreater(c1, 0.0)
        self.assertGreater(c2, c1)
        self.assertGreater(c3, c2)
        self.assertLess(c3, 6.0)
        self.assertEqual(c1, 3.0)  # 10 * 0.6 * (1 / 2)
        self.assertEqual(c2, 4.0)  # 10 * 0.6 * (2 / 3)

    def test_gradient_color_is_smooth_red_grey_green_and_never_orange(self):
        # None falls back to CSS neutral grey; 0.5 renders explicit pure neutral grey (0% saturation)
        self.assertEqual(game_agreement.gradient_color(None), "")
        h, s, l = _parse_hsl(game_agreement.gradient_color(0.5))
        self.assertEqual(s, 0)
        self.assertEqual(l, 53)
        self.assertIn(h, (0, 142))

        self.assertEqual(game_agreement.gradient_color(1.0), game_agreement.VIBRANT_GREEN)
        self.assertEqual(game_agreement.gradient_color(0.0), game_agreement.VIBRANT_RED)

        # Continuity around 0.5: saturation approaches 0 smoothly from both sides
        h_lo, s_lo, _ = _parse_hsl(game_agreement.gradient_color(0.49))
        h_hi, s_hi, _ = _parse_hsl(game_agreement.gradient_color(0.51))
        self.assertEqual(h_lo, 0)
        self.assertEqual(h_hi, 142)
        self.assertLessEqual(s_lo, 3)
        self.assertLessEqual(s_hi, 3)

        # Monotonic saturation on both halves and never orange hues
        prev_s = 0
        for step in range(51, 101):
            h, s, _ = _parse_hsl(game_agreement.gradient_color(step / 100.0))
            self.assertEqual(h, 142)
            self.assertGreaterEqual(s, prev_s)
            prev_s = s
        prev_s = 0
        for step in range(49, -1, -1):
            h, s, _ = _parse_hsl(game_agreement.gradient_color(step / 100.0))
            self.assertEqual(h, 0)
            self.assertGreaterEqual(s, prev_s)
            prev_s = s

    def test_pair_morph_pin_and_grid_truth_colors(self):
        # PAIR_DEPTH scale: -1 = different subfamilies, 0 = subfamily, 1 = tribe, 2 = genus, 3 = species
        self.assertEqual(game_agreement.pair_truth_color(3, 3), game_agreement.VIBRANT_GREEN)
        self.assertEqual(game_agreement.pair_truth_color(-1, 3), game_agreement.VIBRANT_RED)
        # Cautious true rung (same genus when same species) is softer green than exact match
        h_cautious, s_cautious, _ = _parse_hsl(game_agreement.pair_truth_color(2, 3))
        self.assertEqual(h_cautious, 142)
        self.assertGreater(s_cautious, 0)
        self.assertLess(s_cautious, 71)
        # Over-claiming by 1 rung (claimed species when same genus) is softer red than claiming species on different subfamilies
        h_near, s_near, _ = _parse_hsl(game_agreement.pair_truth_color(3, 2))
        h_far, s_far, _ = _parse_hsl(game_agreement.pair_truth_color(3, -1))
        self.assertEqual(h_near, 0)
        self.assertEqual(h_far, 0)
        self.assertLess(s_near, s_far)

        # Morphology pin proximity gradient: dead center greener than rim hit; near miss softer red than far miss
        _, s_center, _ = _parse_hsl(game_agreement.morph_pin_truth_color(0.5, 0.5, 0.5, 0.5, 0.14, True))
        _, s_rim, _ = _parse_hsl(game_agreement.morph_pin_truth_color(0.63, 0.5, 0.5, 0.5, 0.14, True))
        self.assertGreater(s_center, s_rim)
        _, s_near_miss, _ = _parse_hsl(game_agreement.morph_pin_truth_color(0.65, 0.5, 0.5, 0.5, 0.14, False))
        _, s_far_miss, _ = _parse_hsl(game_agreement.morph_pin_truth_color(0.98, 0.5, 0.5, 0.5, 0.14, False))
        self.assertLess(s_near_miss, s_far_miss)

        # Grid F1 verdict color: perfect green, balanced grey, wrong red
        self.assertEqual(game_agreement.grid_verdict_color(2, 2, 0), game_agreement.VIBRANT_GREEN)
        self.assertEqual(game_agreement.grid_verdict_color(0, 2, 2), game_agreement.VIBRANT_RED)
        _, s_bal, _ = _parse_hsl(game_agreement.grid_verdict_color(1, 2, 1))
        self.assertEqual(s_bal, 0)

    def test_js_select_verdict_color_matches_python_and_css_removes_orange(self):
        for css_name in ("input.css", "style.css"):
            css = (STATIC_CSS / css_name).read_text(encoding="utf-8")
            partly_matches = re.findall(r"\.rv-verdict\.partly\s*\{[^}]*\}", css)
            self.assertTrue(partly_matches, f"Missing .rv-verdict.partly in {css_name}")
            for block in partly_matches:
                self.assertNotIn("#f97316", block)

        node = shutil.which("node")
        if not node:
            return
        for tpl_name in ("game_play.html", "game_round_review.html"):
            html = (TEMPLATES / tpl_name).read_text(encoding="utf-8")
            fn_src = _extract_js_function(html, "selectVerdictColor")
            script = (
                fn_src
                + "\nconst cases = [[2,2,0],[1,2,0],[1,2,1],[1,2,3],[0,2,2]];"
                + "\nconsole.log(JSON.stringify(cases.map(([r,m,w]) => "
                + "selectVerdictColor({mode:'select', grid:{right:r, members:m, wrong:w}}))));"
            )
            res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
            js_colors = json.loads(res.stdout)
            py_colors = [
                game_agreement.grid_verdict_color(r, m, w)
                for r, m, w in [(2, 2, 0), (1, 2, 0), (1, 2, 1), (1, 2, 3), (0, 2, 2)]
            ]
            self.assertEqual(js_colors, py_colors, f"Mismatch between JS and Python in {tpl_name}")


class SimilarityAgreementAndGradientTests(ScoringCase):
    """Unvalidated Similarity pairs credit agreement (including different subfamily) and reference answers, with gradient dots."""

    def test_unvalidated_similarity_different_subfamily_earns_agreement_credit(self):
        strong = self.strong("sim_expert")
        a = self.roi(self.t_affinis, validated=False)
        b = self.roi(self.t_plat, validated=True)

        # Strong judge names the open beetle as Scolytinae (different subfamily from validated partner Platypodinae)
        self.answer(strong, a, AFFINIS, check=False)
        ans = self.answer(self.user, a, mode="pair", roi_b=b, pair="different", check=False)
        ap = self.points(ans)
        self.assertEqual(ap.basis, AnswerPoints.Basis.CONSENSUS)
        self.assertGreater(ap.points, 0.0)
        self.assertLessEqual(ap.points, game_scoring.PAIR_POINTS[-1] * 0.6)

        # Disagreement on unvalidated pair never penalizes
        other = self.player("sim_disagree")
        dis_ans = self.answer(other, a, mode="pair", roi_b=b, pair="species", check=False)
        dis_ap = self.points(dis_ans)
        self.assertEqual(dis_ap.points, 0.0)

    @override_settings(
        GAME_TRUST_MIN_JUDGED=3,
        GAME_TRUST_MIN_ACCURACY=0.9,
        GAME_RATER_MIN_JUDGED=3,
        GAME_REF_MODEL_MIN_CONFIDENCE=0.9,
    )
    def test_unvalidated_similarity_credits_against_trusted_reference(self):
        # Give model m1 a verified track record for Scolytinae / Xyleborini / Xyleborus
        for _ in range(3):
            v_roi = self.roi(self.t_affinis, validated=True)
            ModelPrediction.objects.create(
                roi=v_roi,
                valid_species_id=self.t_affinis.valid_species_id,
                taxon=self.t_affinis,
                confidence=0.96,
                model_name="m1",
                rank_confidence={
                    "subfamily": {"value": "Scolytinae", "confidence": 0.98},
                    "tribe": {"value": "Xyleborini", "confidence": 0.98},
                    "genus": {"value": "Xyleborus", "confidence": 0.97},
                },
            )
        cache.delete(game_reference.PRECISION_CACHE)

        # Open beetle a paired with validated partner b of the same genus (Xyleborus)
        a = self.roi(self.t_affinis, validated=False)
        b = self.roi(self.t_ferr, validated=True)
        ModelPrediction.objects.create(
            roi=a,
            valid_species_id=self.t_affinis.valid_species_id,
            taxon=self.t_affinis,
            confidence=0.96,
            model_name="m1",
            rank_confidence={
                "subfamily": {"value": "Scolytinae", "confidence": 0.98},
                "tribe": {"value": "Xyleborini", "confidence": 0.98},
                "genus": {"value": "Xyleborus", "confidence": 0.97},
            },
        )

        # Matching trusted reference (same genus) earns positive reference credit capped at 60%
        match_ans = self.answer(self.user, a, mode="pair", roi_b=b, pair="genus", check=False)
        match_ap = self.points(match_ans)
        self.assertEqual(match_ap.basis, AnswerPoints.Basis.CONSENSUS)
        self.assertIn("reference", match_ap.detail)
        self.assertGreater(match_ap.points, 0.0)
        self.assertLessEqual(match_ap.points, game_scoring.PAIR_POINTS[2] * 0.6 + 1e-6)

        # Wrong relative to reference on unvalidated pair never loses points
        wrong_ans = self.answer(self.player("sim_wrong_ref"), a, mode="pair", roi_b=b, pair="different", check=False)
        wrong_ap = self.points(wrong_ans)
        self.assertGreaterEqual(wrong_ap.points, 0.0)

    def test_similarity_review_and_history_expose_gradient_colors(self):
        strong = self.strong("sim_rev_expert")
        a = self.roi(self.t_affinis, validated=False)
        b = self.roi(self.t_ferr, validated=True)
        self.answer(strong, a, AFFINIS, check=False)

        agree_ans = self.answer(self.user, a, mode="pair", roi_b=b, pair="genus", check=False)
        self.points(agree_ans)
        item_open = {"mode": "pair", "a": str(a.id), "b": str(b.id), "check": False}
        rev_agree = game_answer_review.review(agree_ans, item_open)
        self.assertGreater(rev_agree["agreement_score"], 0.5)
        h_a, s_a, _ = _parse_hsl(rev_agree["verdict_color"])
        self.assertEqual(h_a, 142)
        self.assertGreater(s_a, 0)

        disagree_ans = self.answer(self.player("sim_rev_dis"), a, mode="pair", roi_b=b, pair="different", check=False)
        self.points(disagree_ans)
        rev_dis = game_answer_review.review(disagree_ans, item_open)
        self.assertLess(rev_dis["agreement_score"], 0.5)
        h_d, s_d, _ = _parse_hsl(rev_dis["verdict_color"])
        self.assertEqual(h_d, 0)
        self.assertGreater(s_d, 0)

        # Validated pair: exact match green vs 1 step over-claim soft red
        va = self.roi(self.t_affinis, validated=True)
        vb = self.roi(self.t_ferr, validated=True)
        item_val = {"mode": "pair", "a": str(va.id), "b": str(vb.id), "check": True}
        exact = self.answer(self.user, va, mode="pair", roi_b=vb, pair="genus", check=True)
        self.points(exact)
        near = self.answer(self.user, va, mode="pair", roi_b=vb, pair="species", check=True)
        self.points(near)
        self.assertEqual(game_answer_review.review(exact, item_val)["verdict_color"], game_agreement.VIBRANT_GREEN)
        h_n, s_n, _ = _parse_hsl(game_answer_review.review(near, item_val)["verdict_color"])
        self.assertEqual(h_n, 0)
        self.assertLess(s_n, 84)


class ClassicModesGradientReviewTests(ScoringCase):
    """Naming, Odd One Out, and Find Them All all expose smooth agreement gradient colors when unvalidated."""

    def _grid_answer(self, player, mode, rois, chosen_indices, *, check=False, group=None):
        grp = group or {"subfamily": "Scolytinae", "tribe": "Xyleborini", "genus": "Xyleborus"}
        tile_ids = [str(r.id) for r in rois]
        item = {"mode": mode, "tiles": tile_ids, "rank": "genus", "group": grp, "check": check}
        rnd = GameRound.objects.create(player=player, mode=mode, items=[item])
        ans = GameAnswer.objects.create(
            round=rnd,
            player=player,
            mode=mode,
            index=0,
            roi=rois[chosen_indices[0]],
            is_check=check,
            tiles=tile_ids,
            picks=list(chosen_indices),
            grid_rank="genus",
            grid_group=grp,
        )
        return ans, item

    def test_naming_unvalidated_agreement_gradient_in_review_and_history(self):
        strong = self.strong("name_expert")
        roi = self.roi(self.t_affinis, validated=False)
        self.answer(strong, roi, AFFINIS, check=False)

        agree = self.answer(self.user, roi, AFFINIS, check=False)
        disagree = self.answer(self.player("name_dis"), roi, PLAT, check=False)
        alone_roi = self.roi(self.t_ferr, validated=False)
        alone = self.answer(self.user, alone_roi, FERR, check=False)
        game_scoring.recompute([strong.id, self.user.id, disagree.player_id])

        item_roi = {"mode": "classify", "a": str(roi.id), "b": None, "check": False}
        item_alone = {"mode": "classify", "a": str(alone_roi.id), "b": None, "check": False}
        rev_agree = game_answer_review.review(agree, item_roi)
        rev_dis = game_answer_review.review(disagree, item_roi)
        rev_alone = game_answer_review.review(alone, item_alone)

        self.assertEqual(_parse_hsl(rev_agree["verdict_color"])[0], 142)
        self.assertGreater(_parse_hsl(rev_agree["verdict_color"])[1], 0)
        self.assertEqual(_parse_hsl(rev_dis["verdict_color"])[0], 0)
        self.assertGreater(_parse_hsl(rev_dis["verdict_color"])[1], 0)
        self.assertEqual(rev_alone["verdict_color"], "")

        # History round rows carry the same verdict_color
        agree.round.finished_at = timezone.now()
        agree.round.save(update_fields=["finished_at"])
        hist_rows = game_history_rounds.rows_by_round([agree])[agree.round.pk]
        self.assertEqual(hist_rows[0]["verdict_color"], rev_agree["verdict_color"])

    def test_odd_and_select_unvalidated_agreement_gradient(self):
        strong = self.strong("grid_expert")
        rois = [self.roi(self.t_affinis, validated=False) for _ in range(4)]

        # Strong judge names rois[0] as Platypus (NOT Xyleborus) and rois[2] as Xyleborus
        self.answer(strong, rois[0], PLAT, check=False)
        self.answer(strong, rois[2], AFFINIS, check=False)

        # Odd One Out asking "odd one outside Xyleborus": picking rois[0] agrees, picking rois[2] disagrees
        odd_agree, odd_item = self._grid_answer(self.user, "odd", rois, [0], check=False)
        odd_dis, odd_dis_item = self._grid_answer(self.player("odd_dis"), "odd", rois, [2], check=False)

        # Find Them All asking "tap every Xyleborus": tapping rois[2] agrees, tapping rois[0] disagrees
        sel_agree, sel_item = self._grid_answer(self.user, "select", rois, [2], check=False)
        sel_dis, sel_dis_item = self._grid_answer(self.player("sel_dis"), "select", rois, [0], check=False)

        game_scoring.recompute([strong.id, self.user.id, odd_dis.player_id, sel_dis.player_id])

        for label, a_ans, a_item, d_ans, d_item in (
            ("odd", odd_agree, odd_item, odd_dis, odd_dis_item),
            ("select", sel_agree, sel_item, sel_dis, sel_dis_item),
        ):
            rev_a = game_answer_review.review(a_ans, a_item)
            rev_d = game_answer_review.review(d_ans, d_item)
            self.assertEqual(_parse_hsl(rev_a["verdict_color"])[0], 142, f"{label} agree should be green-tinted")
            self.assertGreater(_parse_hsl(rev_a["verdict_color"])[1], 0)
            self.assertEqual(_parse_hsl(rev_d["verdict_color"])[0], 0, f"{label} disagree should be red-tinted")
            self.assertGreater(_parse_hsl(rev_d["verdict_color"])[1], 0)


class AspectAgreementAndGradientTests(FeedbackCase):
    """Aspect credits open photos progressively by agreement (anti-farming) and renders gradient dots everywhere."""

    def _make_player(self, name, *, proven=False, checks=0):
        user = get_user_model().objects.create_user(name, password="pw")
        n_checks = max(checks, 12 if proven else 0)
        if n_checks:
            for _ in range(n_checks):
                chk_roi = self.roi(self.t_affinis, validated=True)
                OrientGameAnswer.objects.create(
                    player=user,
                    beetle=chk_roi,
                    kind=OrientGameAnswer.Kind.CHECK,
                    expected="dorsal",
                    choice="dorsal",
                    correct=True,
                    points=2.0,
                    answered_at=timezone.now(),
                )
            from beetlesgallery.beetles_app import orient_game_scores
            orient_game_scores.count_again([user.pk])
        else:
            OrientGamePlayer.objects.update_or_create(
                player=user,
                defaults={"proven": False, "checks": 0, "checks_right": 0},
            )
        return user

    def _open_roi(self):
        roi = self.roi(self.t_affinis, validated=False)
        roi.aspect = ""
        roi.save(update_fields=["aspect"])
        return roi

    def _vote(self, player, roi, choice):
        row = OrientGameAnswer.objects.create(
            player=player,
            beetle=roi,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
        )
        ans, _ = orient_game.answer(player, row.pk, choice)
        return ans

    def test_aspect_open_agreement_credit_anti_farming_and_gradient_dot(self):
        roi = self._open_roi()
        roi_af = self._open_roi()
        p1 = self._make_player("asp_p1", proven=True)
        # Rated reliable (5 checks >= RELIABLE_GRACE, below PROVEN_MIN_CHECKS=8) so 2 votes stay unsettled (no auto-apply)
        rel = self._make_player("asp_rel", proven=False, checks=5)
        dis = self._make_player("asp_dis", proven=False, checks=5)
        newcomer = self._make_player("asp_new", proven=False)

        # 1. Anti-farming on roi_af: unrated newcomer agreeing gives 0 early credit to p1, while newcomer agrees with proven p1
        r_af_p1 = self._vote(p1, roi_af, "dorsal")
        self.assertEqual(r_af_p1.points, 1.0)
        r_af_new = self._vote(newcomer, roi_af, "dorsal")
        self.assertEqual(r_af_new.points, 1.45)  # 1.0 + 1.5 * 0.6 * (1 / 2)
        r_af_p1.refresh_from_db()
        self.assertEqual(r_af_p1.points, 1.0)

        # 2. First voter alone on roi gets base +1.0 pt and CSS neutral grey dot (verdict_color == "")
        r1 = self._vote(p1, roi, "dorsal")
        self.assertEqual(r1.points, 1.0)
        res1 = orient_game.result(r1)
        self.assertEqual(res1["verdict_color"], "")
        html1 = render_to_string("beetles/includes/orient_game_result.html", {"r": res1})
        self.assertIn('data-testid="og-verdict-dot"', html1)

        # 3. Second rated-reliable player agreeing gives progressive early credit to BOTH (still unsettled, < 2.5)
        r2 = self._vote(rel, roi, "dorsal")
        r1.refresh_from_db()
        self.assertEqual(r2.points, 1.45)  # 1.0 + 1.5 * 0.6 * (1.0 / 2.0)
        self.assertEqual(r1.points, 1.39)  # 1.0 + round(1.5 * 0.6 * (0.75 / 1.75), 2) retroactively updated!
        res2 = orient_game.result(r2)
        self.assertEqual(res2["verdict"], "open")
        self.assertEqual(_parse_hsl(res2["verdict_color"])[0], 142)
        self.assertGreater(_parse_hsl(res2["verdict_color"])[1], 0)
        self.assertIn("early credit", res2["detail"].lower())
        html2 = render_to_string("beetles/includes/orient_game_result.html", {"r": res2})
        self.assertIn(res2["verdict_color"], html2)

        # 4. Disagreement on open photo never loses points, and shows red-tinted dot
        r_dis = self._vote(dis, roi, "ventral")
        self.assertEqual(r_dis.points, 1.0)
        res_dis = orient_game.result(r_dis)
        self.assertEqual(_parse_hsl(res_dis["verdict_color"])[0], 0)
        self.assertGreater(_parse_hsl(res_dis["verdict_color"])[1], 0)

        # 5. History row and full Round Review carry the exact live gradient dot color (after dis voted)
        res2_after = orient_game.result(r2)
        hist_row = game_history_unified.orient_row(r2)
        self.assertEqual(hist_row["verdict_color"], res2_after["verdict_color"])
        review_item = game_session_review._orient_item(r2, {}, rel, {}, {})
        self.assertEqual(review_item["verdict_color"], res2_after["verdict_color"])


class MorphologyAgreementAndGradientTests(FeedbackCase):
    """Morphology Map & Picker credit unchecked items by agreement and render smooth gradient dots."""

    def _proven(self, name, *, proven=True, checks=0):
        user = get_user_model().objects.create_user(name, password="pw")
        n_checks = max(checks, 6 if proven else 0)
        if n_checks:
            for idx in range(n_checks):
                chk_roi = self.roi(self.t_affinis, validated=True)
                MorphGameAnswer.objects.create(
                    player=user,
                    question=f"chk-{name}-{idx}",
                    format=MorphGameAnswer.Format.CHECK_PHOTO,
                    kind=MorphGameAnswer.Kind.SETTLED,
                    subject="species:T-1",
                    body_part="pronotum",
                    body_region="thorax",
                    beetle_id=str(chk_roi.id),
                    shown={"format": "check_photo", "mode": "pin"},
                    choice=MorphGameAnswer.Choice.MATCH,
                    pin_check=True,
                    pin_hit=True,
                    right=True,
                    points=4.0,
                    answered_at=timezone.now(),
                )
            from beetlesgallery.beetles_app import morph_game_scores
            morph_game_scores.count_again([user.pk])
        else:
            MorphGamePlayer.objects.update_or_create(
                player=user,
                defaults={"proven": False, "checks": 0, "checks_right": 0},
            )
        return user

    def _pin_row(self, player, roi, part="pronotum"):
        return MorphGameAnswer.objects.create(
            player=player,
            question=f"q-{str(roi.id)[:8]}-{part}",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            subject="species:T-1",
            body_part=part,
            body_region="thorax",
            beetle_id=str(roi.id),
            shown={
                "format": "check_photo",
                "mode": "pin",
                "species_id": "T-1",
                "species_name": "Xyleborus affinis",
                "beetle_id": str(roi.id),
                "body_part": part,
                "body_part_display": part,
                "body_region": "thorax",
                "needs_pin": True,
                "radius": 0.18,
            },
            pin_check=False,
        )

    def test_morph_map_open_agreement_credit_and_gradient_dot(self):
        roi = self.roi(self.t_affinis, validated=True)
        p1 = self._proven("mm_p1", proven=True)
        p2 = self._proven("mm_p2", proven=True)
        dis = self._proven("mm_dis", proven=True)
        newcomer = self._proven("mm_new", proven=False)

        # 1. First pin alone: base 2.0 pts, CSS neutral grey dot (verdict_color == "")
        a1, _ = morph_game.answer(p1, self._pin_row(p1, roi).pk, "pin", pin_x=0.50, pin_y=0.35)
        self.assertEqual(a1.points, 2.0)
        look1 = morph_game.look(a1)
        self.assertEqual(look1["verdict_color"], "")
        html1 = render_to_string("beetles/includes/morph_game_result.html", {**look1, "areas": {"game_flag": False}})
        self.assertIn('data-testid="mg-verdict-dot"', html1)

        # 2. Unrated newcomer pinning nearby does NOT inflate p1's points
        morph_game.answer(newcomer, self._pin_row(newcomer, roi).pk, "pin", pin_x=0.51, pin_y=0.35)
        a1.refresh_from_db()
        self.assertEqual(a1.points, 2.0)

        # 3. Second proven player pinning nearby earns progressive credit (2.6) and updates p1 retroactively
        a2, _ = morph_game.answer(p2, self._pin_row(p2, roi).pk, "pin", pin_x=0.52, pin_y=0.36)
        a1.refresh_from_db()
        self.assertEqual(a2.points, 2.6)
        self.assertEqual(a1.points, 2.6)
        look2 = morph_game.look(a2)
        self.assertEqual(_parse_hsl(look2["verdict_color"])[0], 142)
        self.assertGreater(_parse_hsl(look2["verdict_color"])[1], 0)
        html2 = render_to_string("beetles/includes/morph_game_result.html", {**look2, "areas": {"game_flag": False}})
        self.assertIn(look2["verdict_color"], html2)

        # 4. Distant pin from proven player suffers zero penalty (keeps 2.0) and shows red-tinted dot
        a_dis, _ = morph_game.answer(dis, self._pin_row(dis, roi).pk, "pin", pin_x=0.95, pin_y=0.90)
        self.assertEqual(a_dis.points, 2.0)
        look_dis = morph_game.look(a_dis)
        self.assertEqual(_parse_hsl(look_dis["verdict_color"])[0], 0)
        self.assertGreater(_parse_hsl(look_dis["verdict_color"])[1], 0)

        # 5. History and Round Review expose matching live gradient color (after dis pinned far away)
        look2_after = morph_game.look(a2)
        hist_row = game_history_unified.morph_locate_row(a2)
        self.assertEqual(hist_row["verdict_color"], look2_after["verdict_color"])
        rev_item = game_session_review._morph_locate_item(a2, {}, {str(roi.id): roi}, p2)
        self.assertEqual(rev_item["verdict_color"], look2_after["verdict_color"])

    def test_morph_picker_mixed_grid_gradient_dot(self):
        p1 = self._proven("mp_p1", proven=True)
        r0 = self.roi(self.t_affinis, validated=True)
        r1 = self.roi(self.t_affinis, validated=True)
        r2 = self.roi(self.t_ferr, validated=True)
        r3 = self.roi(self.t_ferr, validated=True)
        row = MorphGameAnswer.objects.create(
            player=p1,
            question="mp-grad-1",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SURE,
            subject="species:T-1",
            body_part="pronotum",
            body_region="thorax",
            shown={
                "format": "match_beetle",
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "character_label": "shape",
                "recorded_state": "quadrate",
                "target_slots": [0, 1],
                "picked_slots": [0, 2],
                "not_visible_slots": [],
                "slots": [
                    {"slot": i, "beetle_id": str(b.id), "species_id": f"S-{i}", "species_name": f"Sp {i}", "state": "quadrate" if i < 2 else "elongate"}
                    for i, b in enumerate((r0, r1, r2, r3))
                ],
            },
            choice=MorphGameAnswer.Choice.MATCH,
            picked="0,2",
            right=False,
            points=0.0,
            answered_at=timezone.now(),
        )
        looked = morph_game.look(row)
        # 1 right of 2 targets + 1 wrong -> balanced F1 = 0.5 -> pure neutral grey dot!
        self.assertEqual(looked["verdict_color"], game_agreement.grid_verdict_color(1, 2, 1))
        self.assertEqual(_parse_hsl(looked["verdict_color"])[1], 0)
        hist_row = game_history_unified.morph_pair_row(row)
        self.assertEqual(hist_row["verdict_color"], looked["verdict_color"])
        rev_item = game_session_review._morph_pair_item(row, {}, {str(b.id): b for b in (r0, r1, r2, r3)}, p1)
        self.assertEqual(rev_item["verdict_color"], looked["verdict_color"])


class FactCheckAgreementAndGradientTests(ReadingCase):
    """Fact Check credits open reading statements progressively by proven-reader agreement and renders gradient dots."""

    def setUp(self):
        super().setUp()
        self.mine = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)

    def read(self, reader, what, **more):
        return self.ask(reader, what, **{"fact_id": "h2", "source": SCHEDL, **more})

    def test_fact_check_open_agreement_credit_anti_farming_and_gradient_dot(self):
        # 1. Alone on an open fact: base WORK (45), CSS neutral grey dot, exact original bonus copy
        look0 = fact_game.look(self.mine)
        self.assertEqual(self.mine.points, WORK)
        self.assertEqual(look0["verdict_color"], "")
        self.assertFalse(look0["early_credit"])
        html0 = render_to_string("beetles/includes/fact_game_result.html", {**look0, "areas": {"game_flag": False}})
        self.assertIn('data-testid="fg-verdict-dot"', html0)
        self.assertIn("you get 15 more pts", html0)

        # 2. Unproven reader agreeing earns 0 early credit for anna (anti-farming)
        self.read(self.ben, "yes")
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.points, WORK)

        # 3. Two proven readers agreeing (still below 3 needed to settle) grant early progressive credit
        self.prove(self.ben, self.carla)
        fact_game_scores.rescore(questions=[self.mine.question])
        self.read(self.carla, "yes")
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.settled, "")
        self.assertEqual(self.mine.points, 51.0)  # 45 + 15 * 0.6 * (2 / 3)
        self.assertLess(self.mine.points, WORK + BONUS)

        look_agree = fact_game.look(self.mine)
        self.assertTrue(look_agree["early_credit"])
        self.assertEqual(look_agree["bonus"], 9.0)
        self.assertEqual(_parse_hsl(look_agree["verdict_color"])[0], 142)
        self.assertGreater(_parse_hsl(look_agree["verdict_color"])[1], 0)
        html_agree = render_to_string("beetles/includes/fact_game_result.html", {**look_agree, "areas": {"game_flag": False}})
        self.assertIn("Includes early credit for agreement", html_agree)
        self.assertIn(look_agree["verdict_color"], html_agree)

        # 4. A proven reader who disagrees loses nothing (stays at WORK) and sees red-tinted dot
        self.prove(self.dana)
        dis = self.read(self.dana, "absent")
        self.assertEqual(dis.points, WORK)
        look_dis = fact_game.look(dis)
        self.assertEqual(_parse_hsl(look_dis["verdict_color"])[0], 0)
        self.assertGreater(_parse_hsl(look_dis["verdict_color"])[1], 0)

        # 5. History and Round Review expose the same live smooth gradient dot color (now 2 agree, 1 disagrees)
        look_after = fact_game.look(self.mine)
        self.assertEqual(_parse_hsl(look_after["verdict_color"])[0], 142)
        self.assertLess(_parse_hsl(look_after["verdict_color"])[1], _parse_hsl(look_agree["verdict_color"])[1])
        fact_scores = fact_game_scores.peer_agreement_scores_for_rows([self.mine, dis])
        self.assertEqual(
            game_history_unified.fact_row(self.mine, fact_scores=fact_scores)["verdict_color"],
            look_after["verdict_color"],
        )
        self.assertEqual(
            game_history_unified.fact_row(dis, fact_scores=fact_scores)["verdict_color"],
            look_dis["verdict_color"],
        )
        self.assertEqual(
            game_session_review._fact_item(self.mine)["verdict_color"],
            look_after["verdict_color"],
        )
