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
    orient_game_scores,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    Beetles,
    GameAnswer,
    GameRound,
    ImageAsset,
    ImageLock,
    ModelPrediction,
    OrientGameAnswer,
    OrientGamePlayer,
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
        self.assertIn("Partly right", r["headline"])
        self.assertIn("2 of 3 views matched", r["headline"])
        self.assertAlmostEqual(r["points"], 1.33)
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
        self.assertIn('data-testid="og-choice-tilted"', standalone)
        self.assertIn("2 or 3 views", standalone)
        self.assertNotIn('data-testid="og-choice-oblique"', standalone)
        self.assertNotIn(">Oblique<", standalone)

        mixed = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('data-orient="tilted"', mixed)
        self.assertIn('data-testid="mixed-orient-summary"', mixed)
        self.assertNotIn('data-orient="oblique"', mixed)

        # Bare "tilted" and opposite pairs are rejected with 400
        pending = OrientGameAnswer.objects.get(player=self.player, beetle=roi)
        for bad_choice in ("tilted", "dorsal+ventral", "frontal+posterior", "dorsal+lateral+ventral"):
            bad = self.client.post(reverse("orient_game_answer"), {"id": str(pending.pk), "choice": bad_choice})
            self.assertEqual(bad.status_code, 400, bad_choice)

    def test_annotate_template_uses_interactive_orientation_selector_instead_of_text_input(self):
        src = (TEMPLATES / "tool_annotate.html").read_text(encoding="utf-8")
        self.assertIn('data-testid="annotate-orient-selector"', src)
        self.assertIn('name="aspect" id="aspect-input-', src)
        self.assertIn("onAnnotOrientPick(", src)
        self.assertIn("clearAnnotOrient(", src)
        self.assertIn("Orientation (photography angle)", src)
        # Ensure plain text aspect input was replaced
        self.assertNotIn('<input type="text" name="aspect"', src)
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
        # 1. Species + saved orientation -> INCLUDED
        img_saved = make_image(image_institution="UF")
        make_beetle(image=img_saved, bbox="unvalidated", taxon=self.taxon, aspect="dorsal+lateral")

        # 2. AI species prediction (no roi.taxon) + settled orientation proposal (blank aspect) -> INCLUDED
        img_suggested = make_image(image_institution="BYU")
        roi_suggested = make_beetle(image=img_suggested, bbox="unvalidated", taxon=None, aspect="")
        ModelPrediction.objects.create(
            roi=roi_suggested, valid_species_id="MV-1", taxon=self.taxon, confidence=0.91, model_name="ibbi",
        )
        self._settle_orient(roi_suggested, "dorsal+lateral")

        # 3. Trusted game species proposal (no taxon, no AI pred) + saved orientation -> INCLUDED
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

        # 4. Species ONLY (no orientation, no proposal) -> EXCLUDED
        img_no_orient = make_image()
        make_beetle(image=img_no_orient, bbox="unvalidated", taxon=self.taxon, aspect="")

        # 5. Orientation ONLY (no species, no AI pred, no game proposal) -> EXCLUDED
        img_no_species = make_image()
        make_beetle(image=img_no_species, bbox="unvalidated", taxon=None, aspect="dorsal")

        # 6. 2 boxed ROIs: ROI 1 has both, ROI 2 lacks orientation -> EXCLUDED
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
            {str(img_saved.pk), str(img_suggested.pk), str(img_game_sp.pk)},
        )
        html = res.content.decode("utf-8")
        self.assertIn("ready to validate", html)
        self.assertIn('<dt>Orientation</dt>', html)
        self.assertIn('data-testid="bulk-orientation"', html)
        self.assertIn("Tilted: Dorsal + Lateral", html)
        self.assertIn("Player suggestion", html)
        self.assertIn('data-testid="bulk-species-suggestion"', html)
        self.assertIn("AI suggestion", html)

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
