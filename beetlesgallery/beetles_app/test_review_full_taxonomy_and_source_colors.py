"""
Comprehensive tests for:
1. Full 4-rank taxonomy (Subfamily, Tribe, Genus, Species) on review screens across ALL 8 game modes
   (live result cards, Previous round views, and History round reviews).
2. Consistent Green (Validated / Curator), Blue (IBBI-AI), and Purple (Community / Player consensus)
   colors across Aspect, Morphology Map, Morphology Picker, Fact Check, and Classic reviews & confetti.
"""
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils import timezone

from beetlesgallery.beetles_app import (
    fact_game,
    fact_game_rules,
    game_answer_review,
    game_session_review,
    game_taxonomy,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.knowledge_models import (
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
)
from beetlesgallery.beetles_app.models import (
    Beetles,
    GameAnswer,
    GameRound,
    ImageAsset,
    ModelPrediction,
    Taxon,
)
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer, MorphPartConsensus
from beetlesgallery.beetles_app.orient_game_models import OrientGameAnswer

User = get_user_model()
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
STATIC_CSS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "css"
PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TaxonomyAndSourceColorsStaticTests(SimpleTestCase):
    """Static verification of shared stylesheet, templates, and zero prohibited dashes."""

    def test_all_game_shells_and_round_review_load_game_taxonomy_css(self):
        for rel in (
            "game_play.html",
            "orient_game.html",
            "morph_game.html",
            "fact_game.html",
            "game_round_review.html",
        ):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            with self.subTest(template=rel):
                self.assertIn("css/game_taxonomy.css", src)

    def test_game_play_and_round_review_render_unified_overlays_and_clickable_taxa(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        self.assertIn("function orientResultOverlay(", play_html)
        self.assertIn("function applyOrientTileReview(", play_html)
        self.assertIn("function taxonomyToBeetleNames(", play_html)
        self.assertIn("function buildClassifyPicks(", play_html)
        self.assertNotIn("function buildClickHint(", play_html)
        self.assertNotIn("Click image to inspect taxonomy.", play_html)
        self.assertNotIn("Click an image to inspect taxonomy.", play_html)
        self.assertIn('data-testid', play_html)
        self.assertNotIn("function buildGridTaxonomyDetails(", play_html)
        self.assertNotIn('buildTaxonomyBlock(r.taxonomy, true, "og-taxonomy")', play_html)
        self.assertIn('node("a", "rv-taxon-link"', play_html)
        self.assertIn('if (isOrientCommunity) dot.style.backgroundColor = "#9333ea";', play_html)

        rr_html = (TEMPLATES / "game_round_review.html").read_text(encoding="utf-8")
        self.assertIn(".rv-pin-ring.is-community", rr_html)
        self.assertIn(".rv-pin-target.is-community", rr_html)
        self.assertIn(".rv-fc-opt.is-community", rr_html)
        self.assertIn(".rv-verdict-head.is-community", rr_html)
        self.assertIn(".rv-points.is-community", rr_html)
        self.assertIn("function renderLightboxTaxonomy(", rr_html)
        self.assertIn('id="lightbox-taxonomy"', rr_html)
        self.assertNotIn('rv-fact-taxonomy', rr_html)

    def test_game_taxonomy_css_uses_canonical_green_blue_purple_palette(self):
        css = (STATIC_CSS / "game_taxonomy.css").read_text(encoding="utf-8")
        self.assertIn(".gtax-dot--truth { background: #16a34a; }", css)
        self.assertIn(".gtax-dot--ai { background: #2563eb; }", css)
        self.assertIn(".gtax-dot--expert { background: #9333ea; }", css)
        self.assertIn(".gtax-sure--ai { color: #1d4ed8; }", css)
        self.assertIn(".gtax-sure--expert { color: #7e22ce; }", css)

    def test_zero_prose_dashes_in_new_and_updated_partials(self):
        comment_re = re.compile(r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/", re.DOTALL)
        for path in (
            TEMPLATES / "includes" / "game_taxonomy_block.html",
            TEMPLATES / "includes" / "orient_game_result.html",
            TEMPLATES / "includes" / "morph_game_result.html",
            TEMPLATES / "includes" / "fact_game_result.html",
            STATIC_CSS / "game_taxonomy.css",
        ):
            cleaned = comment_re.sub("", path.read_text(encoding="utf-8"))
            with self.subTest(path=path.name):
                self.assertIsNone(PROSE_DASH_RE.search(cleaned))


class FullTaxonomyAndSourceColorsIntegrationTests(TestCase):
    """End-to-end DB + template verification across Aspect, Morphology, Fact Check, and History."""

    def setUp(self):
        self.factory = RequestFactory()
        self.player = User.objects.create_user(
            username="tax_player", email="tax_player@example.test", password="pw-test-123"
        )
        self.peer = User.objects.create_user(
            username="tax_peer", email="tax_peer@example.test", password="pw-test-123"
        )
        self.taxon_ips = Taxon.add_root(
            valid_species_id="sp_ips_typo",
            scientific_name="Ips typographus",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
        )
        self.taxon_xyl = Taxon.add_root(
            valid_species_id="sp_xyl_aff",
            scientific_name="Xyleborus affinis",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )
        self.asset = ImageAsset.objects.create(
            image_file=SimpleUploadedFile("tax_beetle.png", PNG_1X1, content_type="image/png"),
            image_width=400,
            image_height=300,
            is_validated=True,
        )

    def _make_roi(self, *, taxon=None, validated=True, aspect="dorsal"):
        return Beetles.objects.create(
            image_asset=self.asset,
            taxon=taxon,
            depicts_valid_name_id=taxon.valid_species_id if taxon else "",
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.6,
            bbox_height=0.6,
            bbox_is_validated=validated,
            aspect=aspect,
        )

    def _predict(self, roi, taxon, conf=0.92):
        return ModelPrediction.objects.create(
            roi=roi,
            valid_species_id=taxon.valid_species_id,
            taxon=taxon,
            model_name="ibbi-test",
            model_version="1.0",
            confidence=conf,
            rank_confidence={
                "subfamily": {"value": taxon.subfamily, "confidence": conf},
                "tribe": {"value": taxon.tribe, "confidence": conf},
                "genus": {"value": taxon.genus, "confidence": conf},
                "species": {"value": taxon.scientific_name, "confidence": conf},
            },
        )

    def _peer_name_vote(self, roi, taxon):
        rnd = GameRound.objects.create(player=self.peer, mode="classify", items=[])
        return GameAnswer.objects.create(
            round=rnd,
            player=self.peer,
            mode="classify",
            index=0,
            roi=roi,
            is_check=False,
            subfamily=taxon.subfamily,
            tribe=taxon.tribe,
            genus=taxon.genus,
            species=taxon.species,
        )

    def test_roi_taxonomy_green_blue_purple_and_combined_provenance(self):
        # 1. Validated -> Green truth + clickable Taxonomy Browser URLs on ALL 4 ranks
        val_roi = self._make_roi(taxon=self.taxon_ips, validated=True)
        t_val = game_taxonomy.roi_taxonomy(val_roi, player_id=self.player.pk)
        self.assertTrue(t_val["validated"])
        self.assertEqual(t_val["source"], "truth")
        self.assertEqual(t_val["dots"], ["truth"])
        self.assertEqual(t_val["source_label"], "Validated ID")
        self.assertEqual(
            (t_val["subfamily"], t_val["tribe"], t_val["genus"], t_val["species"]),
            ("Scolytinae", "Ipini", "Ips", "Ips typographus"),
        )
        val_urls = {r["rank"]: r["url"] for r in t_val["ranks"]}
        self.assertEqual(val_urls["subfamily"], "/taxonomy/?subfamily=Scolytinae")
        self.assertEqual(val_urls["tribe"], "/taxonomy/?subfamily=Scolytinae&tribe=Ipini")
        self.assertEqual(val_urls["genus"], "/taxonomy/?subfamily=Scolytinae&tribe=Ipini&genus=Ips")
        self.assertEqual(val_urls["species"], "/taxonomy/?species=sp_ips_typo")
        for u in val_urls.values():
            self.assertNotIn("/taxonomy/species/", u)

        # 2. Unvalidated + IBBI-AI prediction -> Blue AI ID + resolved Taxonomy Browser URLs on all 4 ranks
        ai_roi = self._make_roi(taxon=None, validated=False)
        self._predict(ai_roi, self.taxon_ips, conf=0.88)
        t_ai = game_taxonomy.roi_taxonomy(ai_roi, player_id=self.player.pk)
        self.assertFalse(t_ai["validated"])
        self.assertEqual(t_ai["source"], "ai")
        self.assertEqual(t_ai["dots"], ["ai"])
        self.assertEqual(t_ai["source_label"], "AI ID")
        self.assertEqual(t_ai["sure"], 88)
        self.assertEqual(t_ai["subfamily"], "Scolytinae")
        self.assertEqual(t_ai["tribe"], "Ipini")
        self.assertEqual(t_ai["genus"], "Ips")
        self.assertEqual(t_ai["species"], "Ips typographus")
        ai_urls = {r["rank"]: r["url"] for r in t_ai["ranks"]}
        self.assertEqual(ai_urls["subfamily"], "/taxonomy/?subfamily=Scolytinae")
        self.assertEqual(ai_urls["tribe"], "/taxonomy/?subfamily=Scolytinae&tribe=Ipini")
        self.assertEqual(ai_urls["genus"], "/taxonomy/?subfamily=Scolytinae&tribe=Ipini&genus=Ips")
        self.assertEqual(ai_urls["species"], "/taxonomy/?species=sp_ips_typo")

        # 3. Unvalidated + community player vote -> Purple Player ID
        pl_roi = self._make_roi(taxon=None, validated=False)
        self._peer_name_vote(pl_roi, self.taxon_xyl)
        t_pl = game_taxonomy.roi_taxonomy(pl_roi, player_id=self.player.pk)
        self.assertFalse(t_pl["validated"])
        self.assertEqual(t_pl["source"], "players")
        self.assertEqual(t_pl["dots"], ["players"])
        self.assertEqual(t_pl["source_label"], "Player ID")
        self.assertEqual(t_pl["species"], "Xyleborus affinis")
        self.assertEqual(t_pl["tribe"], "Xyleborini")

        # 4. Unvalidated + BOTH IBBI-AI and community player agreeing -> Blue + Purple dots
        both_roi = self._make_roi(taxon=None, validated=False)
        self._predict(both_roi, self.taxon_ips, conf=0.90)
        self._peer_name_vote(both_roi, self.taxon_ips)
        t_both = game_taxonomy.roi_taxonomy(both_roi, player_id=self.player.pk)
        self.assertEqual(t_both["dots"], ["ai", "players"])
        self.assertEqual(t_both["source_label"], "AI ID \u00b7 Player ID")

        # 5. Unnamed unvalidated ROI with no opinions -> None
        empty_roi = self._make_roi(taxon=None, validated=False)
        self.assertIsNone(game_taxonomy.roi_taxonomy(empty_roi, player_id=self.player.pk))

    def test_aspect_result_renders_full_taxonomy_ai_blue_and_community_purple(self):
        # AI-labeled unvalidated beetle on an Aspect community-consensus settled row
        ai_roi = self._make_roi(taxon=None, validated=False, aspect="")
        self._predict(ai_roi, self.taxon_ips, conf=0.91)
        row = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=ai_roi,
            kind=OrientGameAnswer.Kind.SETTLED,
            expected="dorsal",
            choice="dorsal",
            correct=True,
            points=3.0,
            answered_at=timezone.now(),
        )
        res = orient_game.result(row)
        self.assertEqual(res["consensus_source"], "players")
        self.assertEqual(res["taxonomy"]["source"], "ai")
        self.assertEqual(res["taxonomy"]["dots"], ["ai"])
        self.assertEqual(res["taxonomy"]["subfamily"], "Scolytinae")
        self.assertEqual(res["taxonomy"]["tribe"], "Ipini")
        self.assertEqual(res["taxonomy"]["species"], "Ips typographus")

        req = self.factory.get("/game/orientation/")
        req.user = self.player
        html = render_to_string("beetles/includes/orient_game_result.html", {"r": res}, request=req)
        self.assertIn("og-consensus-players", html)
        self.assertIn("Community consensus", html)
        # Over-image result overlay + embedded lightbox taxonomy JSON (no bulky sidebar taxonomy or click hint)
        self.assertIn('data-testid="og-photo-overlay"', html)
        self.assertIn('data-testid="og-overlay-answer"', html)
        self.assertIn("Dorsal", html)
        self.assertNotIn('data-testid="og-click-hint"', html)
        self.assertNotIn("Click image to inspect taxonomy.", html)
        self.assertNotIn('data-testid="og-taxonomy"', html)
        self.assertIn("data-og-taxonomy-json", html)
        self.assertIn("/taxonomy/?subfamily=Scolytinae", html)
        self.assertIn("/taxonomy/?species=sp_ips_typo", html)

        # Unsettled open Aspect vote displays Unknown on the over-image overlay and meta row
        open_row = OrientGameAnswer.objects.create(
            player=self.peer,
            beetle=ai_roi,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
            choice="dorsal",
            points=1.0,
            answered_at=timezone.now(),
        )
        open_res = orient_game.result(open_row)
        self.assertEqual(open_res["overlay_label"], "Unknown")
        self.assertFalse(open_res["overlay_known"])
        open_html = render_to_string("beetles/includes/orient_game_result.html", {"r": open_res}, request=req)
        self.assertIn('data-testid="og-overlay-answer">Unknown<', open_html)

        # Specimen label / skipped Aspect hides taxonomy
        skip_roi = self._make_roi(taxon=None, validated=False, aspect="")
        self._predict(skip_roi, self.taxon_ips, conf=0.91)
        skip_row = OrientGameAnswer.objects.create(
            player=self.peer,
            beetle=skip_roi,
            kind=OrientGameAnswer.Kind.OPEN,
            expected="",
            choice="skip",
            answered_at=timezone.now(),
        )
        self.assertIsNone(orient_game.result(skip_row)["taxonomy"])

    def test_morphology_map_and_picker_full_taxonomy_and_community_purple_vs_curator_green(self):
        ai_roi = self._make_roi(taxon=self.taxon_ips, validated=False)
        self._predict(ai_roi, self.taxon_ips, conf=0.87)
        val_roi = self._make_roi(taxon=self.taxon_xyl, validated=True)

        # Community-settled consensus pin (curator_verified=False) -> Purple pin/ring/legend
        MorphPartConsensus.objects.create(
            beetle_id=str(ai_roi.id),
            body_part="pronotum",
            subject="species:sp_ips_typo",
            body_region="pronotum",
            x=0.5,
            y=0.4,
            settled=True,
            curator_verified=False,
            n_pins=5,
        )
        loc_row = MorphGameAnswer.objects.create(
            player=self.player,
            question="loc:q1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            subject="species:sp_ips_typo",
            character="pronotum_shape",
            body_part="pronotum",
            body_region="pronotum",
            beetle_id=str(ai_roi.id),
            shown={
                "format": "check_photo",
                "mode": "pin",
                "species_id": "sp_ips_typo",
                "species_name": "Ips typographus",
                "beetle_id": str(ai_roi.id),
                "body_part": "pronotum",
                "body_part_display": "Pronotum",
                "body_region": "pronotum",
                "character_label": "shape",
                "recorded_state": "convex",
                "radius": 0.14,
            },
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin",
            pin_x=0.51,
            pin_y=0.41,
            pin_check=True,
            pin_hit=True,
            right=True,
            points=4.0,
            paid=True,
            answered_at=timezone.now(),
        )
        loc_ctx = morph_game.look(loc_row)
        self.assertTrue(loc_ctx["consensus_is_community"])
        self.assertEqual(loc_ctx["taxonomy"]["source"], "ai")
        self.assertEqual(loc_ctx["taxonomy"]["subfamily"], "Scolytinae")
        self.assertEqual(loc_ctx["taxonomy"]["tribe"], "Ipini")

        req = self.factory.get("/game/morphology/")
        req.user = self.player
        loc_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            {**loc_ctx, "areas": {"game_flag": True}},
            request=req,
        )
        self.assertIn("mg-verdict-community", loc_html)
        self.assertIn("mg-pin-target-ring--community", loc_html)
        self.assertIn("mg-pin-target-dot--community", loc_html)
        self.assertIn("mg-pin-tag--community", loc_html)
        self.assertIn("mg-legend-dot--target-community", loc_html)
        # Non-obscuring over-image status ribbon + embedded lightbox taxonomy (no bulky sidebar taxonomy or click hint)
        self.assertIn('data-testid="mg-map-overlay"', loc_html)
        self.assertIn('data-testid="mg-map-overlay-status">Consensus<', loc_html)
        self.assertNotIn('data-testid="mg-click-hint"', loc_html)
        self.assertNotIn("Click image to inspect taxonomy.", loc_html)
        self.assertNotIn('data-testid="mg-taxonomy"', loc_html)
        self.assertIn("data-mg-taxonomy-json", loc_html)
        self.assertIn("/taxonomy/?subfamily=Scolytinae", loc_html)

        # Unsettled Morphology Map pin shows Unknown on the over-image status ribbon
        unsettled_row = MorphGameAnswer.objects.create(
            player=self.peer,
            question="loc:q_unknown",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            subject="species:sp_xyl_aff",
            character="pronotum_shape",
            body_part="pronotum",
            body_region="pronotum",
            beetle_id=str(val_roi.id),
            shown={
                "format": "check_photo",
                "mode": "pin",
                "species_id": "sp_xyl_aff",
                "species_name": "Xyleborus affinis",
                "beetle_id": str(val_roi.id),
                "body_part": "pronotum",
                "body_part_display": "Pronotum",
                "body_region": "pronotum",
                "radius": 0.14,
            },
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin",
            pin_x=0.5,
            pin_y=0.4,
            points=2.0,
            paid=True,
            answered_at=timezone.now(),
        )
        unsettled_ctx = morph_game.look(unsettled_row)
        self.assertEqual(unsettled_ctx["map_overlay_status"], "Unknown")
        unsettled_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            {**unsettled_ctx, "areas": {"game_flag": True}},
            request=req,
        )
        self.assertIn('data-testid="mg-map-overlay-status">Unknown<', unsettled_html)

        # Morphology Picker: over-image state overlay (including Unknown when state is blank) + clickable taxonomy lightbox JSON
        pair_row = MorphGameAnswer.objects.create(
            player=self.player,
            question="pair:q1",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.REAL,
            subject="species:sp_ips_typo",
            character="pronotum_shape",
            body_part="pronotum",
            body_region="pronotum",
            beetle_id=str(ai_roi.id),
            shown={
                "format": "match_beetle",
                "species_id": "sp_ips_typo",
                "species_name": "Ips typographus",
                "body_part": "pronotum",
                "body_part_display": "Pronotum",
                "character_label": "shape",
                "recorded_state": "convex",
                "target_slots": [0],
                "picked_slots": [0],
                "slots": [
                    {"beetle_id": str(ai_roi.id), "species_id": "sp_ips_typo", "species_name": "Ips typographus", "state": "convex"},
                    {"beetle_id": str(val_roi.id), "species_id": "sp_xyl_aff", "species_name": "Xyleborus affinis", "state": ""},
                ],
            },
            choice=MorphGameAnswer.Choice.MATCH,
            picked="0",
            right=True,
            points=5.0,
            paid=True,
            answered_at=timezone.now(),
        )
        pair_ctx = morph_game.look(pair_row)
        self.assertEqual(pair_ctx["match_photos"][0]["taxonomy"]["source"], "ai")
        self.assertEqual(pair_ctx["match_photos"][0]["state_display"], "convex")
        self.assertTrue(pair_ctx["match_photos"][0]["state_known"])
        self.assertEqual(pair_ctx["match_photos"][1]["taxonomy"]["source"], "truth")
        self.assertEqual(pair_ctx["match_photos"][1]["state_display"], "Unknown")
        self.assertFalse(pair_ctx["match_photos"][1]["state_known"])
        self.assertIn("0", pair_ctx["taxonomy_by_slot"])
        self.assertIn("1", pair_ctx["taxonomy_by_slot"])

        pair_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            {**pair_ctx, "areas": {"game_flag": True}},
            request=req,
        )
        self.assertNotIn('data-testid="mg-tile-taxonomy"', pair_html)
        self.assertIn('data-testid="mg-tile-overlay"', pair_html)
        self.assertIn('data-testid="mg-tile-state">convex<', pair_html)
        self.assertIn('data-testid="mg-tile-state">Unknown<', pair_html)
        self.assertNotIn('data-testid="mg-click-hint"', pair_html)
        self.assertNotIn("Click an image to inspect taxonomy.", pair_html)
        self.assertIn("data-mg-taxonomy-json", pair_html)
        self.assertIn("gtax-dot--ai", pair_html)
        self.assertIn("gtax-dot--truth", pair_html)
        self.assertIn("mg-pin-target-dot--community", pair_html)

    def test_fact_check_full_taxonomy_and_reader_consensus_purple_vs_editor_green(self):
        src = KnowledgeSource.objects.create(
            source_id="src_1",
            citation="Wood 1982. Bark and Ambrosia Beetles.",
            doi="10.1234/test-wood",
            kind="paper",
        )
        fact = KnowledgeFact.objects.create(
            fact_id="fact_1",
            subject="species:sp_ips_typo",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            target="gbif:123",
            label="Picea abies",
            in_release=True,
            works=2,
        )
        KnowledgeEvidence.objects.create(fact=fact, source=src, supports=True, where="p. 12")
        row = FactGameAnswer.objects.create(
            player=self.player,
            question="fc:q1",
            kind=FactGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject="species:sp_ips_typo",
            section=KnowledgeFact.Section.HOSTS,
            predicate="has_host",
            source_id=src.source_id,
            source_shown=True,
            choice=FactGameAnswer.Choice.YES,
            settled=fact_game_rules.READERS,
            right=True,
            points=5.0,
            paid=True,
            answered_at=timezone.now(),
            shown={
                "name": "Ips typographus",
                "statement": {"text": "Picea abies", "label": "Picea abies", "target": "gbif:123", "group": ""},
                "citation": src.citation,
                "where": "p. 12",
                "link": "https://doi.org/10.1234/test-wood",
                "source_kind": src.kind,
                "style": "mcq",
                "candidate_index": 0,
                "picked_index": 0,
                "options": [
                    {
                        "subject": "species:sp_ips_typo",
                        "species": "Ips typographus",
                        "section": "hosts",
                        "predicate": "has_host",
                        "label": "Picea abies",
                        "text": "Picea abies",
                        "target": "gbif:123",
                        "group": "",
                    },
                ],
            },
        )
        fake_outcome = fact_game_rules.Outcome(
            says=True,
            confidence=1.0,
            settled=fact_game_rules.READERS,
            check="",
            right=True,
            proof=None,
        )
        with mock.patch.object(fact_game.scores.Pages, "judge", return_value=fake_outcome):
            ctx = fact_game.look(row)
        self.assertTrue(ctx["is_reader_consensus"])
        # Fact Check omits taxonomy block completely, while keeping species name clickable to Taxonomy Browser
        self.assertIsNone(ctx["taxonomy"])
        self.assertEqual(ctx["mcq_options"][0]["species_url"], "/taxonomy/?species=sp_ips_typo#kg-hosts")

        req = self.factory.get("/game/source/")
        req.user = self.player
        html = render_to_string(
            "beetles/includes/fact_game_result.html",
            {**ctx, "areas": {"game_flag": True}},
            request=req,
        )
        self.assertIn("fg-verdict-community", html)
        self.assertIn("fg-correct-community", html)
        self.assertIn("fg-tag-community", html)
        self.assertIn("Reader consensus", html)
        self.assertNotIn('data-testid="fg-taxonomy"', html)
        self.assertNotIn("Scolytinae", html)
        self.assertNotIn("Ipini", html)
        self.assertIn('data-testid="fg-species-link"', html)
        self.assertIn('href="/taxonomy/?species=sp_ips_typo#kg-hosts"', html)
        self.assertNotIn("/taxonomy/species/", html)

        # History session serializer also omits Fact Check taxonomy while preserving reader consensus and species link
        hist_item = game_session_review._fact_item(row)
        self.assertTrue(hist_item["fact"]["is_reader_consensus"])
        self.assertEqual(hist_item["consensus_source"], "players")
        self.assertIsNone(hist_item["fact"]["taxonomy"])
        self.assertEqual(hist_item["fact"]["species_url"], "/taxonomy/?species=sp_ips_typo#kg-hosts")

    def test_classic_answer_review_attaches_clickable_taxonomy_browser_urls_for_all_ranks(self):
        val_roi = self._make_roi(taxon=self.taxon_ips, validated=True)
        ai_roi = self._make_roi(taxon=None, validated=False)
        self._predict(ai_roi, self.taxon_xyl, conf=0.89)

        rnd = GameRound.objects.create(
            player=self.player,
            mode="classify",
            items=[{"a": str(val_roi.id), "b": None, "check": True, "mode": "classify"}],
        )
        ans = GameAnswer.objects.create(
            round=rnd,
            player=self.player,
            mode="classify",
            index=0,
            roi=val_roi,
            is_check=True,
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )
        rev = game_answer_review.review(ans, rnd.items[0])
        beetle_urls = {r["rank"]: r["url"] for r in rev["beetles"][0]["ranks"]}
        self.assertEqual(beetle_urls["subfamily"], "/taxonomy/?subfamily=Scolytinae")
        self.assertEqual(beetle_urls["tribe"], "/taxonomy/?subfamily=Scolytinae&tribe=Ipini")
        self.assertEqual(beetle_urls["genus"], "/taxonomy/?subfamily=Scolytinae&tribe=Ipini&genus=Ips")
        self.assertEqual(beetle_urls["species"], "/taxonomy/?species=sp_ips_typo")

        cls_ranks = {r["rank"]: r for r in rev["classify"]["ranks"]}
        self.assertEqual(cls_ranks["tribe"]["yours_url"], "/taxonomy/?subfamily=Scolytinae&tribe=Xyleborini")
        self.assertEqual(cls_ranks["species"]["yours_url"], "/taxonomy/?species=sp_xyl_aff")

        # Unvalidated AI-backed ROI also gets resolved Taxonomy Browser URLs on ranks and AI column
        rnd_open = GameRound.objects.create(
            player=self.player,
            mode="classify",
            items=[{"a": str(ai_roi.id), "b": None, "check": False, "mode": "classify"}],
        )
        ans_open = GameAnswer.objects.create(
            round=rnd_open,
            player=self.player,
            mode="classify",
            index=0,
            roi=ai_roi,
            is_check=False,
            subfamily="Scolytinae",
        )
        rev_open = game_answer_review.review(ans_open, rnd_open.items[0])
        open_urls = {r["rank"]: r["url"] for r in rev_open["beetles"][0]["ranks"]}
        self.assertEqual(open_urls["subfamily"], "/taxonomy/?subfamily=Scolytinae")
        self.assertEqual(open_urls["tribe"], "/taxonomy/?subfamily=Scolytinae&tribe=Xyleborini")
        self.assertEqual(open_urls["genus"], "/taxonomy/?subfamily=Scolytinae&tribe=Xyleborini&genus=Xyleborus")
        self.assertEqual(open_urls["species"], "/taxonomy/?species=sp_xyl_aff")
        for r in rev_open["beetles"][0]["ranks"]:
            self.assertEqual(r["columns"]["ai"]["url"], open_urls[r["rank"]])

        # game_taxonomy_block.html links all 4 ranks (subfamily, tribe, genus, species)
        block_html = render_to_string(
            "beetles/includes/game_taxonomy_block.html",
            {"taxonomy": game_taxonomy.roi_taxonomy(val_roi, player_id=self.player.pk), "show_source": True},
        )
        self.assertIn('href="/taxonomy/?subfamily=Scolytinae"', block_html)
        self.assertIn('href="/taxonomy/?subfamily=Scolytinae&amp;tribe=Ipini"', block_html)
        self.assertIn('href="/taxonomy/?subfamily=Scolytinae&amp;tribe=Ipini&amp;genus=Ips"', block_html)
        self.assertIn('href="/taxonomy/?species=sp_ips_typo"', block_html)

    def test_confetti_celebration_distinguishes_curator_green_community_purple_and_open_grey(self):
        green = game_answer_review.celebrate_points(10, verified=True, complete=True)
        purple = game_answer_review.celebrate_points(10, verified=False, complete=True, players=True)
        blue = game_answer_review.celebrate_points(10, verified=False, complete=True, ai=True)
        grey = game_answer_review.celebrate_points(10, verified=False, complete=True)
        self.assertEqual(green["colour"], "green")
        self.assertEqual(purple["colour"], "purple")
        self.assertEqual(blue["colour"], "blue")
        self.assertEqual(grey["colour"], "grey")

