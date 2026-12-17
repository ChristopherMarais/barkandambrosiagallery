"""
Tests for the Morphology game:
- Pure rules, externally visible anatomy filter, tolerance radii, Weiszfeld geometric median, consensus & scoring
- Question selection (Locate & Check + Match the Beetle), zero anti-cheat leakage, MCQ decoy & distractor isolation
- Answering, pin validation, KG mismatch flagging, post-answer flagging, and idempotency
- Geometric-median consensus settling, retroactive +5 bonus, and proven annotator follow-up
- Curator gold-pin seeding (next_seed_photo, save_seed_pins, rescoring)
- Scientific CSV/JSON export & Taxonomy -> Data summary
- Species page interactive pins (morph_pins + lead_bbox) & morph_on navigation gating
- Crop endpoint player-ownership & access control
- Unified PlayerScore, game_rewards daily goal/streak, and strict isolation from PlayerSkill & FactGameReader
"""
import csv
import io
import json
import math
from datetime import timedelta
from pathlib import Path
from unittest import mock

from PIL import Image
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    access_switches,
    areas,
    fact_game_scores,
    game_rewards,
    game_scoring,
    knowledge,
    morph_game,
    morph_game_rules as rules,
    morph_game_scores as scores,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
from beetlesgallery.beetles_app.knowledge_models import KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from beetlesgallery.beetles_app.models import (
    GamePreference,
    MorphGameAnswer,
    MorphGamePlayer,
    MorphPartConsensus,
    PlayerScore,
    PlayerSkill,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


# ---------------------------------------------------------------------------
# Pure Rules & Consensus Math (No Database)
# ---------------------------------------------------------------------------
class MorphRulesTests(SimpleTestCase):
    def test_visible_trait_filter_accepts_external_and_rejects_internal(self):
        for reg in rules.VISIBLE_REGIONS:
            self.assertTrue(rules.is_visible_trait(reg, "pronotum", "surface", "pronotum.surface"))
        self.assertFalse(rules.is_visible_trait("internal", "gut", "lining", "gut.lining"))
        self.assertFalse(rules.is_visible_trait("genitalia", "aedeagus", "shape", "genitalia.aedeagus"))
        self.assertFalse(rules.is_visible_trait("wings", "hindwing", "venation", "wing.venation"))
        for bad in ("aedeagus", "spicule", "proventriculus", "mycangia", "spermatheca", "hindwing", "wing", "internal"):
            self.assertFalse(rules.is_visible_trait("thorax", bad, "shape", f"thorax.{bad}"), bad)
            self.assertFalse(rules.is_visible_trait("body", "body", bad, f"body.{bad}"), bad)
        self.assertTrue(rules.is_visible_trait("", "pronotum", "shape", "pronotum.shape"))
        self.assertFalse(rules.is_visible_trait("", "", "", ""))
        self.assertFalse(rules.is_visible_trait("", "unknown_organ", "shape", "unknown.shape"))

    def test_body_groups_and_region_mapping(self):
        self.assertEqual(rules.group_regions("head"), ("head", "antenna"))
        self.assertEqual(rules.group_regions("thorax"), ("thorax", "scutellum"))
        self.assertEqual(rules.group_regions("legs"), ("legs", "abdomen"))
        self.assertEqual(rules.group_regions("unknown"), ())
        self.assertEqual(rules.region_to_group("antenna"), "head")
        self.assertEqual(rules.region_to_group("scutellum"), "thorax")
        self.assertEqual(rules.region_to_group("abdomen"), "legs")

    def test_preferred_aspects_and_aspect_scoring(self):
        self.assertEqual(rules.preferred_aspects("head", "frons")[0], "frontal")
        self.assertEqual(rules.preferred_aspects("elytra", "elytral declivity")[0], "posterior")
        self.assertEqual(rules.preferred_aspects("thorax", "pronotum")[0], "dorsal")
        self.assertEqual(rules.preferred_aspects("legs", "protibia")[0], "ventral")
        self.assertGreater(
            rules.aspect_score("posterior", "elytra", "elytral declivity"),
            rules.aspect_score("dorsal", "elytra", "elytral declivity"),
        )
        self.assertGreater(
            rules.aspect_score("frontal", "head", "frons"),
            rules.aspect_score("ventral", "head", "frons"),
        )

    def test_part_scaled_tolerance_radii(self):
        self.assertEqual(rules.pin_radius("pronotum", "thorax"), 0.18)
        self.assertEqual(rules.pin_radius("elytra", "elytra"), 0.18)
        self.assertEqual(rules.pin_radius("body", "body"), 0.18)
        self.assertEqual(rules.pin_radius("elytral declivity", "elytra"), 0.14)
        self.assertEqual(rules.pin_radius("frons", "head"), 0.14)
        self.assertEqual(rules.pin_radius("legs", "legs"), 0.14)
        self.assertEqual(rules.pin_radius("scutellum", "scutellum"), 0.10)
        self.assertEqual(rules.pin_radius("antennal club", "antenna"), 0.10)
        self.assertEqual(rules.pin_radius("declivital spine", "elytra"), 0.10)

    def test_parse_pin_and_roi_to_image(self):
        self.assertEqual(rules.parse_pin("0.42", "0.73"), (0.42, 0.73))
        # Slight border clicks within [-0.1, 1.1] are accepted without crashing
        self.assertEqual(rules.parse_pin(-0.04, 1.05), (-0.04, 1.05))
        for bad_x, bad_y in ((None, 0.5), ("abc", 0.5), (float("nan"), 0.5), (float("inf"), 0.5), (1.5, 0.5), (-0.5, 0.5)):
            with self.assertRaises(ValueError):
                rules.parse_pin(bad_x, bad_y)
        ix, iy = rules.roi_to_image(0.5, 0.25, 0.1, 0.2, 0.4, 0.4)
        self.assertAlmostEqual(ix, 0.3, places=5)
        self.assertAlmostEqual(iy, 0.3, places=5)
        self.assertEqual(rules.roi_to_image(None, 0.5, 0.1, 0.2, 0.4, 0.4), (None, None))

    def test_geometric_median_handles_outliers_and_edge_cases(self):
        self.assertEqual(rules.geometric_median([]), (None, None, None))
        self.assertEqual(rules.geometric_median([(0.3, 0.4)]), (0.3, 0.4, 0.0))
        mx, my, spread = rules.geometric_median([(0.2, 0.2), (0.4, 0.2)])
        self.assertAlmostEqual(mx, 0.3, places=4)
        self.assertAlmostEqual(my, 0.2, places=4)
        self.assertAlmostEqual(spread, 0.1, places=4)
        # Coincident points must not divide by zero
        self.assertEqual(rules.geometric_median([(0.5, 0.5), (0.5, 0.5), (0.5, 0.5)]), (0.5, 0.5, 0.0))
        # Outlier robustness: 4 tight points near (0.20, 0.20) + 1 far outlier at (0.95, 0.95)
        pts = [(0.20, 0.20), (0.21, 0.19), (0.19, 0.21), (0.20, 0.22), (0.95, 0.95)]
        mx, my, spread = rules.geometric_median(pts)
        self.assertLess(math.hypot(mx - 0.20, my - 0.20), 0.04)
        self.assertLess(spread, 0.04)

    def test_settle_pins_visible_scattered_and_not_visible(self):
        # Tight cluster of 3 settles visible
        res = rules.settle_pins([(0.50, 0.40), (0.52, 0.41), (0.49, 0.39)], 0, radius=0.14)
        self.assertTrue(res.settled)
        self.assertFalse(res.not_visible)
        self.assertAlmostEqual(res.x, 0.50, delta=0.03)
        self.assertAlmostEqual(res.y, 0.40, delta=0.03)
        self.assertEqual(res.inliers, 3)
        self.assertEqual(res.total, 3)

        # Too few points (<3) stays unsettled
        res_few = rules.settle_pins([(0.50, 0.40), (0.51, 0.41)], 0, radius=0.14)
        self.assertFalse(res_few.settled)

        # Scattered pins beyond radius fail to settle
        res_far = rules.settle_pins([(0.10, 0.10), (0.50, 0.50), (0.90, 0.90)], 0, radius=0.14)
        self.assertFalse(res_far.settled)

        # 3 not_visible out of 4 (75%) settles as not_visible=True
        res_nv = rules.settle_pins([(0.50, 0.40)], 3, radius=0.14, min_players=3, share=0.75)
        self.assertTrue(res_nv.settled)
        self.assertTrue(res_nv.not_visible)
        self.assertIsNone(res_nv.x)

        # 3 tight pins + 2 not_visible -> 3/5 = 0.60 < 0.75 -> unsettled
        res_split = rules.settle_pins([(0.50, 0.40), (0.51, 0.40), (0.49, 0.41)], 2, radius=0.14)
        self.assertFalse(res_split.settled)

    def test_score_check_photo_covers_all_outcomes(self):
        gold = rules.ConsensusState(settled=True, not_visible=False, x=0.5, y=0.5, curator_verified=True)
        nv_gold = rules.ConsensusState(settled=True, not_visible=True, curator_verified=False)

        # Skip is always free
        o_skip = rules.score_check_photo("skip", "real", pin_check=False, consensus=gold, radius=0.14)
        self.assertEqual((o_skip.right, o_skip.points, o_skip.pin_hit), (None, 0.0, None))

        # Not visible: unsettled -> 0; consensus agrees -> +5; visible gold -> 0 & pin_hit=False (no harsh penalty)
        o_nv_open = rules.score_check_photo("not_visible", "real", pin_check=False, consensus=None, radius=0.14)
        self.assertEqual((o_nv_open.points, o_nv_open.right), (0.0, None))
        o_nv_hit = rules.score_check_photo("not_visible", "real", pin_check=False, consensus=nv_gold, radius=0.14)
        self.assertEqual((o_nv_hit.points, o_nv_hit.right), (5.0, True))
        o_nv_gold = rules.score_check_photo("not_visible", "settled", pin_check=True, consensus=gold, radius=0.14)
        self.assertEqual((o_nv_gold.points, o_nv_gold.pin_hit), (0.0, False))

        # Hidden pin check: hit earns +10 with proof=True; miss costs -5 with proof=False
        o_hit = rules.score_check_photo("match", "settled", pin_check=True, pin_x=0.52, pin_y=0.48, consensus=gold, radius=0.14)
        self.assertEqual((o_hit.right, o_hit.pin_hit, o_hit.proof, o_hit.points), (True, True, True, 10.0))
        o_miss = rules.score_check_photo("match", "settled", pin_check=True, pin_x=0.90, pin_y=0.90, consensus=gold, radius=0.14)
        self.assertEqual((o_miss.right, o_miss.pin_hit, o_miss.proof, o_miss.points), (False, False, False, -5.0))

        # Unsettled pin that later settles in agreement gets retroactive +5 bonus (15.0 total)
        o_retro = rules.score_check_photo("match", "real", pin_check=False, pin_x=0.51, pin_y=0.49, consensus=gold, radius=0.14)
        self.assertEqual((o_retro.right, o_retro.pin_hit, o_retro.points), (True, True, 15.0))

        # Honest mismatch on real/sure earns work points (+10); on settled earns 0
        o_mis_real = rules.score_check_photo("mismatch", "real", pin_check=False, pin_x=0.5, pin_y=0.5, consensus=None, radius=0.14)
        self.assertEqual((o_mis_real.right, o_mis_real.points), (None, 10.0))
        o_mis_set = rules.score_check_photo("mismatch", "settled", pin_check=True, pin_x=0.5, pin_y=0.5, consensus=gold, radius=0.14)
        self.assertEqual((o_mis_set.right, o_mis_set.points), (False, 0.0))

        # MCQ decoy (wrong_opt) earns 0 without penalty
        o_wrong = rules.score_check_photo("wrong_opt", "real", pin_check=False, pin_x=0.5, pin_y=0.5, consensus=None, radius=0.14)
        self.assertEqual((o_wrong.right, o_wrong.points), (False, 0.0))

        # Unpaid (reliability guard) zeroes positive work/bonus but keeps check miss penalty
        o_unpaid = rules.score_check_photo("match", "real", pin_check=False, pin_x=0.5, pin_y=0.5, consensus=gold, radius=0.14, paid=False)
        self.assertEqual(o_unpaid.points, 0.0)
        o_unpaid_miss = rules.score_check_photo("match", "settled", pin_check=True, pin_x=0.9, pin_y=0.9, consensus=gold, radius=0.14, paid=False)
        self.assertEqual(o_unpaid_miss.points, -5.0)

    def test_score_match_beetle(self):
        self.assertEqual(rules.score_match_beetle("match", "real").points, 10.0)
        self.assertEqual(rules.score_match_beetle("wrong_opt", "real").points, 0.0)
        self.assertEqual(rules.score_match_beetle("wrong_opt", "settled").points, -5.0)
        self.assertEqual(rules.score_match_beetle("wrong_opt", "sure").points, -5.0)
        self.assertEqual(rules.score_match_beetle("skip", "settled").points, 0.0)


# ---------------------------------------------------------------------------
# Engine, Views, Consensus, Seeding, Export, Pins & Unified Scoring Tests
# ---------------------------------------------------------------------------
class MorphGameBase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        morph_game.clear_cache()
        self.player = User.objects.create_user("morph_player", password="pw")
        self.other = User.objects.create_user("morph_other", password="pw")
        self.curator = User.objects.create_superuser("morph_curator", password="pw")

    def _make_jpg(self, rel_path="tests/morph_specimen.jpg"):
        full = Path(self.media_root) / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (200, 160), (140, 90, 50))
        img.save(full, format="JPEG")
        return rel_path

    def _make_species_with_specimen(
        self,
        sp_id,
        sci_name,
        *,
        subfamily="Testinae",
        tribe="Testini",
        genus="Testus",
        aspect="dorsal",
        validated=True,
        with_file=False,
        bbox=(0.1, 0.2, 0.5, 0.5),
    ):
        taxon = make_taxon(
            valid_species_id=sp_id,
            scientific_name=sci_name,
            subfamily=subfamily,
            tribe=tribe,
            genus=genus,
            species=sci_name.split()[-1],
        )
        img_fields = {"is_validated": validated}
        if with_file:
            img_fields["image_file"] = self._make_jpg(f"tests/{sp_id}.jpg")
            img_fields["image_width"] = 200
            img_fields["image_height"] = 160
        image = make_image(**img_fields)
        beetle = make_beetle(
            image=image,
            taxon=taxon,
            bbox=None,
            bbox_is_validated=validated,
            aspect=aspect,
            bbox_x=bbox[0],
            bbox_y=bbox[1],
            bbox_width=bbox[2],
            bbox_height=bbox[3],
        )
        return taxon, image, beetle

    def _add_trait(
        self,
        fact_id,
        sp_id,
        *,
        target="pronotum.sculpture",
        label="smooth",
        group="pronotum",
        region="thorax",
        aspect="sculpture",
        sex="",
        level="medium",
    ):
        return KnowledgeFact.objects.create(
            fact_id=fact_id,
            subject=f"species:{sp_id}",
            section="traits",
            predicate="has_character_state",
            target=target,
            label=label,
            group=group,
            region=region,
            aspect=aspect,
            sex=sex,
            statement=f"{group} {aspect}: {label}",
            level=level,
            in_release=True,
        )

    def _seed_four_species(self, *, with_files=False):
        """Create 4 synthetic species with distinct states for pronotum.sculpture and head.frons."""
        specs = [
            ("M-1", "Testus alpha", "Testini", "Testus", "smooth", "convex"),
            ("M-2", "Testus beta", "Testini", "Testus", "punctate", "flat"),
            ("M-3", "Testus gamma", "Testini", "Testus", "asperate", "concave"),
            ("M-4", "Alterus delta", "Alterini", "Alterus", "granulate", "sulcate"),
        ]
        out = {}
        for i, (sid, name, tribe, genus, pron_state, frons_state) in enumerate(specs, start=1):
            tx, im, b = self._make_species_with_specimen(
                sid, name, tribe=tribe, genus=genus, aspect="dorsal", with_file=with_files,
            )
            f1 = self._add_trait(f"mf-p-{i}", sid, target="pronotum.sculpture", label=pron_state,
                                 group="pronotum", region="thorax", aspect="sculpture")
            f2 = self._add_trait(f"mf-f-{i}", sid, target="frons.surface", label=frons_state,
                                 group="frons", region="head", aspect="surface")
            out[sid] = {"taxon": tx, "image": im, "beetle": b, "pron_fact": f1, "frons_fact": f2}
        morph_game.clear_cache()
        return out


class MorphEngineAndSecurityTests(MorphGameBase):
    def test_available_respects_visibility_validation_and_labels(self):
        self.assertFalse(morph_game.available())
        # Hidden internal trait + validated beetle -> still unavailable
        self._make_species_with_specimen("H-1", "Hiddus one", aspect="dorsal", validated=True)
        self._add_trait("hf-1", "H-1", target="genitalia.aedeagus", label="curved",
                        group="aedeagus", region="genitalia", aspect="shape")
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())

        # Label photo + visible trait -> still unavailable
        self._make_species_with_specimen("L-1", "Labelus one", aspect="label", validated=True)
        self._add_trait("lf-1", "L-1", target="pronotum.shape", label="oval",
                        group="pronotum", region="thorax", aspect="shape")
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())

        # Unvalidated photo + visible trait -> still unavailable
        self._make_species_with_specimen("U-1", "Unvalus one", aspect="dorsal", validated=False)
        self._add_trait("uf-1", "U-1", target="pronotum.shape", label="oval",
                        group="pronotum", region="thorax", aspect="shape")
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())

        # Validated dorsal photo + visible trait -> available!
        self._make_species_with_specimen("V-1", "Validus one", aspect="dorsal", validated=True)
        self._add_trait("vf-1", "V-1", target="pronotum.shape", label="oval",
                        group="pronotum", region="thorax", aspect="shape")
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())

    def test_check_photo_zero_anticheat_leakage_and_mcq_decoy_exclusion(self):
        data = self._seed_four_species()
        # Give M-1 a second state ("punctate") for pronotum.sculpture so it MUST NOT appear as a decoy for M-1!
        self._add_trait("mf-p-1b", "M-1", target="pronotum.sculpture", label="punctate",
                        group="pronotum", region="thorax", aspect="sculpture")
        GamePreference.objects.create(player=self.player, focus_rank="genus", focus_value="Testus")

        # Serve specifically M-1 by deleting M-2/M-3's beetles? Easier: check all check_photo rows across species
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.choice", side_effect=lambda seq: seq[0]):
            row = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row)
        self.assertEqual(row.format, MorphGameAnswer.Format.CHECK_PHOTO)
        q = morph_game.question(row)

        # Anti-cheat: zero leakage of answer index, beetle ID, species ID, or species name!
        serialized = json.dumps(q)
        for forbidden_key in ("candidate_index", "target_slot", "beetle_id", "species_id", "species_name", "fact_id", "kind"):
            self.assertNotIn(forbidden_key, q)
        for sp in data.values():
            self.assertNotIn(str(sp["beetle"].id), serialized)
            self.assertNotIn(sp["taxon"].scientific_name, serialized)

        # MCQ decoys must never include another recorded state of the same species
        if row.subject == "species:M-1" and q["is_mcq"]:
            opt_labels = [o["label"].lower() for o in q["options"]]
            recorded = row.shown["recorded_state"].lower()
            other_own = "punctate" if recorded == "smooth" else "smooth"
            self.assertIn(recorded, opt_labels)
            self.assertNotIn(other_own, opt_labels)

        # Pending resume returns the exact same unanswered row
        row_again = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertEqual(row_again.pk, row.pk)

    def test_match_beetle_distractor_disjointness_and_zero_leakage(self):
        data = self._seed_four_species()
        row = morph_game.next_question(self.player, submode="match", region="thorax")
        self.assertIsNotNone(row)
        self.assertEqual(row.format, MorphGameAnswer.Format.MATCH_BEETLE)
        q = morph_game.question(row)
        self.assertEqual(len(q["photos"]), 4)

        serialized = json.dumps(q)
        for forbidden_key in ("target_slot", "candidate_index", "beetle_id", "species_id", "species_name"):
            self.assertNotIn(forbidden_key, q)
        for sp in data.values():
            self.assertNotIn(str(sp["beetle"].id), serialized)
            self.assertNotIn(sp["taxon"].scientific_name, serialized)

        # Verify target state does NOT belong to any distractor species
        target_slot = row.shown["target_slot"]
        target_state = row.shown["recorded_state"].strip().lower()
        slots = row.shown["slots"]
        for i, sl in enumerate(slots):
            slot_state = sl["state"].strip().lower()
            if i == target_slot:
                self.assertEqual(slot_state, target_state)
            else:
                self.assertNotEqual(slot_state, target_state)

    def test_skip_is_free_and_deferred_and_not_visible_settled_is_skipped(self):
        data = self._seed_four_species()
        row = morph_game.next_question(self.player, submode="locate", region="thorax")
        answered, fresh = morph_game.answer(self.player, row.pk, "skip")
        self.assertTrue(fresh)
        self.assertEqual(answered.choice, MorphGameAnswer.Choice.SKIP)
        self.assertEqual(answered.points, 0.0)
        self.assertIsNone(answered.right)

        # Next question prefers a different fact/photo rather than repeating the skipped one immediately
        row2 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row2)
        self.assertNotEqual(row2.fact_id, row.fact_id)

        # Mark all thorax pronotum parts on M-1..M-3 as settled not_visible=True -> engine skips them
        for sid in ("M-1", "M-2", "M-3"):
            MorphPartConsensus.objects.create(
                beetle_id=str(data[sid]["beetle"].id),
                subject=f"species:{sid}",
                body_part="pronotum",
                body_region="thorax",
                not_visible=True,
                settled=True,
            )
        row2.delete()
        row3 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row3)
        self.assertEqual(row3.subject, "species:M-4")

    def test_answer_validation_idempotency_mismatch_flag_and_post_flag(self):
        data = self._seed_four_species()
        KnowledgeOpenGroup.objects.create(subject="genus:Testus", opened_by=self.curator)
        row = morph_game.next_question(self.player, submode="locate", region="thorax")

        # Missing pin when needs_pin=True raises Refused
        with self.assertRaises(morph_game.Refused):
            morph_game.answer(self.player, row.pk, "opt:0")
        # Out-of-bounds pin raises Refused
        with self.assertRaises(morph_game.Refused):
            morph_game.answer(self.player, row.pk, "opt:0", pin_x=2.5, pin_y=0.5)

        # Honest mismatch on open-group species earns work points and submits KnowledgeVote(agrees=False)
        if row.subject == "species:M-4":
            KnowledgeOpenGroup.objects.create(subject="genus:Alterus", opened_by=self.curator)
        ans, fresh = morph_game.answer(self.player, row.pk, "none", pin_x=0.5, pin_y=0.4, text="Looks different")
        self.assertTrue(fresh)
        self.assertEqual(ans.choice, MorphGameAnswer.Choice.MISMATCH)
        self.assertEqual(ans.points, 10.0)
        self.assertEqual(ans.flag, MorphGameAnswer.Flag.SENT)
        self.assertTrue(KnowledgeVote.objects.filter(fact_id=row.fact_id, user=self.player, agrees=False).exists())

        # Double-submit is idempotent (fresh=False, no duplicate points)
        ans2, fresh2 = morph_game.answer(self.player, row.pk, "none", pin_x=0.5, pin_y=0.4)
        self.assertFalse(fresh2)
        self.assertEqual(ans2.pk, ans.pk)

        # Closed group mismatch does not crash (silently skips vote when group is not open)
        KnowledgeOpenGroup.objects.all().delete()
        row_closed = morph_game.next_question(self.player, submode="locate", region="head")
        ans_closed, fresh_closed = morph_game.answer(self.player, row_closed.pk, "none", pin_x=0.5, pin_y=0.2)
        self.assertTrue(fresh_closed)
        self.assertEqual(ans_closed.points, 10.0)
        self.assertEqual(ans_closed.flag, "")

        # Post-answer flag works on an answered row when group is open
        KnowledgeOpenGroup.objects.create(subject=f"genus:{data['M-1']['taxon'].genus}", opened_by=self.curator)
        KnowledgeOpenGroup.objects.create(subject=f"genus:{data['M-4']['taxon'].genus}", opened_by=self.curator)
        flagged = morph_game.flag(self.player, row_closed.pk, KnowledgeVote.Reason.DOUBTFUL, "Unclear on photo")
        self.assertEqual(flagged.flag, MorphGameAnswer.Flag.SENT)
        self.assertTrue(KnowledgeVote.objects.filter(fact_id=row_closed.fact_id, user=self.player, agrees=False).exists())

    def test_crop_ownership_and_access_control(self):
        data = self._seed_four_species(with_files=True)
        row = morph_game.next_question(self.player, submode="locate", region="thorax")

        # Owner gets 200 image bytes
        self.client.force_login(self.player)
        res = self.client.get(reverse("morph_game_crop", args=[row.pk, 0, "small"]))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res["Content-Type"].startswith("image/"))

        # Out-of-range slot and bad size return 404
        self.assertEqual(self.client.get(reverse("morph_game_crop", args=[row.pk, 3, "small"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("morph_game_crop", args=[row.pk, 0, "huge"])).status_code, 404)

        # Another player gets 404 (cannot read someone else's row crop!)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("morph_game_crop", args=[row.pk, 0, "small"])).status_code, 404)

        # Curator seed crop requires GAME_ADMIN
        beetle = data["M-1"]["beetle"]
        self.assertEqual(self.client.get(reverse("morph_game_seed_crop", args=[beetle.id, "small"])).status_code, 403)
        self.client.force_login(self.curator)
        res_seed = self.client.get(reverse("morph_game_seed_crop", args=[beetle.id, "small"]))
        self.assertEqual(res_seed.status_code, 200)
        self.assertTrue(res_seed["Content-Type"].startswith("image/"))


class MorphConsensusSeedingExportAndUnifiedScoreTests(MorphGameBase):
    def _make_proven_players(self, n=3):
        players = []
        for i in range(n):
            u = User.objects.create_user(f"proven_{i}", password="pw")
            # Create 5 passed pin checks so count_again preserves proven=True!
            for j in range(5):
                MorphGameAnswer.objects.create(
                    player=u,
                    question=f"q-gold-{i}-{j}",
                    format=MorphGameAnswer.Format.CHECK_PHOTO,
                    kind=MorphGameAnswer.Kind.SETTLED,
                    subject="species:SEED-0",
                    body_part="pronotum",
                    body_region="thorax",
                    beetle_id=f"00000000-0000-0000-0000-00000000000{j}",
                    pin_x=0.5,
                    pin_y=0.5,
                    pin_check=True,
                    pin_hit=True,
                    choice=MorphGameAnswer.Choice.MATCH,
                    paid=True,
                    right=True,
                    points=10.0,
                    points_first=10.0,
                    answered_at=timezone.now() - timedelta(minutes=10 - j),
                )
            scores.count_again({u.pk})
            self.assertTrue(MorphGamePlayer.objects.get(pk=u.pk).proven)
            players.append(u)
        return players

    def _create_pending_check_row(self, player, beetle, fact):
        return MorphGameAnswer.objects.create(
            player=player,
            question=f"q-{fact.fact_id}",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject=fact.subject,
            character=fact.target,
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(beetle.id),
            shown={
                "format": "check_photo",
                "mode": "verify",
                "beetle_id": str(beetle.id),
                "species_id": beetle.depicts_valid_name_id,
                "species_name": beetle.taxon.scientific_name,
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "body_region": "thorax",
                "character_label": "sculpture",
                "recorded_state": fact.label,
                "sex": "",
                "view": beetle.aspect or "",
                "needs_pin": True,
                "radius": 0.18,
            },
            pin_check=False,
        )

    def test_three_proven_players_settle_consensus_and_earn_retroactive_bonus(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        p1, p2, p3 = self._make_proven_players(3)

        r1 = self._create_pending_check_row(p1, beetle, fact)
        r2 = self._create_pending_check_row(p2, beetle, fact)
        r3 = self._create_pending_check_row(p3, beetle, fact)

        a1, _ = morph_game.answer(p1, r1.pk, "yes", pin_x=0.50, pin_y=0.35)
        self.assertEqual(a1.points, 10.0)
        self.assertFalse(MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum").settled)

        a2, _ = morph_game.answer(p2, r2.pk, "yes", pin_x=0.52, pin_y=0.36)
        self.assertEqual(a2.points, 10.0)
        self.assertFalse(MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum").settled)

        # Third tight pin settles geometric-median consensus and retroactively awards +5 to all three!
        a3, _ = morph_game.answer(p3, r3.pk, "yes", pin_x=0.49, pin_y=0.34)
        cons = MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum")
        self.assertTrue(cons.settled)
        self.assertFalse(cons.not_visible)
        self.assertFalse(cons.curator_verified)
        self.assertAlmostEqual(cons.x, 0.50, delta=0.03)
        self.assertAlmostEqual(cons.y, 0.35, delta=0.03)

        for row in (a1, a2, a3):
            row.refresh_from_db()
            self.assertTrue(row.pin_hit)
            self.assertEqual(row.points, 15.0)
        self.assertEqual(a1.points_first, 10.0)
        self.assertEqual(a2.points_first, 10.0)

    def test_three_proven_players_settle_not_visible_consensus(self):
        data = self._seed_four_species()
        beetle = data["M-2"]["beetle"]
        fact = data["M-2"]["pron_fact"]
        p1, p2, p3 = self._make_proven_players(3)

        rows = [self._create_pending_check_row(p, beetle, fact) for p in (p1, p2, p3)]
        for p, r in zip((p1, p2, p3), rows):
            morph_game.answer(p, r.pk, "not_visible")

        cons = MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum")
        self.assertTrue(cons.settled)
        self.assertTrue(cons.not_visible)
        self.assertEqual(cons.n_not_visible, 3)
        for r in rows:
            r.refresh_from_db()
            self.assertEqual(r.points, 5.0)
            self.assertTrue(r.right)

    def test_curator_seed_workflow_rescores_existing_answers_and_takes_priority(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        r_near = self._create_pending_check_row(self.player, beetle, fact)
        r_far = self._create_pending_check_row(self.other, beetle, fact)
        morph_game.answer(self.player, r_near.pk, "yes", pin_x=0.50, pin_y=0.40)
        morph_game.answer(self.other, r_far.pk, "yes", pin_x=0.95, pin_y=0.95)

        # Non-admin denied
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(reverse("morph_game_seed")).status_code, 403)
        self.assertEqual(self.client.get(reverse("morph_game_seed_next")).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("morph_game_seed_save"), json.dumps({}), content_type="application/json").status_code,
            403,
        )

        # Curator opens seed page, fetches next photo, saves gold pin
        self.client.force_login(self.curator)
        self.assertEqual(self.client.get(reverse("morph_game_seed")).status_code, 200)
        res_next = self.client.get(reverse("morph_game_seed_next"), {"beetle_id": str(beetle.id)})
        self.assertEqual(res_next.status_code, 200)
        item = res_next.json()["item"]
        self.assertEqual(item["beetle_id"], str(beetle.id))
        self.assertTrue(any(p["body_part"] == "pronotum" for p in item["parts"]))

        res_save = self.client.post(
            reverse("morph_game_seed_save"),
            json.dumps({
                "beetle_id": str(beetle.id),
                "pins": [
                    {"body_part": "pronotum", "body_region": "thorax", "x": 0.50, "y": 0.40, "not_visible": False},
                    {"body_part": "frons", "body_region": "head", "not_visible": True},
                ],
            }),
            content_type="application/json",
        )
        self.assertEqual(res_save.status_code, 200)
        self.assertTrue(res_save.json()["ok"])

        cons = MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum")
        self.assertTrue(cons.curator_verified)
        self.assertTrue(cons.settled)

        # Existing near pin receives retroactive +5 bonus; distant pin marked pin_hit=False
        r_near.refresh_from_db()
        r_far.refresh_from_db()
        self.assertTrue(r_near.pin_hit)
        self.assertEqual(r_near.points, 15.0)
        self.assertFalse(r_far.pin_hit)
        self.assertEqual(r_far.points, 10.0)

        # Recomputing consensus from player pins never overwrites curator-verified coordinates
        scores.recompute_consensus(str(beetle.id), "pronotum", subject="species:M-1", body_region="thorax")
        cons.refresh_from_db()
        self.assertTrue(cons.curator_verified)
        self.assertEqual((cons.x, cons.y), (0.50, 0.40))

    def test_exports_csv_json_taxonomy_data_and_species_page_pins(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        # Settled curator pin (visible)
        morph_game.save_seed_pins(
            self.curator,
            str(beetle.id),
            [{"body_part": "pronotum", "body_region": "thorax", "x": 0.5, "y": 0.4, "not_visible": False}],
        )
        # Unsettled pin (must be excluded from exports & species page!)
        MorphPartConsensus.objects.create(
            beetle_id=str(beetle.id),
            subject="species:M-1",
            body_part="frons",
            body_region="head",
            x=0.2,
            y=0.2,
            settled=False,
        )
        # Settled not_visible pin (must be excluded from species page pins, included in research export)
        MorphPartConsensus.objects.create(
            beetle_id=str(data["M-2"]["beetle"].id),
            subject="species:M-2",
            body_part="pronotum",
            body_region="thorax",
            not_visible=True,
            settled=True,
            curator_verified=False,
        )

        # Export CSV & JSON gated by TAXONOMY_DOWNLOAD
        self.client.force_login(self.player)
        res_csv = self.client.get(reverse("morph_game_export_csv"))
        self.assertEqual(res_csv.status_code, 200)
        body_csv = b"".join(res_csv.streaming_content).decode("utf-8-sig")
        csv_rows = list(csv.DictReader(io.StringIO(body_csv)))
        self.assertEqual(len(csv_rows), 2)
        m1_row = next(r for r in csv_rows if r["species_id"] == "M-1")
        # bbox=(0.1, 0.2, 0.5, 0.5), pin=(0.5, 0.4) -> image=(0.35, 0.40)
        self.assertAlmostEqual(float(m1_row["pin_x_image"]), 0.35, places=5)
        self.assertAlmostEqual(float(m1_row["pin_y_image"]), 0.40, places=5)
        self.assertIn("sculpture: smooth", m1_row["traits"])

        res_json = self.client.get(reverse("morph_game_export_json"))
        self.assertEqual(res_json.status_code, 200)
        payload = json.loads(res_json.content)
        self.assertEqual(payload["count"], 2)
        self.assertEqual({a["species_id"] for a in payload["annotations"]}, {"M-1", "M-2"})

        # Taking TAXONOMY_DOWNLOAD away returns 403
        access_switches.set_person(self.player, {areas.TAXONOMY_DOWNLOAD: access_switches.TAKEN}, self.curator, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("morph_game_export_csv")).status_code, 403)
        self.assertEqual(self.client.get(reverse("morph_game_export_json")).status_code, 403)

        # Taxonomy -> Data page exposes morph_export summary counts
        self.client.force_login(self.curator)
        res_data = self.client.get(reverse("taxonomy_data"))
        self.assertEqual(res_data.status_code, 200)
        self.assertEqual(
            res_data.context["morph_export"],
            {"total": 2, "consensus": 1, "curator": 1, "species": 2, "can_seed": True},
        )

        # Species page exposes morph_pins (settled visible only) & lead_bbox; panel omits photos
        photos, n_photos = knowledge.images("M-1")
        self.assertEqual(n_photos, 1)
        self.assertEqual(photos[0]["beetle_id"], str(beetle.id))
        self.assertEqual(photos[0]["bbox"], {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.5})

        res_sp = self.client.get(reverse("species_page", args=["M-1"]))
        self.assertEqual(res_sp.status_code, 200)
        self.assertEqual(len(res_sp.context["morph_pins"]), 1)
        self.assertEqual(res_sp.context["morph_pins"][0]["body_part"], "pronotum")
        self.assertEqual(res_sp.context["lead_bbox"], {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.5})
        self.assertContains(res_sp, 'data-testid="taxon-lead-pins"')

        res_panel = self.client.get(reverse("species_page", args=["M-1"]), {"panel": "1"})
        self.assertEqual(res_panel.status_code, 200)
        self.assertNotContains(res_panel, 'data-testid="taxon-images"')

        # Game navigation pages receive morph_on=True
        self.assertTrue(self.client.get(reverse("game_play", args=["mixed"])).context["morph_on"])
        self.assertTrue(self.client.get(reverse("game_how")).context["morph_on"])
        self.assertTrue(self.client.get(reverse("fact_game")).context["morph_on"])

    def test_unified_player_score_rewards_and_isolation_from_image_and_lit_skills(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        row = self._create_pending_check_row(self.player, beetle, fact)

        # Also add one Check the Source judged answer (+15) so chronological merge combines both!
        FactGameAnswer.objects.create(
            player=self.player,
            question="fg-q1",
            subject="species:M-1",
            section="hosts",
            fact_id="fg-f1",
            source_id="src-1",
            source_shown=True,
            choice="yes",
            points=15.0,
            points_first=15.0,
            answered_at=timezone.now(),
        )

        morph_game.answer(self.player, row.pk, "yes", pin_x=0.5, pin_y=0.4)

        # PlayerScore.score combines Check the Source (+15) + Morphology (+10) = 25.0
        ps = PlayerScore.objects.get(player=self.player)
        self.assertEqual(ps.score, 25.0)

        # Every sync/recompute entry point agrees identically
        game_scoring.sync_player_scores([self.player.pk])
        ps.refresh_from_db()
        self.assertEqual(ps.score, 25.0)

        fact_game_scores._sync_player_scores([self.player.pk])
        ps.refresh_from_db()
        self.assertEqual(ps.score, 25.0)

        game_scoring.recompute([self.player.pk])
        ps.refresh_from_db()
        self.assertEqual(ps.score, 25.0)

        # Management command recompute_game_scores runs cleanly and preserves unified score
        out = io.StringIO()
        call_command("recompute_game_scores", player=self.player.username, stdout=out)
        self.assertIn("Morphology:", out.getvalue())
        ps.refresh_from_db()
        self.assertEqual(ps.score, 25.0)

        # Daily goal & active_days count Morphology answers (weight 1) + Check the Source (weight 5), total stays image-only (0)
        prog = game_rewards.progress(self.player)
        self.assertEqual(prog["total"], 0)
        self.assertEqual(prog["today"], 6)
        self.assertIn(timezone.localdate(), game_rewards.active_days(self.player))

        # Strict isolation: a pure-Morphology player never gets PlayerSkill, FactGameReader, or PlayerFactSkill
        pure_row = self._create_pending_check_row(self.other, beetle, fact)
        morph_game.answer(self.other, pure_row.pk, "yes", pin_x=0.5, pin_y=0.4)
        call_command("recompute_game_scores", player=self.other.username, stdout=io.StringIO())
        self.assertEqual(PlayerScore.objects.get(player=self.other).score, 10.0)
        self.assertFalse(PlayerSkill.objects.filter(player=self.other).exists())
        self.assertFalse(FactGameReader.objects.filter(player=self.other).exists())
        self.assertFalse(PlayerFactSkill.objects.filter(player=self.other).exists())

    def test_morph_game_http_endpoints_end_to_end(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        res_page = self.client.get(reverse("morph_game"))
        self.assertEqual(res_page.status_code, 200)
        self.assertTrue(res_page.context["available"])
        html = res_page.content.decode()
        # Full-viewport play shell suppresses site tabs and preloads the first card directly on GET
        self.assertNotIn('data-testid="section-tabs-bar"', html)
        self.assertNotIn('data-testid="mobile-section-tabs"', html)
        for marker in (
            '<h1 class="page-title">Morphology</h1>',
            'data-testid="mg-header"',
            'data-testid="mg-exit"',
            f'href="{reverse("game_home")}"',
            'data-testid="mg-level-bar"',
            'data-testid="mg-goal-chip"',
            'data-mg-preloaded="1"',
        ):
            self.assertIn(marker, html)
        self.assertEqual(MorphGameAnswer.objects.filter(player=self.player, choice="").count(), 1)
        # Reloading GET reuses the same pending card without creating duplicates
        self.client.get(reverse("morph_game"))
        self.assertEqual(MorphGameAnswer.objects.filter(player=self.player, choice="").count(), 1)

        res_next = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "thorax"})
        self.assertEqual(res_next.status_code, 200)
        body_next = res_next.json()
        self.assertIn("card", body_next)
        self.assertIn("focus_label", body_next)

        pending = MorphGameAnswer.objects.filter(
            player=self.player, choice="", format=MorphGameAnswer.Format.CHECK_PHOTO, body_region="thorax",
        ).latest("pk")
        self.assertIsNotNone(pending)

        res_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "not_visible"},
        )
        self.assertEqual(res_ans.status_code, 200)
        body_ans = res_ans.json()
        self.assertIn("card", body_ans)
        self.assertIn("stats", body_ans)
        self.assertIn("events", body_ans)
        self.assertIn("progress", body_ans)
        self.assertEqual(set(body_ans["progress"]), {"today", "goal", "goal_met", "level_pct"})

        # Also exercise Match the Beetle question + result rendering end-to-end
        res_match = self.client.post(reverse("morph_game_next"), {"submode": "match", "region": "thorax"})
        self.assertEqual(res_match.status_code, 200)
        self.assertIn("mg-match-card", res_match.json()["card"])
        pending_match = MorphGameAnswer.objects.filter(
            player=self.player, choice="", format=MorphGameAnswer.Format.MATCH_BEETLE, body_region="thorax",
        ).latest("pk")
        self.assertIsNotNone(pending_match)
        res_match_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending_match.pk), "pick": "slot:0"},
        )
        self.assertEqual(res_match_ans.status_code, 200)
        self.assertIn("mg-match-results", res_match_ans.json()["card"])

    def test_morph_fullscreen_shell_mode_order_prefetch_and_seed_chrome(self):
        from django.conf import settings

        self._seed_four_species()
        self.client.force_login(self.curator)
        with mock.patch("beetlesgallery.beetles_app.fact_game.available", return_value=True):
            html = self.client.get(reverse("morph_game")).content.decode()
        bar_start = html.index('data-testid="mg-mode-bar"')
        bar_end = html.index("</nav>", bar_start)
        bar = html[bar_start:bar_end]
        self.assertLess(bar.index(">Morphology<"), bar.index(">Fact Check<"))
        self.assertNotIn('data-testid="mg-seed-link"', html)
        self.assertNotIn("Seed pins", html)

        # Curator seed workspace keeps standard site chrome (not the fixed full-viewport play shell)
        seed_html = self.client.get(reverse("morph_game_seed")).content.decode()
        self.assertIn('id="morph-seed"', seed_html)
        self.assertNotIn('id="morph-game"', seed_html)
        self.assertIn('data-testid="section-tabs-bar"', seed_html)

        root = Path(settings.BASE_DIR) / "beetlesgallery"
        js = (root / "static/js/morph_game.js").read_text(encoding="utf-8")
        css = (root / "static/css/morph_game.css").read_text(encoding="utf-8")
        tpl = (root / "templates/beetles/morph_game.html").read_text(encoding="utf-8")
        for needle in (
            "function prefetchNext()",
            "function consumeNext()",
            "function clearPrefetch()",
            "function warmCardImages(",
            'data-mg-preloaded',
            'event.key === "Escape"',
            'data-home-url',
        ):
            self.assertIn(needle, js)
        for needle in (
            "#morph-game.mg-page",
            "position: fixed",
            "z-index: 60",
            ".mg-header",
            ".mg-exit",
            ".mg-play-grid--locate",
            ".mg-play-grid--match",
            "calc(100dvh - 15rem)",
        ):
            self.assertIn(needle, css)
        for blk in (
            "{% block site_notice %}{% endblock %}",
            "{% block mobile_header_tabs %}{% endblock %}",
            "{% block section_tabs %}{% endblock %}",
        ):
            self.assertIn(blk, tpl)

    def test_game_home_shows_morphology_card_only_when_available(self):
        self.client.force_login(self.player)
        # Unavailable initially -> morph_card is None and game-card-morphology is hidden
        res_off = self.client.get(reverse("game_home"))
        self.assertEqual(res_off.status_code, 200)
        self.assertIsNone(res_off.context["morph_card"])
        self.assertNotContains(res_off, 'data-testid="game-card-morphology"')

        # Once a species has a visible morphology trait + validated photo, card appears with player stats
        self._seed_four_species()
        MorphGamePlayer.objects.create(
            player=self.player, answers=6, pins=4, checks=4, checks_right=3, points=54.6, proven=False,
        )
        res_on = self.client.get(reverse("game_home"))
        self.assertEqual(res_on.status_code, 200)
        self.assertEqual(
            res_on.context["morph_card"],
            {"answers": 6, "pins": 4, "checks": 4, "accuracy": 0.75, "points": 55},
        )
        self.assertContains(res_on, 'data-testid="game-card-morphology"')

