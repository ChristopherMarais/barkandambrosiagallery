"""
Tests for the Morphology Picker overhaul (replacing Morpho Pair):
- Rename to "Morphology Picker", removal of pill-box styling on .mg-trait-chip, and updated prompt heading
- Multi-select grid generation (1 up to ~half the grid matching beetles), checkbox UI, backward-compatible pick="slot:N"
- Male/female sex filtering (Beetles.specimen_sex vs KnowledgeFact.sex) across targets and distractors
- Per-tile "Not visible" exclusion, "None of the visible beetles match", Option 1 fair scoring,
  MorphPartConsensus angle-visibility updates, and retroactive penalty reversal
- Adaptive grid scaling 4 -> 6 -> 9 (strictly capped at 9, graceful fallback, RoiDifficulty + taxonomic scaling)
"""
import json
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import game_levels, morph_game
from beetlesgallery.beetles_app import morph_game_rules as rules
from beetlesgallery.beetles_app import morph_game_scores as scores
from beetlesgallery.beetles_app.models import PlayerScore, RoiDifficulty
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer, MorphGamePlayer, MorphPartConsensus
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase
from beetlesgallery.beetles_app.testing import make_beetle, make_image

User = get_user_model()


class MorphologyPickerRulesTests(SimpleTestCase):
    def test_rename_labels_and_submode_aliases(self):
        self.assertEqual(rules.MODE_LABELS[rules.MATCH_BEETLE], "Morphology Picker")
        self.assertEqual(game_levels.ALL_GAME_MODE_MAP["morph_pair"][1], "Morphology Picker")
        self.assertEqual(rules.canonical_submode("match"), "match")
        self.assertEqual(rules.canonical_submode("pair"), "match")
        self.assertEqual(rules.canonical_submode("picker"), "match")
        self.assertEqual(rules.canonical_submode("match_beetle"), "match")

    def test_canonical_sex_conflicts_and_preference_scores(self):
        for male_tok in ("male", "Male", "M", "m", "males", "\u2642", "M?"):
            self.assertEqual(rules.canonical_sex(male_tok), "male", male_tok)
        for female_tok in ("female", "Female", "F", "f", "females", "\u2640", "F?"):
            self.assertEqual(rules.canonical_sex(female_tok), "female", female_tok)
        for neutral_tok in ("", None, "unknown", "both", "unsexed", "worker"):
            self.assertEqual(rules.canonical_sex(neutral_tok), "", repr(neutral_tok))

        self.assertTrue(rules.sex_conflicts("female", "male"))
        self.assertTrue(rules.sex_conflicts("F", "male"))
        self.assertTrue(rules.sex_conflicts("\u2640", "m"))
        self.assertTrue(rules.sex_conflicts("male", "female"))
        self.assertTrue(rules.sex_conflicts("M", "female"))
        self.assertTrue(rules.sex_conflicts("\u2642", "f"))

        # Matching sex or blank/unsexed never conflicts
        self.assertFalse(rules.sex_conflicts("male", "male"))
        self.assertFalse(rules.sex_conflicts("female", "female"))
        self.assertFalse(rules.sex_conflicts("", "male"))
        self.assertFalse(rules.sex_conflicts(None, "female"))
        self.assertFalse(rules.sex_conflicts("unknown", "male"))
        self.assertFalse(rules.sex_conflicts("female", ""))
        self.assertFalse(rules.sex_conflicts("male", None))

        # Preference ranking: explicit match (2) > unsexed fallback (1) > conflict (-1); unsexed fact (0)
        self.assertEqual(rules.sex_match_score("male", "male"), 2)
        self.assertEqual(rules.sex_match_score("", "male"), 1)
        self.assertEqual(rules.sex_match_score("female", "male"), -1)
        self.assertEqual(rules.sex_match_score("female", ""), 0)

    def test_option1_multi_select_scoring_and_retroactive_protection(self):
        # Single target: all right (+20) vs wrong (-10) vs multi-wrong capped at -20
        o_hit = rules.score_match_beetle_multi([1], [1], match_pts=20.0)
        self.assertEqual((o_hit.right, o_hit.points, o_hit.proof), (True, 20.0, True))

        o_miss = rules.score_match_beetle_multi([2], [1], match_pts=20.0)
        self.assertEqual((o_miss.right, o_miss.points, o_miss.proof), (False, -10.0, False))

        o_cap = rules.score_match_beetle_multi([0, 2, 3], [1], match_pts=20.0)
        self.assertEqual((o_cap.right, o_cap.points, o_cap.proof), (False, -20.0, False))

        # Multi-target: all right (+20), cautious 1 of 2 (+10, zero penalty), mixed 2 right + 1 wrong (+10)
        o_all2 = rules.score_match_beetle_multi([0, 3], [0, 3], match_pts=20.0)
        self.assertEqual((o_all2.right, o_all2.points, o_all2.proof), (True, 20.0, True))

        o_cautious = rules.score_match_beetle_multi([0], [0, 3], match_pts=20.0)
        self.assertEqual((o_cautious.right, o_cautious.points, o_cautious.proof), (True, 10.0, True))

        o_mixed = rules.score_match_beetle_multi([0, 3, 1], [0, 3], match_pts=20.0)
        self.assertEqual((o_mixed.right, o_mixed.points, o_mixed.proof), (None, 10.0, None))

        # Target marked not_visible is NEVER penalized as missed; picking remaining visible target earns full +20
        o_nv_partial = rules.score_match_beetle_multi([0], [0, 3], not_visible_slots=[3], match_pts=20.0)
        self.assertEqual((o_nv_partial.right, o_nv_partial.points, o_nv_partial.proof), (True, 20.0, True))

        # "None of the visible beetles match" when every target was marked not_visible -> fair positive credit, never negative
        o_none_fair = rules.score_match_beetle_multi(
            [], [0, 2], not_visible_slots=[0, 2], none_match=True, paid=True, match_pts=20.0,
        )
        self.assertIsNone(o_none_fair.right)
        self.assertIsNone(o_none_fair.proof)
        self.assertEqual(o_none_fair.points, 4.0)

        o_none_unpaid = rules.score_match_beetle_multi(
            [], [0], not_visible_slots=[0], none_match=True, paid=False, match_pts=20.0,
        )
        self.assertEqual(o_none_unpaid.points, 0.0)

        # "None of the visible beetles match" when a target remained visible -> normal miss penalty (-10)
        o_none_miss = rules.score_match_beetle_multi(
            [], [0, 2], not_visible_slots=[0], none_match=True, paid=True, match_pts=20.0,
        )
        self.assertEqual((o_none_miss.right, o_none_miss.points, o_none_miss.proof), (False, -10.0, False))

        # Retroactive protection: consensus later settles missed target 2 as not_visible -> penalty reversed!
        o_retro = rules.score_match_beetle_multi(
            [], [0, 2], not_visible_slots=[0], consensus_not_visible_slots=[2], none_match=True, paid=True, match_pts=20.0,
        )
        self.assertEqual(o_retro.points, 4.0)
        self.assertIsNone(o_retro.proof)

    def test_adaptive_grid_step_rules_4_6_9_strictly_capped_at_9(self):
        self.assertEqual(rules.PICKER_GRID_SIZES, (4, 6, 9))
        self.assertEqual(rules.picker_grid_size(1), 4)
        self.assertEqual(rules.picker_grid_size(2), 6)
        self.assertEqual(rules.picker_grid_size(3), 9)
        self.assertEqual(rules.picker_grid_size(99), 9)
        self.assertEqual(rules.picker_grid_size(0), 4)

        self.assertEqual(rules.picker_max_matches(4), 2)
        self.assertEqual(rules.picker_max_matches(6), 3)
        self.assertEqual(rules.picker_max_matches(9), 4)

        # 0 answers -> step 1 (4); 1 good -> still step 1; 2 good -> step 2 (6); 4 good -> step 3 (9)
        self.assertEqual(rules.compute_picker_step([], up_after=2), 1)
        self.assertEqual(rules.compute_picker_step(["good"], up_after=2), 1)
        self.assertEqual(rules.compute_picker_step(["good", "good"], up_after=2), 2)
        self.assertEqual(rules.compute_picker_step(["good", "good", "good", "good"], up_after=2), 3)
        # Strictly capped at step 3 (9 tiles) even after many good grids
        self.assertEqual(rules.compute_picker_step(["good"] * 20, up_after=2), 3)
        # 1 poor grid drops 1 step (9 -> 6 -> 4, never below 4)
        self.assertEqual(rules.compute_picker_step(["good"] * 4 + ["poor"], up_after=2), 2)
        self.assertEqual(rules.compute_picker_step(["good"] * 4 + ["poor", "poor"], up_after=2), 1)
        self.assertEqual(rules.compute_picker_step(["poor", "poor"], up_after=2), 1)
        # Neutral outcomes (None, e.g. fair none_match or cautious partial pick) do not penalize or advance
        self.assertEqual(rules.compute_picker_step(["good", None, "good"], up_after=2), 2)


class MorphologyPickerUIAndTemplateTests(MorphGameBase):
    def test_rename_clean_description_heading_checkboxes_nv_and_none_match_ui(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        # Dedicated page uses "Morphology Picker" everywhere, never "Morpho Pair" or old heading
        res = self.client.get(reverse("morph_pair_game"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["page_title"], "Morphology Picker")
        html = res.content.decode("utf-8")
        card_html = res.context["initial_card"]

        self.assertIn("Morphology Picker", html)
        self.assertNotIn("Morpho Pair", html)
        self.assertIn("Which of these beetle images show this description?", card_html)
        self.assertNotIn("Which of these beetles match this description?", card_html)
        self.assertNotIn("Which beetle matches this trait?", card_html)
        self.assertIn('data-testid="mg-trait-chip"', card_html)
        self.assertIn('data-testid="mg-term-word"', card_html)
        self.assertNotIn('data-testid="mg-term-info-btn"', card_html)

        # Multi-select checkboxes, no per-tile Not visible icon/button, None match toggle, and Submit button
        self.assertIn('type="checkbox" name="pick_slots"', card_html)
        self.assertNotIn('type="radio" name="pick" value="slot:', card_html)
        self.assertNotIn("data-mg-tile-nv", card_html)
        self.assertNotIn("fi-rr-eye-crossed", card_html)
        self.assertNotIn('title="Feature not visible in this photo"', card_html)
        self.assertIn('data-testid="mg-none-match"', card_html)
        self.assertIn('value="none_match"', card_html)
        self.assertIn("None of the visible beetles match", card_html)
        self.assertIn('data-testid="mg-answer"', card_html)
        self.assertIn("<span>Submit</span><kbd", card_html)
        self.assertIn("mg-match-grid--4", card_html)

        # No prose em-dashes or spaced en-dashes in rendered page
        self.assertNotIn("\u2014", html)
        self.assertNotIn("&mdash;", html)

        # CSS removes the cluttering rounded pill box around .mg-trait-chip
        root = Path(__file__).resolve().parents[1]
        css_src = (root / "static" / "css" / "morph_game.css").read_text(encoding="utf-8")
        chip_line = next(line for line in css_src.splitlines() if line.startswith(".mg-trait-chip {"))
        self.assertIn("border: 0;", chip_line)
        self.assertIn("border-radius: 0;", chip_line)
        self.assertIn("background: transparent;", chip_line)
        self.assertIn("padding: 0;", chip_line)
        for cls in (".mg-match-grid--4", ".mg-match-grid--6", ".mg-match-grid--9", ".mg-tile-nv", ".mg-none-match"):
            self.assertIn(cls, css_src)

        # Game home card also uses "Morphology Picker"
        home_html = self.client.get(reverse("game_home")).content.decode("utf-8")
        self.assertIn("Morphology Picker", home_html)
        self.assertNotIn("Morpho Pair", home_html)


class MorphologyPickerEngineAndFlowTests(MorphGameBase):
    def _seed_picker_pool(self, specs, *, target="elytral_apex.shape", group="elytral apex", region="elytra", aspect="shape"):
        """Create synthetic species + specimens + traits + optional RoiDifficulty/specimen_sex."""
        out = {}
        for idx, spec in enumerate(specs, start=1):
            sid = spec["id"]
            tx, img, b = self._make_species_with_specimen(
                sid,
                spec["name"],
                tribe=spec.get("tribe", "Testini"),
                genus=spec.get("genus", "Testus"),
                aspect=spec.get("photo_aspect", "dorsal"),
            )
            if spec.get("specimen_sex"):
                b.specimen_sex = spec["specimen_sex"]
                b.save(update_fields=["specimen_sex"])
            if spec.get("difficulty") is not None:
                RoiDifficulty.objects.update_or_create(
                    roi=b, defaults={"model_difficulty": float(spec["difficulty"])},
                )
            fact = self._add_trait(
                f"pk-{sid}-{idx}",
                sid,
                target=target,
                label=spec["state"],
                group=group,
                region=region,
                aspect=aspect,
                sex=spec.get("fact_sex", ""),
            )
            out[sid] = {"taxon": tx, "image": img, "beetle": b, "fact": fact}
        morph_game.clear_cache()
        return out

    def test_multi_select_generation_and_zero_leakage(self):
        specs = [
            {"id": "MS-1", "name": "Testus acuminata", "state": "acuminate"},
            {"id": "MS-2", "name": "Testus acutula", "state": "acuminate"},
            {"id": "MS-3", "name": "Alterus rotunda", "tribe": "Alterini", "genus": "Alterus", "state": "rounded"},
            {"id": "MS-4", "name": "Alterus truncata", "tribe": "Alterini", "genus": "Alterus", "state": "truncate"},
            {"id": "MS-5", "name": "Alterus emargina", "tribe": "Alterini", "genus": "Alterus", "state": "emarginate"},
        ]
        data = self._seed_picker_pool(specs)

        # Force randint to select the upper bound (2 matches in a 4-grid)
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: b):
            row = morph_game.next_question(self.player, submode="match", region="elytra", group="species:MS-1")

        self.assertIsNotNone(row)
        self.assertEqual(row.format, MorphGameAnswer.Format.MATCH_BEETLE)
        shown = row.shown
        self.assertEqual(shown["grid_size"], 4)
        self.assertEqual(len(shown["slots"]), 4)
        self.assertEqual(len(shown["target_slots"]), 2)
        self.assertEqual(shown["target_slot"], shown["target_slots"][0])

        target_set = set(shown["target_slots"])
        for idx, slot in enumerate(shown["slots"]):
            if idx in target_set:
                self.assertEqual(slot["state"], "acuminate")
            else:
                self.assertNotEqual(slot["state"], "acuminate")

        # Anti-cheat zero leakage check
        q = morph_game.question(row)
        self.assertEqual(q["grid_size"], 4)
        serialized = json.dumps(q)
        for forbidden in ("target_slots", "target_slot", "beetle_id", "species_id", "species_name", "specimen_sex"):
            self.assertNotIn(forbidden, q)
        for sp in data.values():
            self.assertNotIn(str(sp["beetle"].id), serialized)
            self.assertNotIn(sp["taxon"].scientific_name, serialized)

    def test_male_female_sex_filtering_excludes_opposite_sex_and_prefers_match(self):
        # 1. Male trait: female photos MUST NEVER appear as target OR distractor; male preferred over blank fallback
        specs = [
            {"id": "SX-1", "name": "Sexus alpha", "state": "concave", "fact_sex": "male", "specimen_sex": "female", "photo_aspect": "frontal"},
            {"id": "SX-2", "name": "Sexus beta", "state": "flat", "fact_sex": "male", "specimen_sex": "female", "photo_aspect": "frontal"},
            {"id": "SX-3", "name": "Sexus gamma", "state": "convex", "fact_sex": "male", "specimen_sex": "male", "photo_aspect": "frontal"},
            {"id": "SX-4", "name": "Sexus delta", "state": "sulcate", "fact_sex": "male", "specimen_sex": "", "photo_aspect": "frontal"},
            {"id": "SX-5", "name": "Sexus epsilon", "state": "carinate", "fact_sex": "male", "specimen_sex": "M", "photo_aspect": "frontal"},
        ]
        data = self._seed_picker_pool(
            specs, target="frons.surface", group="frons", region="head", aspect="surface",
        )
        # SX-1 only has a female photo -> cannot be served for a male trait!
        self.assertIsNone(morph_game.next_question(self.player, submode="match", region="head", group="species:SX-1"))

        # Give SX-1 an unsexed photo (blank) AND an explicit male photo -> male MUST be preferred over blank & female!
        b_sx1_blank = make_beetle(
            image=make_image(is_validated=True, image_width=2400, image_height=2400),
            taxon=data["SX-1"]["taxon"], bbox=None, bbox_is_validated=True, aspect="frontal",
            specimen_sex="", bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
        )
        b_sx1_male = make_beetle(
            image=make_image(is_validated=True, image_width=600, image_height=600),
            taxon=data["SX-1"]["taxon"], bbox=None, bbox_is_validated=True, aspect="frontal",
            specimen_sex="male", bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
        )
        morph_game.clear_cache()

        row_male = morph_game.next_question(self.player, submode="match", region="head", group="species:SX-1")
        self.assertIsNotNone(row_male)
        self.assertEqual(row_male.beetle_id, str(b_sx1_male.id))
        self.assertNotEqual(row_male.beetle_id, str(b_sx1_blank.id))
        slot_sp_ids = {s["species_id"] for s in row_male.shown["slots"]}
        # SX-2 (female-only specimen) MUST NEVER appear as a distractor!
        self.assertNotIn("SX-2", slot_sp_ids)
        # SX-4 (blank/unsexed specimen) IS allowed as fallback alongside SX-3 (male) and SX-5 (M)!
        self.assertIn("SX-4", slot_sp_ids)
        for s in row_male.shown["slots"]:
            self.assertFalse(rules.sex_conflicts(s.get("specimen_sex", ""), "male"))
        row_male.delete()

        # 2. Female trait: male photos MUST NEVER appear; female preferred over blank fallback
        f_specs = [
            {"id": "FS-1", "name": "Femina alpha", "state": "serrate", "fact_sex": "female", "specimen_sex": "female", "photo_aspect": "dorsal"},
            {"id": "FS-2", "name": "Femina beta", "state": "smooth", "fact_sex": "female", "specimen_sex": "male", "photo_aspect": "dorsal"},
            {"id": "FS-3", "name": "Femina gamma", "state": "granulate", "fact_sex": "female", "specimen_sex": "F", "photo_aspect": "dorsal"},
            {"id": "FS-4", "name": "Femina delta", "state": "punctate", "fact_sex": "female", "specimen_sex": "", "photo_aspect": "dorsal"},
            {"id": "FS-5", "name": "Femina epsilon", "state": "rugose", "fact_sex": "female", "specimen_sex": "\u2640", "photo_aspect": "dorsal"},
        ]
        self._seed_picker_pool(
            f_specs, target="pronotum.margin", group="pronotum", region="thorax", aspect="margin",
        )
        row_fem = morph_game.next_question(self.player, submode="match", region="thorax", group="species:FS-1")
        self.assertIsNotNone(row_fem)
        fem_sps = {s["species_id"] for s in row_fem.shown["slots"]}
        self.assertNotIn("FS-2", fem_sps)
        for s in row_fem.shown["slots"]:
            self.assertFalse(rules.sex_conflicts(s.get("specimen_sex", ""), "female"))

    def test_multi_select_submit_per_tile_not_visible_and_none_match_option1_flow(self):
        specs = [
            {"id": "NV-1", "name": "Visus alpha", "state": "acuminate"},
            {"id": "NV-2", "name": "Visus beta", "state": "acuminate"},
            {"id": "NV-3", "name": "Alterus gamma", "tribe": "Alterini", "genus": "Alterus", "state": "rounded"},
            {"id": "NV-4", "name": "Alterus delta", "tribe": "Alterini", "genus": "Alterus", "state": "truncate"},
        ]
        self._seed_picker_pool(specs)
        self.client.force_login(self.player)

        # 1. Mark one of two target slots as not_visible, select the remaining visible target -> full +20 pts!
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: b):
            row1 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:NV-1")
        self.assertEqual(len(row1.shown["target_slots"]), 2)
        t0, t1 = row1.shown["target_slots"]
        t1_bid = row1.shown["slots"][t1]["beetle_id"]

        res1 = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(row1.pk), "pick_slots": [str(t0)], "not_visible_slots": str(t1)},
        )
        self.assertEqual(res1.status_code, 200)
        row1.refresh_from_db()
        self.assertEqual(row1.points, 20.0)
        self.assertTrue(row1.right)
        self.assertEqual(row1.shown["not_visible_slots"], [t1])
        self.assertIn(t1_bid, row1.shown["not_visible_beetle_ids"])
        # MorphPartConsensus records the player's angle-visibility feedback cleanly without a DB migration
        cons1 = MorphPartConsensus.objects.get(beetle_id=t1_bid, body_part="elytral apex")
        self.assertEqual(cons1.n_not_visible, 1)
        # Result card renders clean Find Them All style grid (Image #N labels, no verbose per-tile pill clutter)
        res1_html = res1.json()["card"]
        self.assertIn("mg-match-grid--4", res1_html)
        self.assertIn("mg-match-grid--results", res1_html)
        self.assertIn("mg-pill--num", res1_html)
        self.assertNotIn("mg-pill--nv", res1_html)
        self.assertNotIn("mg-pill--mine", res1_html)
        self.assertNotIn('data-testid="mg-result-summary"', res1_html)

        # 2. Mark ALL targets not_visible + submit "none_match" -> fair positive credit (+4 pts), zero penalty!
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: b):
            row2 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:NV-2")
        self.assertIsNotNone(row2)
        all_targets = row2.shown["target_slots"]
        res2 = self.client.post(
            reverse("morph_game_answer"),
            {
                "id": str(row2.pk),
                "pick": "none_match",
                "not_visible_slots": ",".join(str(i) for i in all_targets),
            },
        )
        self.assertEqual(res2.status_code, 200)
        row2.refresh_from_db()
        self.assertEqual(row2.points, 4.0)
        self.assertIsNone(row2.right)
        self.assertIn("Recorded. None of the visible beetles matched.", res2.json()["card"])

    def test_retroactive_penalty_reversal_when_consensus_settles_target_not_visible(self):
        specs = [
            {"id": "RT-1", "name": "Retrus alpha", "state": "acuminate"},
            {"id": "RT-2", "name": "Retrus beta", "state": "rounded"},
            {"id": "RT-3", "name": "Retrus gamma", "state": "truncate"},
            {"id": "RT-4", "name": "Retrus delta", "state": "emarginate"},
        ]
        self._seed_picker_pool(specs)
        self.client.force_login(self.player)

        # Seed baseline positive score so PlayerScore penalty & reversal are clearly observable
        row_seed = morph_game.next_question(self.player, submode="match", region="elytra", group="species:RT-2")
        morph_game.answer(self.player, row_seed.pk, pick_slots=row_seed.shown["target_slots"])
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.player.pk).points, 20.0)

        # Player submits "none_match" WITHOUT marking target slot not_visible -> penalized -10.0 pts
        row = morph_game.next_question(self.player, submode="match", region="elytra", group="species:RT-1")
        self.assertIsNotNone(row)
        target_slot = row.shown["target_slots"][0]
        target_bid = row.shown["slots"][target_slot]["beetle_id"]

        ans, fresh = morph_game.answer(self.player, row.pk, pick="none_match")
        self.assertTrue(fresh)
        self.assertEqual(ans.points, -10.0)
        self.assertFalse(ans.right)
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.player.pk).points, 10.0)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 10.0)

        # Later, MorphPartConsensus settles that missed target (target_bid, "elytral apex") as not_visible=True
        cons, _ = MorphPartConsensus.objects.update_or_create(
            beetle_id=target_bid,
            body_part="elytral apex",
            defaults={
                "subject": "species:RT-1",
                "body_region": "elytra",
                "not_visible": True,
                "settled": True,
                "curator_verified": True,
                "curator": self.curator,
            },
        )
        n_changed, changed_players = scores.rescore_part(target_bid, "elytral apex", consensus_row=cons)
        self.assertEqual(n_changed, 1)
        self.assertIn(self.player.pk, changed_players)

        # Penalty is AUTOMATICALLY reversed retroactively!
        ans.refresh_from_db()
        self.assertEqual(ans.points, 4.0)
        self.assertTrue(ans.right)
        self.assertIsNone(scores.row_proof(ans))
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.player.pk).points, 24.0)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 24.0)

    def test_three_proven_players_picker_not_visible_settles_consensus_and_reverses_penalty(self):
        specs = [
            {"id": "CM-1", "name": "Commus alpha", "state": "acuminate"},
            {"id": "CM-2", "name": "Commus beta", "state": "rounded"},
            {"id": "CM-3", "name": "Commus gamma", "state": "truncate"},
            {"id": "CM-4", "name": "Commus delta", "state": "emarginate"},
        ]
        self._seed_picker_pool(specs)

        # Player misses target via none_match -> penalized -10.0 pts
        row = morph_game.next_question(self.player, submode="match", region="elytra", group="species:CM-1")
        target_slot = row.shown["target_slots"][0]
        target_bid = row.shown["slots"][target_slot]["beetle_id"]
        ans, _ = morph_game.answer(self.player, row.pk, pick="none_match")
        self.assertEqual(ans.points, -10.0)
        self.assertFalse(ans.right)

        # 3 distinct proven players (each with 5 passed checks so count_again preserves proven=True)
        # mark that exact tile not_visible in Morphology Picker
        for i in range(3):
            p = User.objects.create_user(f"proven_picker_{i}", password="pw")
            for k in range(5):
                MorphGameAnswer.objects.create(
                    player=p,
                    question=f"prov-{i}-{k}",
                    format=MorphGameAnswer.Format.CHECK_PHOTO,
                    kind=MorphGameAnswer.Kind.SETTLED,
                    subject="species:SEED",
                    body_part="pronotum",
                    body_region="thorax",
                    beetle_id=f"seed-bid-{k}",
                    choice=MorphGameAnswer.Choice.MATCH,
                    pin_check=True,
                    pin_hit=True,
                    pin_x=0.5,
                    pin_y=0.5,
                    right=True,
                    points=15.0,
                    paid=True,
                )
            scores.count_again([p.pk])
            self.assertTrue(MorphGamePlayer.objects.get(pk=p.pk).proven)
            p_row = morph_game.next_question(p, submode="match", region="elytra", group="species:CM-1")
            p_slot = next(idx for idx, s in enumerate(p_row.shown["slots"]) if s["beetle_id"] == target_bid)
            morph_game.answer(p, p_row.pk, pick="none_match", not_visible_slots=[p_slot])

        cons = MorphPartConsensus.objects.get(beetle_id=target_bid, body_part="elytral apex")
        self.assertTrue(cons.settled)
        self.assertTrue(cons.not_visible)
        self.assertEqual(cons.n_not_visible, 3)

        # Original player's penalty is automatically reversed without manual rescoring!
        ans.refresh_from_db()
        self.assertEqual(ans.points, 4.0)
        self.assertTrue(ans.right)

    def test_adaptive_grid_scaling_4_6_9_cap_fallback_and_distractor_difficulty(self):
        # 12 synthetic species: 5 close relatives (same genus Testus, high RoiDifficulty 0.85) +
        # 7 distant relatives (different tribe Alterini/Farrini, low RoiDifficulty 0.15)
        specs = [
            {"id": "SC-01", "name": "Testus target", "tribe": "Testini", "genus": "Testus", "state": "acuminate", "difficulty": 0.50},
            {"id": "SC-02", "name": "Testus close1", "tribe": "Testini", "genus": "Testus", "state": "rounded", "difficulty": 0.90},
            {"id": "SC-03", "name": "Testus close2", "tribe": "Testini", "genus": "Testus", "state": "truncate", "difficulty": 0.88},
            {"id": "SC-04", "name": "Testus close3", "tribe": "Testini", "genus": "Testus", "state": "emarginate", "difficulty": 0.85},
            {"id": "SC-05", "name": "Testus close4", "tribe": "Testini", "genus": "Testus", "state": "obtuse", "difficulty": 0.82},
            {"id": "SC-06", "name": "Alterus far1", "tribe": "Alterini", "genus": "Alterus", "state": "rounded", "difficulty": 0.10},
            {"id": "SC-07", "name": "Alterus far2", "tribe": "Alterini", "genus": "Alterus", "state": "truncate", "difficulty": 0.12},
            {"id": "SC-08", "name": "Alterus far3", "tribe": "Alterini", "genus": "Alterus", "state": "emarginate", "difficulty": 0.15},
            {"id": "SC-09", "name": "Alterus far4", "tribe": "Alterini", "genus": "Alterus", "state": "obtuse", "difficulty": 0.18},
            {"id": "SC-10", "name": "Farrus far5", "tribe": "Farrini", "genus": "Farrus", "state": "acute", "difficulty": 0.20},
            {"id": "SC-11", "name": "Farrus far6", "tribe": "Farrini", "genus": "Farrus", "state": "spatulate", "difficulty": 0.22},
            {"id": "SC-12", "name": "Farrus far7", "tribe": "Farrini", "genus": "Farrus", "state": "sinuate", "difficulty": 0.25},
        ]
        self._seed_picker_pool(specs)

        # Step 1 (fresh player): 4-tile grid preferring distant-tribe & easier distractors
        self.assertEqual(scores.picker_step(self.player), 1)
        r1 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-01")
        self.assertIsNotNone(r1)
        self.assertEqual(len(r1.shown["slots"]), 4)
        self.assertEqual(r1.shown["grid_step"], 1)
        step1_decoys = {
            s["species_id"] for i, s in enumerate(r1.shown["slots"]) if i not in set(r1.shown["target_slots"])
        }
        # All 3 distractors at step 1 come from the distant, easier pool (SC-06..SC-12), not hard close relatives
        self.assertTrue(step1_decoys <= {"SC-06", "SC-07", "SC-08", "SC-09", "SC-10", "SC-11", "SC-12"}, step1_decoys)
        morph_game.answer(self.player, r1.pk, pick_slots=r1.shown["target_slots"])

        # 2nd good grid -> advances to Step 2 (6 tiles)
        r2 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-06")
        self.assertEqual(len(r2.shown["slots"]), 4)
        morph_game.answer(self.player, r2.pk, pick_slots=r2.shown["target_slots"])
        self.assertEqual(scores.picker_step(self.player), 2)

        # Step 2 generates a 6-tile grid
        r3 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-07")
        self.assertIsNotNone(r3)
        self.assertEqual(len(r3.shown["slots"]), 6)
        self.assertEqual(r3.shown["grid_step"], 2)
        morph_game.answer(self.player, r3.pk, pick_slots=r3.shown["target_slots"])

        # 4th good grid -> advances to Step 3 (9 tiles)
        r4 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-08")
        self.assertEqual(len(r4.shown["slots"]), 6)
        morph_game.answer(self.player, r4.pk, pick_slots=r4.shown["target_slots"])
        self.assertEqual(scores.picker_step(self.player), 3)

        # Step 3 generates a 9-tile grid (strictly capped at 9) and prefers hard same-genus look-alikes!
        r5 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-02")
        self.assertIsNotNone(r5)
        self.assertEqual(len(r5.shown["slots"]), 9)
        self.assertEqual(r5.shown["grid_step"], 3)
        r5_sp_ids = {s["species_id"] for s in r5.shown["slots"]}
        # Hard close relatives in genus Testus (SC-01, SC-03, SC-04, SC-05) are prioritized at Step 3!
        for hard_rel in ("SC-01", "SC-03", "SC-04", "SC-05"):
            self.assertIn(hard_rel, r5_sp_ids)

        # Answering more good grids stays strictly capped at 9 tiles
        morph_game.answer(self.player, r5.pk, pick_slots=r5.shown["target_slots"])
        r6 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-03")
        self.assertEqual(len(r6.shown["slots"]), 9)
        morph_game.answer(self.player, r6.pk, pick_slots=r6.shown["target_slots"])
        self.assertEqual(scores.picker_step(self.player), 3)

        # Graceful fallback at Step 3: character with 6 eligible species builds a 6-tile grid,
        # and character with only 4 eligible species builds a 4-tile grid!
        for idx, (sid, st) in enumerate((
            ("SC-01", "convex"), ("SC-02", "flat"), ("SC-03", "concave"),
            ("SC-04", "sulcate"), ("SC-05", "carinate"), ("SC-06", "foveate"),
        ), start=1):
            self._add_trait(
                f"fb-p6-{idx}", sid, target="pronotum.profile6", label=st,
                group="pronotum", region="thorax", aspect="profile",
            )
        morph_game.clear_cache()
        r_fb6 = morph_game.next_question(self.player, submode="match", region="thorax")
        self.assertIsNotNone(r_fb6)
        self.assertEqual(len(r_fb6.shown["slots"]), 6)
        r_fb6.delete()

        for idx, (sid, st) in enumerate((
            ("SC-01", "smooth"), ("SC-02", "punctate"), ("SC-03", "granulate"), ("SC-04", "rugose"),
        ), start=1):
            self._add_trait(
                f"fb-p4-{idx}", sid, target="scutellum.texture", label=st,
                group="scutellum", region="scutellum", aspect="texture",
            )
        morph_game.clear_cache()
        # Focus on SC-01 with a 4-species scutellum character (only 4 species have scutellum.texture)
        r_fb4 = morph_game._make_match_beetle(
            self.player,
            [f for f in morph_game._visible_trait_facts(subjects=["species:SC-01"]) if f.target == "scutellum.texture"],
            [f for f in morph_game._visible_trait_facts(subjects=[f"species:SC-0{i}" for i in range(1, 5)]) if f.target == "scutellum.texture"],
            *morph_game._hydrate_beetles([e for sid in ("SC-01", "SC-02", "SC-03", "SC-04") for e in morph_game._eligible_pool()[sid]]),
            {},
            set(),
            set(),
            picker_step=3,
        )
        self.assertIsNotNone(r_fb4)
        self.assertEqual(len(r_fb4.shown["slots"]), 4)
        r_fb4.delete()

        # Poor grid at Step 3 drops smoothly back down to Step 2 (6 tiles)
        r7 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-04")
        wrong_slot = next(i for i in range(len(r7.shown["slots"])) if i not in set(r7.shown["target_slots"]))
        morph_game.answer(self.player, r7.pk, pick_slots=[wrong_slot])
        self.assertEqual(scores.picker_step(self.player), 2)
        r8 = morph_game.next_question(self.player, submode="match", region="elytra", group="species:SC-05")
        self.assertEqual(len(r8.shown["slots"]), 6)
