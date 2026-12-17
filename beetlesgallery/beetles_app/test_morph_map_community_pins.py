"""
Tests for community pins with map-style zoom-aware spatial aggregation on the Morphology Map (locate) review screen:
- Backend query & filtering in morph_game.look(row) (same beetle+part, excludes self, deduplicates per player,
  excludes NOT_VISIBLE/SKIP/pending/null/out-of-bounds/other parts/other beetles)
- Pre-aggregation binning when >300 pins exist (preserves total count, bounds serialized point count)
- Zero anti-cheat leakage in morph_game.question(row)
- Layered overlay markup (validated-mask, xai-heatmap, community-pins) and compact legend rendering
- Match-beetle results unaffected, standalone + lightbox + Mixed mode template/JS wiring
"""
import json
import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import morph_game
from beetlesgallery.beetles_app.knowledge_models import KnowledgeFact
from beetlesgallery.beetles_app.models import (
    GamePreference,
    MorphGameAnswer,
    MorphPartConsensus,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


def _extract_json_script(html, script_id):
    pattern = rf'<script id="{re.escape(script_id)}" type="application/json">(.*?)</script>'
    match = re.search(pattern, html, re.DOTALL)
    return json.loads(match.group(1)) if match else None


class CommunityPinBinningTests(SimpleTestCase):
    """Pure unit tests for backend >300 pin ROI-grid pre-aggregation."""

    def test_empty_and_under_limit_preserve_individual_points(self):
        self.assertEqual(morph_game._bin_community_pins([]), ([], 0))

        pts = [(0.51234, 0.24689), (0.1004, 0.8996)]
        pins, count = morph_game._bin_community_pins(pts)
        self.assertEqual(count, 2)
        self.assertEqual(
            pins,
            [
                {"x": 0.1, "y": 0.9, "n": 1},
                {"x": 0.512, "y": 0.247, "n": 1},
            ],
        )

    def test_over_limit_clumped_pins_bin_on_fine_grid_preserving_total(self):
        # 420 pins clustered tightly around (0.48, 0.52)
        pts = [
            (0.45 + (i % 15) * 0.004, 0.49 + ((i // 15) % 14) * 0.004)
            for i in range(420)
        ]
        pins, total = morph_game._bin_community_pins(pts)
        self.assertEqual(total, 420)
        self.assertGreater(len(pins), 0)
        self.assertLessEqual(len(pins), morph_game.COMMUNITY_PIN_RAW_LIMIT)
        self.assertEqual(sum(p["n"] for p in pins), 420)
        self.assertTrue(any(p["n"] > 1 for p in pins))

    def test_over_limit_uniform_scattered_pins_still_bound_payload(self):
        # 529 pins spread uniformly across a 23x23 lattice (> 300 distinct 40x40 cells)
        pts = [
            (0.02 + (i % 23) * 0.042, 0.02 + (i // 23) * 0.042)
            for i in range(529)
        ]
        pins, total = morph_game._bin_community_pins(pts)
        self.assertEqual(total, 529)
        self.assertLessEqual(len(pins), morph_game.COMMUNITY_PIN_RAW_LIMIT)
        self.assertEqual(sum(p["n"] for p in pins), 529)

    def test_binning_is_deterministic_across_input_order(self):
        pts = [
            (0.15 + (i % 20) * 0.03, 0.2 + ((i // 20) % 18) * 0.03)
            for i in range(360)
        ]
        pins_fwd, total_fwd = morph_game._bin_community_pins(pts)
        pins_rev, total_rev = morph_game._bin_community_pins(list(reversed(pts)))
        self.assertEqual(total_fwd, total_rev)
        self.assertEqual(pins_fwd, pins_rev)


class MorphMapCommunityPinsTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        morph_game.clear_cache()
        self.viewer = User.objects.create_user("morph-viewer", email="viewer@example.org", password="pw")
        self.other1 = User.objects.create_user("morph-other1", email="other1@example.org", password="pw")
        self.other2 = User.objects.create_user("morph-other2", email="other2@example.org", password="pw")
        self.other3 = User.objects.create_user("morph-other3", email="other3@example.org", password="pw")
        GamePreference.objects.create(player=self.viewer, kept_perks=["morphology"])

        self.taxon = make_taxon(valid_species_id="TEST-CP-1", scientific_name="Testus communis")
        self.beetle = make_beetle(
            image=make_image(is_validated=True, image_width=1200, image_height=900),
            taxon=self.taxon,
            bbox=None,
            bbox_is_validated=True,
            aspect="dorsal",
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.6,
            bbox_height=0.6,
        )
        self.other_beetle = make_beetle(
            image=make_image(is_validated=True, image_width=1200, image_height=900),
            taxon=self.taxon,
            bbox=None,
            bbox_is_validated=True,
            aspect="dorsal",
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.6,
            bbox_height=0.6,
        )
        self.fact = KnowledgeFact.objects.create(
            fact_id="cp-fact-1",
            subject="species:TEST-CP-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            region="thorax",
            group="pronotum",
            aspect="surface",
            target="pronotum.surface",
            label="punctate",
            statement="Pronotum surface: punctate",
            in_release=True,
        )

    def _make_locate_row(
        self,
        player,
        *,
        beetle=None,
        body_part="pronotum",
        choice=MorphGameAnswer.Choice.MATCH,
        pin_x=0.45,
        pin_y=0.35,
        answered_at=None,
        question_key="",
        mode="pin",
    ):
        b = beetle or self.beetle
        return MorphGameAnswer.objects.create(
            player=player,
            question=question_key or f"q-{player.pk}-{str(b.pk)[:8]}-{MorphGameAnswer.objects.count()}"[:40],
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=self.fact.fact_id,
            subject="species:TEST-CP-1",
            character="pronotum.surface",
            body_part=body_part,
            body_region="thorax",
            beetle_id=str(b.id),
            shown={
                "format": MorphGameAnswer.Format.CHECK_PHOTO,
                "mode": mode,
                "species_id": "TEST-CP-1",
                "species_name": "Testus communis",
                "beetle_id": str(b.id),
                "crop_v": "v1",
                "aspect": "dorsal",
                "photo_ar": 1.2,
                "body_part": body_part,
                "body_part_display": body_part,
                "body_region": "thorax",
                "character": "pronotum.surface",
                "character_label": "surface",
                "recorded_state": "punctate",
                "needs_pin": mode == "pin",
                "radius": 0.18,
            },
            pin_x=pin_x,
            pin_y=pin_y,
            choice=choice,
            picked="pin" if choice == MorphGameAnswer.Choice.MATCH else choice,
            answered_at=answered_at or timezone.now(),
        )

    def test_look_filters_community_pins_strictly_and_deduplicates_per_player(self):
        t0 = timezone.now() - timedelta(minutes=10)
        # Viewer's earlier pin on the same (beetle, pronotum) -> MUST be excluded
        self._make_locate_row(self.viewer, pin_x=0.20, pin_y=0.20, answered_at=t0)
        # Viewer's current answered row
        current = self._make_locate_row(self.viewer, pin_x=0.45, pin_y=0.35, answered_at=t0 + timedelta(minutes=5))

        # Other1 pinned twice on the same (beetle, pronotum) -> only the LATEST pin counts!
        self._make_locate_row(self.other1, pin_x=0.30, pin_y=0.30, answered_at=t0)
        self._make_locate_row(self.other1, pin_x=0.4123, pin_y=0.3678, answered_at=t0 + timedelta(minutes=2))

        # Other2 pinned with MISMATCH choice -> included
        self._make_locate_row(
            self.other2,
            choice=MorphGameAnswer.Choice.MISMATCH,
            pin_x=0.48,
            pin_y=0.39,
            answered_at=t0 + timedelta(minutes=3),
        )
        # Other3 pinned with WRONG_OPT -> included
        self._make_locate_row(
            self.other3,
            choice=MorphGameAnswer.Choice.WRONG_OPT,
            pin_x=0.52,
            pin_y=0.41,
            answered_at=t0 + timedelta(minutes=4),
        )

        # Noise rows that MUST all be excluded:
        u_nv = User.objects.create_user("u-nv", email="nv@example.org", password="pw")
        u_skip = User.objects.create_user("u-skip", email="skip@example.org", password="pw")
        u_open = User.objects.create_user("u-open", email="open@example.org", password="pw")
        u_null = User.objects.create_user("u-null", email="null@example.org", password="pw")
        u_oob = User.objects.create_user("u-oob", email="oob@example.org", password="pw")
        u_part = User.objects.create_user("u-part", email="part@example.org", password="pw")
        u_beetle = User.objects.create_user("u-beetle", email="beetle@example.org", password="pw")

        self._make_locate_row(u_nv, choice=MorphGameAnswer.Choice.NOT_VISIBLE, pin_x=0.5, pin_y=0.5)
        self._make_locate_row(u_skip, choice=MorphGameAnswer.Choice.SKIP, pin_x=0.5, pin_y=0.5)
        self._make_locate_row(u_open, choice="", pin_x=0.5, pin_y=0.5)
        self._make_locate_row(u_null, choice=MorphGameAnswer.Choice.MATCH, pin_x=None, pin_y=None)
        self._make_locate_row(u_oob, choice=MorphGameAnswer.Choice.MATCH, pin_x=1.5, pin_y=0.5)
        self._make_locate_row(u_part, body_part="elytra", pin_x=0.6, pin_y=0.6)
        self._make_locate_row(u_beetle, beetle=self.other_beetle, pin_x=0.6, pin_y=0.6)

        # Anti-cheat check: question(row) NEVER exposes community pins
        q_ctx = morph_game.question(current)
        self.assertNotIn("community_pins", q_ctx)
        self.assertNotIn("community_pin_count", q_ctx)

        ctx = morph_game.look(current)
        self.assertEqual(ctx["community_pin_count"], 3)
        self.assertEqual(
            ctx["community_pins"],
            [
                {"x": 0.412, "y": 0.368, "n": 1},
                {"x": 0.48, "y": 0.39, "n": 1},
                {"x": 0.52, "y": 0.41, "n": 1},
            ],
        )

    def test_look_not_visible_still_shows_community_pins_and_skip_hides_them(self):
        self._make_locate_row(self.other1, pin_x=0.42, pin_y=0.38)
        nv_row = self._make_locate_row(
            self.viewer,
            choice=MorphGameAnswer.Choice.NOT_VISIBLE,
            pin_x=None,
            pin_y=None,
        )
        ctx_nv = morph_game.look(nv_row)
        self.assertEqual(ctx_nv["community_pin_count"], 1)
        self.assertEqual(ctx_nv["community_pins"], [{"x": 0.42, "y": 0.38, "n": 1}])

        skip_row = self._make_locate_row(
            self.viewer,
            choice=MorphGameAnswer.Choice.SKIP,
            pin_x=None,
            pin_y=None,
        )
        ctx_skip = morph_game.look(skip_row)
        self.assertEqual(ctx_skip["community_pin_count"], 0)
        self.assertEqual(ctx_skip["community_pins"], [])

    def test_look_pre_aggregates_when_more_than_300_other_players_pinned(self):
        users = User.objects.bulk_create([
            User(username=f"crowd-{i}", email=f"crowd-{i}@example.org")
            for i in range(325)
        ])
        now = timezone.now()
        MorphGameAnswer.objects.bulk_create([
            MorphGameAnswer(
                player=u,
                question=f"crowd-q-{i}",
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                kind=MorphGameAnswer.Kind.REAL,
                fact_id=self.fact.fact_id,
                subject="species:TEST-CP-1",
                character="pronotum.surface",
                body_part="pronotum",
                body_region="thorax",
                beetle_id=str(self.beetle.id),
                shown={},
                pin_x=0.35 + (i % 25) * 0.01,
                pin_y=0.35 + (i // 25) * 0.01,
                choice=MorphGameAnswer.Choice.MATCH,
                picked="pin",
                answered_at=now,
            )
            for i, u in enumerate(users)
        ])
        current = self._make_locate_row(self.viewer, pin_x=0.45, pin_y=0.45)

        ctx = morph_game.look(current)
        self.assertEqual(ctx["community_pin_count"], 325)
        self.assertLessEqual(len(ctx["community_pins"]), morph_game.COMMUNITY_PIN_RAW_LIMIT)
        self.assertEqual(sum(p["n"] for p in ctx["community_pins"]), 325)

    def test_rendered_result_html_layers_payload_legend_and_hierarchy(self):
        MorphPartConsensus.objects.create(
            beetle_id=str(self.beetle.id),
            subject="species:TEST-CP-1",
            body_part="pronotum",
            body_region="thorax",
            x=0.46,
            y=0.36,
            settled=True,
            curator_verified=True,
        )
        self._make_locate_row(self.other1, pin_x=0.44, pin_y=0.35)
        self._make_locate_row(self.other2, pin_x=0.47, pin_y=0.37)

        pending = self._make_locate_row(self.viewer, choice="", pin_x=None, pin_y=None)
        self.client.force_login(self.viewer)
        resp = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "pin", "pin_x": "0.45", "pin_y": "0.36", "seconds": "4"},
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.json()["card"]

        # Future-ready semantic overlay layers + active community layer
        self.assertIn('data-mg-layer="validated-mask" hidden', html)
        self.assertIn('data-mg-layer="xai-heatmap" hidden', html)
        self.assertIn('data-mg-layer="community-pins"', html)
        self.assertIn('data-community-pin-count="2"', html)

        # DOM hierarchy keeps future masks/heatmaps and community pins below consensus target & user pin
        idx_mask = html.index('data-mg-layer="validated-mask"')
        idx_heat = html.index('data-mg-layer="xai-heatmap"')
        idx_comm = html.index('data-mg-layer="community-pins"')
        idx_target = html.index("mg-pin-target-ring")
        idx_user = html.index("mg-pin-user")
        self.assertLess(idx_mask, idx_comm)
        self.assertLess(idx_heat, idx_comm)
        self.assertLess(idx_comm, idx_target)
        self.assertLess(idx_target, idx_user)

        # Serialized JSON payload matches the 2 other players' pins
        payload = _extract_json_script(html, "mg-community-pins")
        self.assertEqual(
            payload,
            [
                {"x": 0.44, "y": 0.35, "n": 1},
                {"x": 0.47, "y": 0.37, "n": 1},
            ],
        )

        # Legend shows plural count cleanly with zero em-dashes
        self.assertIn('data-testid="mg-legend-community"', html)
        self.assertIn("Other players (2)", html)
        self.assertNotIn("\u2014", html)
        self.assertNotIn("&mdash;", html)

    def test_rendered_result_legend_singular_empty_and_community_only_cases(self):
        rf = RequestFactory()
        req = rf.get("/game/morphology/")
        req.user = self.viewer

        # 0 other players: community layer hidden, no JSON script, no community legend item
        solo_row = self._make_locate_row(self.viewer, pin_x=0.45, pin_y=0.35)
        html_zero = render_to_string("beetles/includes/morph_game_result.html", morph_game.look(solo_row), req)
        self.assertIn('data-mg-layer="community-pins"', html_zero)
        self.assertIn('data-community-pin-count="0"', html_zero)
        self.assertIsNone(_extract_json_script(html_zero, "mg-community-pins"))
        self.assertNotIn('data-testid="mg-legend-community"', html_zero)

        # Exactly 1 other player + viewer chose NOT_VISIBLE (user_pin=None, consensus_pin=None)
        self._make_locate_row(self.other1, pin_x=0.42, pin_y=0.38)
        nv_row = self._make_locate_row(
            self.viewer,
            choice=MorphGameAnswer.Choice.NOT_VISIBLE,
            pin_x=None,
            pin_y=None,
        )
        html_one = render_to_string("beetles/includes/morph_game_result.html", morph_game.look(nv_row), req)
        self.assertIn('data-testid="mg-pin-legend"', html_one)
        self.assertIn('data-testid="mg-legend-community"', html_one)
        self.assertIn("Other player (1)", html_one)
        self.assertEqual(_extract_json_script(html_one, "mg-community-pins"), [{"x": 0.42, "y": 0.38, "n": 1}])

        # Large count digit grouping in legend (1 250)
        ctx_large = dict(morph_game.look(nv_row), community_pin_count=1250)
        html_large = render_to_string("beetles/includes/morph_game_result.html", ctx_large, req)
        self.assertIn("Other players (1\u202f250)", html_large)

    def test_match_beetle_result_is_unaffected(self):
        self._make_locate_row(self.other1, pin_x=0.44, pin_y=0.35)
        match_row = MorphGameAnswer.objects.create(
            player=self.viewer,
            question="match-q-1",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=self.fact.fact_id,
            subject="species:TEST-CP-1",
            character="pronotum.surface",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(self.beetle.id),
            shown={
                "format": MorphGameAnswer.Format.MATCH_BEETLE,
                "species_id": "TEST-CP-1",
                "species_name": "Testus communis",
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "body_region": "thorax",
                "character": "pronotum.surface",
                "character_label": "surface",
                "recorded_state": "punctate",
                "target_slot": 0,
                "slots": [
                    {
                        "slot": 0,
                        "beetle_id": str(self.beetle.id),
                        "species_id": "TEST-CP-1",
                        "species_name": "Testus communis",
                        "state": "punctate",
                        "crop_v": "v1",
                        "aspect": "dorsal",
                        "photo_ar": 1.2,
                    },
                    {
                        "slot": 1,
                        "beetle_id": str(self.other_beetle.id),
                        "species_id": "TEST-CP-2",
                        "species_name": "Testus smoothus",
                        "state": "smooth",
                        "crop_v": "v1",
                        "aspect": "dorsal",
                        "photo_ar": 1.2,
                    },
                ],
            },
            choice=MorphGameAnswer.Choice.MATCH,
            picked="0",
            answered_at=timezone.now(),
        )
        ctx = morph_game.look(match_row)
        self.assertEqual(ctx["community_pins"], [])
        self.assertEqual(ctx["community_pin_count"], 0)

        rf = RequestFactory()
        req = rf.get("/game/morphology/")
        req.user = self.viewer
        html = render_to_string("beetles/includes/morph_game_result.html", ctx, req)
        self.assertNotIn('data-mg-layer="community-pins"', html)
        self.assertIsNone(_extract_json_script(html, "mg-community-pins"))
        self.assertNotIn('data-testid="mg-legend-community"', html)

    def test_standalone_lightbox_and_mixed_mode_wire_shared_pin_overlay_script(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        morph_tpl = (root / "templates" / "beetles" / "morph_game.html").read_text(encoding="utf-8")
        morph_dialogs = (root / "templates" / "beetles" / "includes" / "morph_game_dialogs.html").read_text(encoding="utf-8")
        mixed_tpl = (root / "templates" / "beetles" / "game_play.html").read_text(encoding="utf-8")
        overlay_js = (root / "static" / "js" / "morph_pin_overlay.js").read_text(encoding="utf-8")
        morph_js = (root / "static" / "js" / "morph_game.js").read_text(encoding="utf-8")
        morph_css = (root / "static" / "css" / "morph_game.css").read_text(encoding="utf-8")

        self.assertIn("js/morph_pin_overlay.js", morph_tpl)
        self.assertIn('include "beetles/includes/morph_game_dialogs.html"', morph_tpl)
        self.assertIn('id="mg-lightbox-overlay"', morph_dialogs)
        self.assertIn("js/morph_pin_overlay.js", mixed_tpl)
        self.assertIn('include "beetles/includes/morph_game_dialogs.html"', mixed_tpl)
        self.assertIn("css/morph_game.css", mixed_tpl)
        self.assertIn("js/morph_game.js", mixed_tpl)
        self.assertIn("window.MorphGameCard.createHost(", mixed_tpl)
        self.assertIn("MorphPinOverlay.positionOverlayPins", morph_js)

        self.assertIn("clusterCommunityPins", overlay_js)
        self.assertIn("renderCommunityPins", overlay_js)
        self.assertIn("syncLightboxOverlay", overlay_js)
        self.assertIn("renderCommunityPins", morph_js)
        self.assertIn("syncLightboxOverlay", morph_js)
        self.assertIn("updateLightboxCommunityPins", morph_js)

        for css_token in (
            ".mg-overlay-layer--mask",
            ".mg-overlay-layer--heatmap",
            ".mg-overlay-layer--community",
            ".mg-community-dot",
            ".mg-community-cluster",
            ".mg-legend-dot--community",
        ):
            self.assertIn(css_token, morph_css)
