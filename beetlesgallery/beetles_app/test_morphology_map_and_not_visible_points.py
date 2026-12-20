"""
Regression tests for:
1. Renaming "Morpho Locate" to "Morphology Map" across every user-facing UI surface while keeping internal
   keys ("morph_locate", submode="locate") and route /game/morphology/locate/ intact.
2. Concise, non-repetitive Morphology Map question & submission/result cards (removing repeated body-part
   summary boxes on pin-only results, redundant tutorial sentences, and noisy Enter/Space hints).
3. Rebalanced Morphology Map points scaled by anatomical part difficulty (large 0.7x, medium 1.0x, fine 1.5x)
   plus flat small positive credit (+0.5 pts) for "Not visible in this photo" on open/agreed photos (0.0 on
   settled-visible checks), tunable via GAME_POINTS_MORPH_* and preserved across recompute_game_scores.
"""
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import (
    fact_game,
    game_levels,
    game_tuning,
    morph_game,
    morph_game_rules as rules,
    morph_game_scores as scores,
    orient_game,
)
from beetlesgallery.beetles_app.models import (
    GamePreference,
    GameTuning,
    MorphGameAnswer,
    MorphGamePlayer,
    MorphPartConsensus,
    PlayerScore,
)
from beetlesgallery.beetles_app.templatetags.fact_game_tags import signed_points
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase

User = get_user_model()
REPO_ROOT = Path(settings.BASE_DIR)
APP_ROOT = REPO_ROOT / "beetlesgallery"
PROSE_DASH_RE = re.compile(r"\u2014|&mdash;|\u2013|&ndash;| - ", re.IGNORECASE)


class MorphologyMapRenameAndHygieneTests(SimpleTestCase):
    def test_internal_keys_and_urls_unchanged_while_display_name_is_morphology_map(self):
        self.assertEqual(rules.MODE_LABELS[rules.CHECK_PHOTO], "Morphology Map")
        self.assertEqual(game_levels.ALL_GAME_MODE_MAP["morph_locate"][1], "Morphology Map")
        self.assertIn("morph_locate", game_levels.ALL_GAME_MODE_KEYS)
        self.assertEqual(reverse("morph_locate_game"), "/game/morphology/locate/")
        self.assertEqual(rules.canonical_submode("locate"), "locate")
        self.assertEqual(rules.canonical_submode("check_photo"), "locate")

    def test_zero_morpho_locate_strings_in_templates_js_or_app_python(self):
        files = [
            *sorted((APP_ROOT / "templates").rglob("*.html")),
            *sorted((APP_ROOT / "static" / "js").glob("*.js")),
            *(
                p for p in sorted((APP_ROOT / "beetles_app").rglob("*.py"))
                if not p.name.startswith("test_") and "migrations" not in p.parts
            ),
        ]
        offenders = []
        for path in files:
            text = path.read_text(encoding="utf-8")
            if re.search(r"morpho\s+locate", text, re.IGNORECASE):
                offenders.append(str(path.relative_to(REPO_ROOT)))
        self.assertEqual(offenders, [], f"Old 'Morpho Locate' label left in: {offenders}")

    def test_no_em_dashes_en_dashes_or_spaced_hyphens_in_morphology_ui_copy(self):
        checked_templates = [
            APP_ROOT / "templates" / "beetles" / "morph_game.html",
            APP_ROOT / "templates" / "beetles" / "includes" / "morph_game_question.html",
            APP_ROOT / "templates" / "beetles" / "includes" / "morph_game_result.html",
            APP_ROOT / "templates" / "beetles" / "includes" / "morph_game_how.html",
            APP_ROOT / "templates" / "beetles" / "includes" / "game_split.html",
        ]
        for path in checked_templates:
            text = path.read_text(encoding="utf-8")
            cleaned = re.sub(r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|<!--.*?-->", "", text, flags=re.S)
            self.assertIsNone(PROSE_DASH_RE.search(cleaned), f"Dash found in {path.name}")

        morph_group = next(items for title, items in game_tuning.GROUPS if "Morphology" in title)
        for item in morph_group:
            for field in (item["label"], item["help"]):
                self.assertIsNone(PROSE_DASH_RE.search(field), f"Dash found in tunable {item['key']}: {field!r}")
        for game_name, what, _pts in game_tuning.examples():
            if "Morphology" in game_name or "Morpho" in game_name:
                self.assertIsNone(PROSE_DASH_RE.search(f"{game_name} {what}"))
        for rule_name, _ok, why in game_tuning.checks():
            if "Morphology" in rule_name:
                self.assertIsNone(PROSE_DASH_RE.search(f"{rule_name} {why}"))

    def test_signed_points_preserves_half_point_and_small_fractional_values(self):
        self.assertEqual(signed_points(0.5), "+0.5")
        self.assertEqual(signed_points(0.25), "+0.3")
        self.assertEqual(signed_points(-0.5), "\u22120.5")
        self.assertEqual(signed_points(2.0), "+2")
        self.assertEqual(signed_points(3.5), "+3.5")
        self.assertEqual(signed_points(-3.5), "\u22123.5")
        self.assertEqual(signed_points(4.5), "+4.5")
        self.assertEqual(signed_points(7.5), "+7.5")
        self.assertEqual(signed_points(-7.5), "\u22127.5")
        self.assertEqual(signed_points(1200.0), "+1\u202f200")
        self.assertEqual(signed_points(0.0), "0")

    def test_part_difficulty_scaling_rules_large_medium_fine_and_flat_not_visible(self):
        self.assertEqual(rules.part_difficulty_multiplier(rules.RADIUS_LARGE), 0.7)
        self.assertEqual(rules.part_difficulty_multiplier(rules.RADIUS_MEDIUM), 1.0)
        self.assertEqual(rules.part_difficulty_multiplier(rules.RADIUS_FINE), 1.5)

        gold = rules.ConsensusState(settled=True, not_visible=False, x=0.5, y=0.5, curator_verified=True)
        nv_gold = rules.ConsensusState(settled=True, not_visible=True, curator_verified=False)

        # (radius, open_pin, check_hit, check_miss, open_plus_consensus)
        expected_tiers = [
            (rules.RADIUS_LARGE, 2.0, 3.5, -3.5, 4.0),
            (rules.RADIUS_MEDIUM, 3.0, 5.0, -5.0, 6.0),
            (rules.RADIUS_FINE, 4.5, 7.5, -7.5, 9.0),
        ]
        for radius, exp_open, exp_hit, exp_miss, exp_retro in expected_tiers:
            with self.subTest(radius=radius):
                o_open = rules.score_check_photo(
                    "match", "real", pin_check=False, pin_only=True, pin_x=0.5, pin_y=0.5, consensus=None, radius=radius,
                )
                o_retro = rules.score_check_photo(
                    "match", "real", pin_check=False, pin_only=True, pin_x=0.5, pin_y=0.5, consensus=gold, radius=radius,
                )
                o_hit = rules.score_check_photo(
                    "match", "settled", pin_check=True, pin_only=True, pin_x=0.5, pin_y=0.5, consensus=gold, radius=radius,
                )
                o_miss = rules.score_check_photo(
                    "match", "settled", pin_check=True, pin_only=True, pin_x=0.95, pin_y=0.95, consensus=gold, radius=radius,
                )
                o_nv_open = rules.score_check_photo(
                    "not_visible", "real", pin_check=False, consensus=None, radius=radius,
                )
                o_nv_agreed = rules.score_check_photo(
                    "not_visible", "real", pin_check=False, consensus=nv_gold, radius=radius,
                )
                o_nv_vis = rules.score_check_photo(
                    "not_visible", "settled", pin_check=True, consensus=gold, radius=radius,
                )
                self.assertEqual(o_open.points, exp_open)
                self.assertEqual(o_retro.points, exp_retro)
                self.assertEqual(o_hit.points, exp_hit)
                self.assertEqual(o_miss.points, exp_miss)
                # Not visible is flat +0.5 regardless of part size, and 0.0 on settled visible checks
                self.assertEqual(o_nv_open.points, 0.5)
                self.assertEqual(o_nv_agreed.points, 0.5)
                self.assertEqual(o_nv_vis.points, 0.0)
                self.assertLess(o_nv_open.points, o_open.points)

        # Morpho Pair stays unchanged (+20 / -10)
        self.assertEqual(rules.score_match_beetle("match", "real").points, 20.0)
        self.assertEqual(rules.score_match_beetle("wrong_opt", "real").points, -10.0)

    def test_is_pinnable_part_rejects_body_abstract_and_concealed_and_accepts_clickable_parts(self):
        rejected = (
            "",
            "   ",
            "body",
            "whole body",
            "body shape",
            "body colour",
            "overall",
            "habitus",
            "general",
            "beetle",
            "specimen",
            "insect",
            "adult",
            "imago",
            "cuticle",
            "integument",
            "exoskeleton",
            "size",
            "length",
            "width",
            "ratio",
            "proportion",
            "proportions",
            "colour",
            "color",
            "lustre",
            "vestiture",
            "pubescence",
            "sculpture",
            "punctation",
            "surface",
            "shape",
            "outline",
            "profile",
            "comparison",
            "morphological comparison",
            "sexual dimorphism",
            "dimorphism",
            "slope",
            "curvature",
            "relief",
            "armature",
            "ocellus",
            "ocelli",
            "labrum",
            "tergite",
            "tergites",
            "abdominal tergite",
            "postnotum",
            "spiracle",
            "spiracles",
            "stridulatory organ",
            "stridulatory",
            "wings",
            "wing",
            "hindwing",
            "genitalia",
            "internal",
            "proventriculus",
            "mycangium",
            "mycangia",
            "aedeagus",
            "spermatheca",
            "ovipositor",
            "tegmen",
            "spiculum",
            "endophallus",
        )
        for bad in rejected:
            with self.subTest(rejected=bad):
                self.assertFalse(rules.is_pinnable_part(bad), f"Should reject {bad!r}")

        # Visible trait helper still permits whole-body habitus traits for Morpho Pair comparisons
        self.assertTrue(rules.is_visible_trait("body", "body", "shape", "body.shape"))
        self.assertFalse(rules.is_pinnable_part("body", "body", "shape"))
        self.assertEqual(morph_game._fact_body_part_fields("", "", ""), "")
        self.assertNotIn("body", [key for key, _ in rules.MAP_BODY_GROUPS])

        accepted = (
            ("head", "head"),
            ("frons", "head"),
            ("vertex", "head"),
            ("occiput", "head"),
            ("gena", "head"),
            ("postgena", "head"),
            ("epistoma", "head"),
            ("clypeus", "head"),
            ("eye", "head"),
            ("mandible", "head"),
            ("maxilla", "head"),
            ("maxillary palp", "head"),
            ("labium", "head"),
            ("labial palp", "head"),
            ("mentum", "head"),
            ("submentum", "head"),
            ("pregula", "head"),
            ("gula", "head"),
            ("rostrum", "head"),
            ("antenna", "antenna"),
            ("antennal scrobe", "antenna"),
            ("antennal scape", "antenna"),
            ("pedicel", "antenna"),
            ("funicle", "antenna"),
            ("antennal club", "antenna"),
            ("thorax", "thorax"),
            ("prothorax", "thorax"),
            ("mesothorax", "thorax"),
            ("metathorax", "thorax"),
            ("pronotum", "thorax"),
            ("pronotal anterior margin", "thorax"),
            ("pronotal anterior slope", "thorax"),
            ("pronotal summit", "thorax"),
            ("pronotal disc", "thorax"),
            ("pronotal posterior area", "thorax"),
            ("pronotal base", "thorax"),
            ("pronotal side", "thorax"),
            ("prosternum", "thorax"),
            ("prosternal process", "thorax"),
            ("propleuron", "thorax"),
            ("hypomeron", "thorax"),
            ("mesosternum", "thorax"),
            ("mesepisternum", "thorax"),
            ("mesepimeron", "thorax"),
            ("metasternum", "thorax"),
            ("metepisternum", "thorax"),
            ("metepimeron", "thorax"),
            ("scutellum", "scutellum"),
            ("elytra", "elytra"),
            ("elytral base", "elytra"),
            ("elytral disc", "elytra"),
            ("elytral declivity", "elytra"),
            ("elytral apex", "elytra"),
            ("elytral margin", "elytra"),
            ("elytral suture", "elytra"),
            ("elytral epipleuron", "elytra"),
            ("elytral humeral angle", "elytra"),
            ("striae", "elytra"),
            ("interstriae", "elytra"),
            ("suture", "elytra"),
            ("legs", "legs"),
            ("coxa", "legs"),
            ("procoxa", "legs"),
            ("mesocoxa", "legs"),
            ("metacoxa", "legs"),
            ("trochanter", "legs"),
            ("femur", "legs"),
            ("tibia", "legs"),
            ("protibia", "legs"),
            ("mesotibia", "legs"),
            ("metatibia", "legs"),
            ("tarsus", "legs"),
            ("tarsal segment", "legs"),
            ("claw", "legs"),
            ("abdomen", "abdomen"),
            ("abdominal ventrite", "abdomen"),
            ("sternite", "abdomen"),
            ("pygidium", "abdomen"),
            ("asperities", "thorax"),
            ("carina", "head"),
            ("sulcus", "elytra"),
            ("fovea", "thorax"),
            ("callus", "elytra"),
            ("costae", "elytra"),
            ("median line", "head"),
            ("denticles", "legs"),
            ("tubercles", "elytra"),
            ("granules", "elytra"),
            ("spines", "elytra"),
            ("uncus", "legs"),
            ("flange", "elytra"),
        )
        for part, reg in accepted:
            with self.subTest(accepted=part):
                self.assertTrue(rules.is_pinnable_part(part, reg), f"Should accept {part!r} ({reg!r})")


class MorphologyMapRenderedPagesTests(MorphGameBase):
    def setUp(self):
        super().setUp()
        game_tuning.forget()
        self.addCleanup(game_tuning.forget)

    def test_morphology_map_appears_across_all_game_pages_and_morpho_locate_never_renders(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        # 1. Game Home (unlocked Morphology)
        home_html = self.client.get(reverse("game_home")).content.decode("utf-8")
        self.assertIn("Morphology Map", home_html)
        self.assertIn('aria-label="Play Morphology Map"', home_html)
        self.assertNotIn("Morpho Locate", home_html)

        # 2. Game Home (Level 1 player: Morphology Map is open from Level 1, Morphology Picker unlocks at Level 3)
        GamePreference.objects.filter(player=self.player).update(kept_perks=[], granted_perks=[])
        locked_home_html = self.client.get(reverse("game_home")).content.decode("utf-8")
        self.assertIn('aria-label="Play Morphology Map"', locked_home_html)
        self.assertIn('aria-label="Morphology Picker: unlocks at level 3"', locked_home_html)
        self.assertIn(">Morphology Map<", locked_home_html)
        self.assertNotIn("Morpho Locate", locked_home_html)

        # 3. Game Unlocks
        unlocks_html = self.client.get(reverse("game_unlocks")).content.decode("utf-8")
        self.assertIn("Morphology Map", unlocks_html)
        self.assertNotIn("Morpho Locate", unlocks_html)

        # 4. Game How-to
        how_html = self.client.get(reverse("game_how")).content.decode("utf-8")
        self.assertIn("Morphology Map", how_html)
        self.assertNotIn("Morpho Locate", how_html)
        self.assertNotIn("Locate &amp; Check", how_html)

        # 5. Game Mode Picker on Game Play (mixed) & dedicated Morphology Map page
        GamePreference.objects.filter(player=self.player).update(kept_perks=["morphology"])
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            mixed_html = self.client.get(reverse("game_play", args=["mixed"])).content.decode("utf-8")
        self.assertIn('data-gmp-mode="morph_locate"', mixed_html)
        self.assertIn("Morphology Map", mixed_html)
        self.assertNotIn("Morpho Locate", mixed_html)

        loc_res = self.client.get(reverse("morph_locate_game"))
        self.assertEqual(loc_res.status_code, 200)
        self.assertEqual(loc_res.context["page_title"], "Morphology Map")
        loc_html = loc_res.content.decode("utf-8")
        self.assertIn("<title>Morphology Map |", loc_html)
        self.assertIn('<h1 class="page-title">Morphology Map</h1>', loc_html)
        self.assertIn("<dt>Morphology Map</dt>", loc_html)
        self.assertIn("+2 to +4.5 pts", loc_html)
        self.assertIn("+3.5 to +7.5 pts", loc_html)
        self.assertIn("+0.5 pts on open or agreed photos", loc_html)
        self.assertNotIn("Morpho Locate", loc_html)

        # Question card has no redundant tutorial text or "Not visible and Skip cost nothing." footer
        loc_card = loc_res.context["initial_card"]
        self.assertNotIn("Tap directly on the beetle photo to place your pin", loc_card)
        self.assertNotIn("cost nothing", loc_card)

        # Main /game/morphology/ submode bar also renders Morphology Map
        main_html = self.client.get(reverse("morph_game")).content.decode("utf-8")
        self.assertIn('data-testid="mg-submode-locate"', main_html)
        self.assertIn(">Morphology Map</button>", main_html)
        self.assertNotIn("Morpho Locate", main_html)

        # Morphology Map focus filter excludes "Body & overall"
        self.assertNotIn('value="body"', loc_html)
        self.assertNotIn("Body &amp; overall", loc_html)

    def test_morphology_map_never_serves_body_or_non_clickable_parts_and_evicts_stale_pending(self):
        # Species with ONLY non-pinnable facts ("body", "integument", "morphological comparison", "ocellus", "tergite")
        _, _, beetle = self._make_species_with_specimen("NP-1", "Nonpinnus alpha", aspect="dorsal")
        for idx, (reg, grp, asp, tgt, lbl) in enumerate((
            ("body", "body", "shape", "body.shape", "cylindrical"),
            ("body", "whole body", "colour", "body.colour", "black"),
            ("body", "integument", "lustre", "integument.lustre", "shining"),
            ("body", "morphological comparison", "ratio", "comparison.ratio", "stout"),
            ("head", "ocellus", "presence", "ocellus.presence", "present"),
            ("abdomen", "tergite", "sculpture", "tergite.sculpture", "smooth"),
            ("body", "size", "length", "size.length", "elongate"),
        ), start=1):
            self._add_trait(f"np-f-{idx}", "NP-1", target=tgt, label=lbl, group=grp, region=reg, aspect=asp)
        morph_game.clear_cache()

        # Morphology Map is unavailable and produces zero questions for non-pinnable-only species
        self.assertFalse(morph_game.available(submode="locate"))
        self.assertIsNone(morph_game.next_question(self.player, submode="locate"))

        # General morphology availability still sees visible whole-body traits (for Morpho Pair comparisons)
        self.assertTrue(morph_game.available())

        # Adding a genuine clickable part ("pronotum") makes Morphology Map available and ONLY serves "pronotum"
        pron = self._add_trait(
            "np-f-pron", "NP-1", target="pronotum.sculpture", label="smooth",
            group="pronotum", region="thorax", aspect="sculpture",
        )
        # Pre-seed a stale pending "body" question row to verify next_question evicts it cleanly
        stale = MorphGameAnswer.objects.create(
            player=self.player,
            question="stale-body-q",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id="np-f-1",
            subject="species:NP-1",
            character="body.shape",
            body_part="body",
            body_region="body",
            beetle_id=str(beetle.id),
            shown={"format": "check_photo", "mode": "pin", "recorded_state": "cylindrical", "aspect": "dorsal"},
        )
        morph_game.clear_cache()
        self.assertTrue(morph_game.available(submode="locate"))
        served = morph_game.next_question(self.player, submode="locate")
        self.assertIsNotNone(served)
        self.assertEqual(served.body_part, "pronotum")
        self.assertEqual(served.fact_id, pron.fact_id)
        self.assertFalse(MorphGameAnswer.objects.filter(pk=stale.pk).exists())

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=0.0)
    def test_pin_only_result_card_removes_repetitive_body_part_copy_while_mcq_keeps_summary(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        res_next = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "thorax"})
        self.assertEqual(res_next.status_code, 200)
        pending = MorphGameAnswer.objects.filter(
            player=self.player, choice="", format=MorphGameAnswer.Format.CHECK_PHOTO, body_region="thorax",
        ).latest("pk")

        res_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "pin", "pin_x": "0.50", "pin_y": "0.40"},
        )
        self.assertEqual(res_ans.status_code, 200)
        card = res_ans.json()["card"]

        # Concise verdict without echoing "pronotum"; no redundant Body part/Your answer box; no Enter/Space hint
        self.assertIn("Submitted for review", card)
        self.assertNotIn("Recorded. Pin saved.", card)
        self.assertNotIn("Pin recorded for", card)
        self.assertNotIn('data-testid="mg-pin-legend"', card)
        self.assertIn("+2 pts", card)
        self.assertNotIn('data-testid="mg-result-summary"', card)
        self.assertNotIn("Pinned pronotum", card)
        self.assertNotIn("Press Enter or Space for the next specimen.", card)

        # Non-pin-only trait-state result (spotlight MCQ) STILL keeps mg-result-summary
        mcq_row = MorphGameAnswer.objects.create(
            player=self.player,
            question="mcq-summary-check",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SURE,
            fact_id=pending.fact_id,
            subject=pending.subject,
            character=pending.character,
            body_part="pronotum",
            body_region="thorax",
            beetle_id=pending.beetle_id,
            choice=MorphGameAnswer.Choice.WRONG_OPT,
            picked="punctate",
            right=False,
            points=-10.0,
            points_first=-10.0,
            shown={
                "format": "check_photo",
                "mode": "mcq",
                "needs_pin": False,
                "species_id": "M-1",
                "species_name": "Testus alpha",
                "beetle_id": pending.beetle_id,
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "body_region": "thorax",
                "character_label": "sculpture",
                "recorded_state": "smooth",
                "options": ["smooth", "punctate", "rugose"],
                "candidate_index": 0,
                "radius": 0.18,
            },
        )
        mcq_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            morph_game.look(mcq_row),
        )
        self.assertIn('data-testid="mg-result-summary"', mcq_html)
        self.assertIn("Recorded state", mcq_html)
        self.assertIn("smooth", mcq_html)
        self.assertIn("punctate", mcq_html)
        self.assertNotIn("Press Enter or Space for the next specimen.", mcq_html)


class NotVisibleAndPartScaledScoringTests(MorphGameBase):
    def setUp(self):
        super().setUp()
        game_tuning.forget()
        self.addCleanup(game_tuning.forget)

    def _create_pending_check_row(
        self, player, beetle, fact, *, body_part="pronotum", body_region="thorax", pin_check=False,
    ):
        radius = rules.pin_radius(body_part, body_region)
        q_key = morph_game._question_key("check_photo", fact.subject, fact.fact_id, beetle.id, body_part)
        return MorphGameAnswer.objects.create(
            player=player,
            question=q_key,
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject=fact.subject,
            character=fact.target,
            body_part=body_part,
            body_region=body_region,
            beetle_id=str(beetle.id),
            shown={
                "format": "check_photo",
                "mode": "pin",
                "beetle_id": str(beetle.id),
                "species_id": beetle.depicts_valid_name_id,
                "species_name": beetle.taxon.scientific_name,
                "body_part": body_part,
                "body_part_display": body_part,
                "body_region": body_region,
                "character_label": "sculpture",
                "recorded_state": fact.label,
                "sex": "",
                "view": beetle.aspect or "",
                "needs_pin": True,
                "radius": radius,
            },
            pin_check=pin_check,
        )

    def test_open_photo_not_visible_earns_small_positive_points_and_survives_recompute(self):
        self.assertEqual(rules.NOT_VISIBLE_POINTS, 0.5)
        self.assertGreater(rules.NOT_VISIBLE_POINTS, 0.0)
        self.assertLess(rules.NOT_VISIBLE_POINTS, rules.scale_part_points(rules.OPEN_PIN_POINTS, rules.RADIUS_LARGE))

        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        pending = self._create_pending_check_row(self.player, beetle, fact)

        self.client.force_login(self.player)
        res = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "not_visible"},
        )
        self.assertEqual(res.status_code, 200)
        payload = res.json()

        pending.refresh_from_db()
        self.assertEqual(pending.choice, MorphGameAnswer.Choice.NOT_VISIBLE)
        self.assertEqual(pending.points, 0.5)
        self.assertEqual(pending.points_first, 0.5)
        self.assertIsNone(pending.right)
        self.assertIn("+0.5 pts", payload["card"])
        self.assertIn("Submitted for review", payload["card"])
        self.assertNotIn("Marked not visible.", payload["card"])
        self.assertNotIn("Morphology Map", payload["card"])
        self.assertNotIn("Morpho Locate", payload["card"])
        self.assertNotIn('data-testid="mg-result-summary"', payload["card"])
        self.assertIsNone(PROSE_DASH_RE.search(payload["card"]))

        # PlayerScore and MorphGamePlayer reflect the small positive points
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.player.pk).points, 0.5)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 0.5)

        # Running recompute_game_scores preserves the small positive points identically
        call_command("recompute_game_scores", player=self.player.username)
        pending.refresh_from_db()
        self.assertEqual(pending.points, 0.5)
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.player.pk).points, 0.5)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 0.5)

    def test_settled_visible_check_not_visible_awards_zero_and_never_farms_points(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]

        MorphPartConsensus.objects.create(
            beetle_id=str(beetle.id),
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            x=0.50,
            y=0.40,
            spread=0.0,
            not_visible=False,
            curator_verified=True,
            curator=self.curator,
            settled=True,
        )
        pending = self._create_pending_check_row(self.player, beetle, fact, pin_check=True)
        row, fresh = morph_game.answer(self.player, pending.pk, "not_visible")
        self.assertTrue(fresh)
        self.assertEqual(row.points, 0.0)
        self.assertIs(row.right, False)
        self.assertIs(row.pin_hit, False)
        self.assertIs(scores.row_proof(row), False)
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.player.pk).points, 0.0)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 0.0)

        ctx = morph_game.look(row)
        self.assertEqual(ctx["verdict"], "wrong")
        self.assertEqual(ctx["verdict_text"], "Not quite \u00b7 Consensus shows it here")
        self.assertIsNone(PROSE_DASH_RE.search(ctx["verdict_text"]))

    def test_open_not_visible_is_revoked_to_zero_when_landmark_later_settles_visible(self):
        data = self._seed_four_species()
        beetle = data["M-2"]["beetle"]
        fact = data["M-2"]["pron_fact"]
        pending = self._create_pending_check_row(self.player, beetle, fact)

        row, _ = morph_game.answer(self.player, pending.pk, "not_visible")
        self.assertEqual(row.points, 0.5)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 0.5)

        MorphPartConsensus.objects.update_or_create(
            beetle_id=str(beetle.id),
            body_part="pronotum",
            defaults={
                "subject": "species:M-2",
                "body_region": "thorax",
                "x": 0.50,
                "y": 0.40,
                "spread": 0.0,
                "not_visible": False,
                "curator_verified": True,
                "curator": self.curator,
                "settled": True,
            },
        )
        scores.rescore_part(str(beetle.id), "pronotum")
        row.refresh_from_db()
        self.assertEqual(row.points, 0.0)
        self.assertIs(row.right, False)
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.player.pk).points, 0.0)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 0.0)

    def test_part_difficulty_scaling_end_to_end_initial_and_retroactive_rescoring(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fine_fact = self._add_trait(
            "mf-scut-1", "M-1", target="scutellum.shape", label="triangular",
            group="scutellum", region="scutellum", aspect="shape",
        )
        med_fact = self._add_trait(
            "mf-decl-1", "M-1", target="elytral_declivity.slope", label="steep",
            group="elytral declivity", region="elytra", aspect="slope",
        )
        large_fact = data["M-1"]["pron_fact"]

        # Open pins across Large (+2.0), Medium (+3.0), and Fine (+4.5)
        r_large = self._create_pending_check_row(self.player, beetle, large_fact, body_part="pronotum", body_region="thorax")
        r_med = self._create_pending_check_row(self.player, beetle, med_fact, body_part="elytral declivity", body_region="elytra")
        r_fine = self._create_pending_check_row(self.player, beetle, fine_fact, body_part="scutellum", body_region="scutellum")

        a_large, _ = morph_game.answer(self.player, r_large.pk, "pin", pin_x=0.50, pin_y=0.40)
        a_med, _ = morph_game.answer(self.player, r_med.pk, "pin", pin_x=0.50, pin_y=0.70)
        a_fine, _ = morph_game.answer(self.player, r_fine.pk, "pin", pin_x=0.50, pin_y=0.50)

        self.assertEqual(a_large.points, 2.0)
        self.assertEqual(a_med.points, 3.0)
        self.assertEqual(a_fine.points, 4.5)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 9.5)

        # Curator settles all three at those pins -> retroactive scaled bonuses (+2.0 / +3.0 / +4.5 -> 4.0 / 6.0 / 9.0)
        for part, reg, py in (
            ("pronotum", "thorax", 0.40),
            ("elytral declivity", "elytra", 0.70),
            ("scutellum", "scutellum", 0.50),
        ):
            MorphPartConsensus.objects.update_or_create(
                beetle_id=str(beetle.id),
                body_part=part,
                defaults={
                    "subject": "species:M-1",
                    "body_region": reg,
                    "x": 0.50,
                    "y": py,
                    "spread": 0.0,
                    "not_visible": False,
                    "curator_verified": True,
                    "curator": self.curator,
                    "settled": True,
                },
            )
            scores.rescore_part(str(beetle.id), part)

        a_large.refresh_from_db()
        a_med.refresh_from_db()
        a_fine.refresh_from_db()
        self.assertEqual(a_large.points, 4.0)
        self.assertEqual(a_med.points, 6.0)
        self.assertEqual(a_fine.points, 9.0)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 19.0)

        # Verified gold pin checks scale identically: Large +3.5/-3.5, Fine +7.5/-7.5
        c_large = self._create_pending_check_row(self.other, beetle, large_fact, body_part="pronotum", body_region="thorax", pin_check=True)
        c_fine = self._create_pending_check_row(self.other, beetle, fine_fact, body_part="scutellum", body_region="scutellum", pin_check=True)
        hit_large, _ = morph_game.answer(self.other, c_large.pk, "pin", pin_x=0.51, pin_y=0.41)
        hit_fine, _ = morph_game.answer(self.other, c_fine.pk, "pin", pin_x=0.51, pin_y=0.50)
        self.assertEqual(hit_large.points, 3.5)
        self.assertEqual(hit_fine.points, 7.5)
        self.assertEqual(morph_game.look(hit_fine)["verdict_text"], "Correct \u00b7 Pin on target")

        u_miss = User.objects.create_user("morph_fine_miss", password="pw")
        c_fine_miss = self._create_pending_check_row(u_miss, beetle, fine_fact, body_part="scutellum", body_region="scutellum", pin_check=True)
        miss_fine, _ = morph_game.answer(u_miss, c_fine_miss.pk, "pin", pin_x=0.05, pin_y=0.05)
        self.assertEqual(miss_fine.points, -7.5)
        self.assertEqual(morph_game.look(miss_fine)["verdict_text"], "Not quite \u00b7 Pin missed")

        # Full recompute_game_scores preserves every scaled total identically
        call_command("recompute_game_scores")
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 19.0)
        self.assertEqual(PlayerScore.objects.get(player=self.other).score, 11.0)

    def test_tuning_override_on_scoring_page_updates_not_visible_points_and_rescore(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]

        self.client.force_login(self.curator)
        scoring_page = self.client.get(reverse("game_scoring"))
        self.assertEqual(scoring_page.status_code, 200)
        self.assertContains(scoring_page, 'data-testid="tunable-GAME_POINTS_MORPH_NOT_VISIBLE"')
        self.assertContains(scoring_page, 'data-testid="tunable-GAME_POINTS_MORPH_WRONG"')
        self.assertContains(scoring_page, "Morphology Map")
        self.assertNotContains(scoring_page, "Morpho Locate")

        # Save a custom fractional override (0.25 pts) via /game/scoring/
        post_res = self.client.post(reverse("game_scoring"), {"GAME_POINTS_MORPH_NOT_VISIBLE": "0.25"})
        self.assertRedirects(post_res, reverse("game_scoring"))
        self.assertEqual(scores.point_values()["not_visible"], 0.25)

        # Morphology Map info modal reflects the tuned value cleanly
        loc_html = self.client.get(reverse("morph_locate_game")).content.decode("utf-8")
        self.assertIn("+0.25 pts on open or agreed photos", loc_html)

        # Answering "not_visible" on an open photo uses the tuned 0.25 value and renders standardized 1-decimal "+0.3 pts"
        pending = self._create_pending_check_row(self.player, beetle, fact)
        self.client.force_login(self.player)
        res = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "not_visible"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn("+0.3 pts", res.json()["card"])
        pending.refresh_from_db()
        self.assertEqual(pending.points, 0.25)

        # Updating override to 1.0 and running recompute_game_scores updates historical answer cleanly
        GameTuning.objects.update_or_create(key="GAME_POINTS_MORPH_NOT_VISIBLE", defaults={"value": 1.0})
        game_tuning.forget()
        call_command("recompute_game_scores", player=self.player.username)
        pending.refresh_from_db()
        self.assertEqual(pending.points, 1.0)
        self.assertEqual(PlayerScore.objects.get(player=self.player).score, 1.0)

        # Balance check turns red if not_visible >= easiest large-part open pin (2.0)
        GameTuning.objects.update_or_create(key="GAME_POINTS_MORPH_NOT_VISIBLE", defaults={"value": 2.0})
        game_tuning.forget()
        failing = [name for name, ok, _ in game_tuning.checks() if not ok]
        self.assertIn("Morphology Map: 'Not visible' earns far less than pinning", failing)
