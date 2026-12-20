"""
Tests for Morphology Map peer-review sub-mode (``pin_review``) and friendly pending-points copy:
- Pure rules in ``morph_game_rules`` (``build_review_pins``, ``pin_within_radius``, ``score_pin_review``)
- Random swap between direct pin placement (``pin``) and peer-review (``pin_review``) inside Morphology Map
  without exposing a separate game mode
- Zero anti-cheat leakage in ``morph_game.question(row)``
- Peer policing & crowdsourcing guard (real player/consensus picks promote consensus; random bootstrap picks never lock consensus)
- End-to-end scoring, retroactive consensus bonus in ``rescore()``, and ``not_visible`` / ``skip`` handling
- Rendered question & result HTML parsed with stdlib ``html.parser.HTMLParser`` (zero script regexes)
- Friendly unpaid & held copy across Morphology Map and Fact Check result cards
- Node.js runtime verification for bidirectional photo-pin / sidebar-choice / keyboard selection and Back history
"""
from html.parser import HTMLParser
import json
import math
from pathlib import Path
import random
import re
import shutil
import subprocess
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import (
    game_levels,
    morph_game,
    morph_game_rules as rules,
    morph_game_scores as scores,
    site_sections,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import (
    MorphGameAnswer,
    MorphGamePlayer,
    MorphPartConsensus,
)
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, ReadingCase
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase

User = get_user_model()
REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES_DIR = REPO_ROOT / "beetlesgallery" / "templates"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"
PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


class _DomCollector(HTMLParser):
    """Collect elements and text content using stdlib HTMLParser."""

    def __init__(self):
        super().__init__()
        self.elements = []
        self.text_parts = []
        self._skip_text = False

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))
        if tag in ("script", "style"):
            self._skip_text = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip_text = False

    def handle_data(self, data):
        if not self._skip_text:
            self.text_parts.append(data)

    @property
    def visible_text(self):
        return " ".join("".join(self.text_parts).split())


def _parse_html(html_text):
    parser = _DomCollector()
    parser.feed(html_text)
    parser.close()
    return parser


class PinReviewRulesTests(SimpleTestCase):
    """Pure unit tests for ``build_review_pins``, ``pin_within_radius``, and ``score_pin_review``."""

    def test_build_review_pins_with_consensus_and_player_pins_deduplicates_and_pads(self):
        rng = random.Random(42)
        existing = [
            {"x": 0.51, "y": 0.41, "answer_id": 10},  # within 0.06 of consensus -> deduplicated
            {"x": 0.25, "y": 0.72, "answer_id": 11},  # distinct player pin -> kept
            {"x": 0.26, "y": 0.73, "answer_id": 12},  # within 0.06 of pin 11 -> deduplicated
            {"x": 1.40, "y": 0.50, "answer_id": 13},  # out of bounds -> ignored
        ]
        pins = rules.build_review_pins(
            existing,
            consensus_pin={"x": 0.50, "y": 0.40},
            count=4,
            rng=rng,
        )
        self.assertEqual(len(pins), 4)
        self.assertEqual([p["slot"] for p in pins], [0, 1, 2, 3])
        self.assertEqual([p["label"] for p in pins], ["1", "2", "3", "4"])

        sources = [p["source"] for p in pins]
        self.assertEqual(sources.count("consensus"), 1)
        self.assertEqual(sources.count("player"), 1)
        self.assertEqual(sources.count("random"), 2)

        player_pin = next(p for p in pins if p["source"] == "player")
        self.assertEqual(player_pin["answer_id"], 11)
        self.assertAlmostEqual(player_pin["x"], 0.25, places=4)
        self.assertAlmostEqual(player_pin["y"], 0.72, places=4)

        # Every pair of returned pins is at least PIN_REVIEW_DEDUP_DIST apart
        for i in range(len(pins)):
            for j in range(i + 1, len(pins)):
                dist = math.hypot(pins[i]["x"] - pins[j]["x"], pins[i]["y"] - pins[j]["y"])
                self.assertGreaterEqual(dist, rules.PIN_REVIEW_DEDUP_DIST - 1e-6)

        # Determinism with same seed
        pins_repeat = rules.build_review_pins(
            existing,
            consensus_pin={"x": 0.50, "y": 0.40},
            count=4,
            rng=random.Random(42),
        )
        self.assertEqual(pins, pins_repeat)

    def test_build_review_pins_cold_start_generates_four_well_spaced_random_points(self):
        pins = rules.build_review_pins([], consensus_pin=None, count=4, rng=random.Random(7))
        self.assertEqual(len(pins), 4)
        self.assertEqual([p["slot"] for p in pins], [0, 1, 2, 3])
        self.assertEqual([p["label"] for p in pins], ["1", "2", "3", "4"])
        for p in pins:
            self.assertEqual(p["source"], "random")
            self.assertIsNone(p["answer_id"])
            self.assertGreaterEqual(p["x"], 0.12)
            self.assertLessEqual(p["x"], 0.88)
            self.assertGreaterEqual(p["y"], 0.12)
            self.assertLessEqual(p["y"], 0.88)
        for i in range(len(pins)):
            for j in range(i + 1, len(pins)):
                dist = math.hypot(pins[i]["x"] - pins[j]["x"], pins[i]["y"] - pins[j]["y"])
                self.assertGreaterEqual(dist, rules.PIN_REVIEW_SYNTH_MIN_DIST - 1e-6)

    def test_build_review_pins_skips_not_visible_consensus_and_supports_one_or_two_player_pins(self):
        pins = rules.build_review_pins(
            [(0.30, 0.30), (0.70, 0.70)],
            consensus_pin={"x": 0.50, "y": 0.50, "not_visible": True},
            count=4,
            rng=random.Random(99),
        )
        self.assertEqual(len(pins), 4)
        sources = [p["source"] for p in pins]
        self.assertEqual(sources.count("consensus"), 0)
        self.assertEqual(sources.count("player"), 2)
        self.assertEqual(sources.count("random"), 2)

    def test_build_review_pins_default_eight_points_cold_start_and_max_picks_rule(self):
        self.assertEqual(rules.PIN_REVIEW_MAX_PINS, 8)
        self.assertEqual(rules.PIN_REVIEW_MAX_PICKS, 2)
        self.assertEqual(rules.pin_review_max_picks(8), 2)
        self.assertEqual(rules.pin_review_max_picks(6), 1)
        self.assertEqual(rules.pin_review_max_picks(4), 1)
        pins = rules.build_review_pins([], consensus_pin=None, rng=random.Random(17))
        self.assertEqual(len(pins), 8)
        self.assertEqual([p["slot"] for p in pins], list(range(8)))
        self.assertEqual([p["label"] for p in pins], [str(i + 1) for i in range(8)])
        for i in range(len(pins)):
            for j in range(i + 1, len(pins)):
                dist = math.hypot(pins[i]["x"] - pins[j]["x"], pins[i]["y"] - pins[j]["y"])
                self.assertGreaterEqual(dist, rules.PIN_REVIEW_DEDUP_DIST - 1e-6)

    def test_score_pin_review_multi_pick_full_partial_and_miss(self):
        settled = rules.ConsensusState(x=0.50, y=0.50, not_visible=False, curator_verified=True, settled=True)
        pins = [
            {"slot": 0, "label": "1", "x": 0.50, "y": 0.50, "source": "consensus", "answer_id": None},
            {"slot": 1, "label": "2", "x": 0.54, "y": 0.52, "source": "player", "answer_id": 5},
            {"slot": 2, "label": "3", "x": 0.18, "y": 0.20, "source": "random", "answer_id": None},
            {"slot": 3, "label": "4", "x": 0.82, "y": 0.84, "source": "random", "answer_id": None},
            {"slot": 4, "label": "5", "x": 0.18, "y": 0.82, "source": "random", "answer_id": None},
            {"slot": 5, "label": "6", "x": 0.82, "y": 0.20, "source": "random", "answer_id": None},
            {"slot": 6, "label": "7", "x": 0.20, "y": 0.50, "source": "random", "answer_id": None},
            {"slot": 7, "label": "8", "x": 0.80, "y": 0.50, "source": "random", "answer_id": None},
        ]
        # Both picked points hit -> 100% full credit (frons = 5.0)
        both_hit = rules.score_pin_review([0, 1], pins, "frons", settled)
        self.assertEqual((both_hit.right, both_hit.pin_hit, both_hit.points, both_hit.proof), (True, True, 5.0, True))
        # 1 hit + 1 miss -> 50% partial credit (frons = 2.5, pronotum = 1.75)
        half_hit = rules.score_pin_review([0, 2], pins, "frons", settled)
        self.assertEqual((half_hit.right, half_hit.pin_hit, half_hit.points, half_hit.proof), (True, True, 2.5, True))
        half_large = rules.score_pin_review("pin_slot:0,2", pins, "pronotum", settled)
        self.assertEqual((half_large.right, half_large.pin_hit, half_large.points, half_large.proof), (True, True, 1.75, True))
        # 0 hits + 2 misses -> 0.0 pts, wrong
        both_miss = rules.score_pin_review([2, 3], pins, "frons", settled)
        self.assertEqual((both_miss.right, both_miss.pin_hit, both_miss.points, both_miss.proof), (False, False, 0.0, False))
        # Retroactive rescore for open 2-pick: 1/2 hit gets open (3.0) + half bonus (1.5) = 4.5
        retro_half = rules.score_pin_review([0, 2], pins, "frons", settled, pin_check=False)
        self.assertEqual((retro_half.right, retro_half.pin_hit, retro_half.points, retro_half.proof), (True, True, 4.5, None))
        retro_both = rules.score_pin_review([0, 1], pins, "frons", settled, pin_check=False)
        self.assertEqual((retro_both.right, retro_both.pin_hit, retro_both.points, retro_both.proof), (True, True, 6.0, None))

    def test_score_pin_review_verified_open_retroactive_closest_and_not_visible(self):
        settled = rules.ConsensusState(x=0.50, y=0.50, not_visible=False, curator_verified=True, settled=True)
        settled_nv = rules.ConsensusState(x=None, y=None, not_visible=True, curator_verified=False, settled=True)
        pins = [
            {"slot": 0, "label": "1", "x": 0.50, "y": 0.50, "source": "consensus", "answer_id": None},
            {"slot": 1, "label": "2", "x": 0.54, "y": 0.52, "source": "player", "answer_id": 5},
            {"slot": 2, "label": "3", "x": 0.18, "y": 0.20, "source": "random", "answer_id": None},
            {"slot": 3, "label": "4", "x": 0.82, "y": 0.84, "source": "random", "answer_id": None},
        ]

        # Verified hit on consensus pin (frons = medium 1.0x -> +5.0)
        hit = rules.score_pin_review(0, pins, "frons", settled)
        self.assertEqual((hit.right, hit.pin_hit, hit.points, hit.proof), (True, True, 5.0, True))

        # Verified hit on distinct player pin inside radius (scutellum = fine 1.5x -> +7.5)
        fine_hit = rules.score_pin_review(1, pins, "scutellum", settled)
        self.assertEqual((fine_hit.right, fine_hit.pin_hit, fine_hit.points, fine_hit.proof), (True, True, 7.5, True))

        # Verified miss on far decoy -> 0.0 pts (never negative), right=False, pin_hit=False, proof=False
        miss = rules.score_pin_review(2, pins, "frons", settled)
        self.assertEqual((miss.right, miss.pin_hit, miss.points, miss.proof), (False, False, 0.0, False))

        # Unpaid verified hit -> 0.0 pts while preserving proof=True
        unpaid_hit = rules.score_pin_review(0, pins, "frons", settled, paid=False)
        self.assertEqual((unpaid_hit.right, unpaid_hit.pin_hit, unpaid_hit.points, unpaid_hit.proof), (True, True, 0.0, True))

        # Open review (unsettled) -> upfront open_pin_pts scaled (pronotum = large 0.7x -> 2.0; frons = 3.0)
        open_res = rules.score_pin_review(1, pins, "frons", None, pin_check=False)
        self.assertEqual((open_res.right, open_res.pin_hit, open_res.points, open_res.proof), (None, None, 3.0, None))
        open_unpaid = rules.score_pin_review(1, pins, "frons", None, pin_check=False, paid=False)
        self.assertEqual(open_unpaid.points, 0.0)

        # Retroactive rescore when open review later settles: hit gets open + bonus (3 + 3 = 6.0)
        retro_hit = rules.score_pin_review(1, pins, "frons", settled, pin_check=False)
        self.assertEqual((retro_hit.right, retro_hit.pin_hit, retro_hit.points, retro_hit.proof), (True, True, 6.0, None))
        retro_miss = rules.score_pin_review(3, pins, "frons", settled, pin_check=False)
        self.assertEqual((retro_miss.right, retro_miss.pin_hit, retro_miss.points, retro_miss.proof), (False, False, 3.0, None))

        # Cold-start random points ALL outside radius when consensus later settles -> closest point is rewarded!
        far_pins = [
            {"slot": 0, "label": "1", "x": 0.28, "y": 0.50, "source": "random", "answer_id": None},  # d = 0.22 (closest)
            {"slot": 1, "label": "2", "x": 0.15, "y": 0.15, "source": "random", "answer_id": None},  # d = 0.49
            {"slot": 2, "label": "3", "x": 0.85, "y": 0.15, "source": "random", "answer_id": None},  # d = 0.49
            {"slot": 3, "label": "4", "x": 0.85, "y": 0.85, "source": "random", "answer_id": None},  # d = 0.49
        ]
        closest_hit = rules.score_pin_review(0, far_pins, "frons", settled, pin_check=False)
        self.assertEqual((closest_hit.right, closest_hit.pin_hit, closest_hit.points), (True, True, 6.0))
        farther_miss = rules.score_pin_review(1, far_pins, "frons", settled, pin_check=False)
        self.assertEqual((farther_miss.right, farther_miss.pin_hit, farther_miss.points), (False, False, 3.0))

        # Not visible handling matches score_pin_only
        nv_open = rules.score_pin_review(None, pins, "frons", None, is_not_visible=True)
        self.assertEqual((nv_open.right, nv_open.points), (None, 0.5))
        nv_agreed = rules.score_pin_review(None, pins, "frons", settled_nv, is_not_visible=True)
        self.assertEqual((nv_agreed.right, nv_agreed.points), (True, 0.5))
        nv_vis = rules.score_pin_review(None, pins, "frons", settled, pin_check=True, is_not_visible=True)
        self.assertEqual((nv_vis.right, nv_vis.pin_hit, nv_vis.points, nv_vis.proof), (False, False, 0.0, False))


class MorphPinReviewIntegrationTests(MorphGameBase):
    """End-to-end engine, anti-cheat, peer policing, consensus guard, HTML, and copy tests."""

    def _make_proven_user(self, username):
        user = User.objects.create_user(username, password="pw")
        for j in range(5):
            MorphGameAnswer.objects.create(
                player=user,
                question=f"q-proven-{username}-{j}",
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                kind=MorphGameAnswer.Kind.SETTLED,
                subject="species:SEED-0",
                body_part="pronotum",
                body_region="thorax",
                beetle_id=f"00000000-0000-0000-0000-00000000001{j}",
                pin_x=0.5,
                pin_y=0.5,
                pin_check=True,
                pin_hit=True,
                choice=MorphGameAnswer.Choice.MATCH,
                picked="pin",
                right=True,
                points=3.5,
                points_first=3.5,
                shown={"mode": "pin"},
            )
        scores.count_again([user.pk])
        self.assertTrue(MorphGamePlayer.objects.get(pk=user.pk).proven)
        return user

    def test_random_swap_serves_both_pin_and_pin_review_under_morphology_map_with_no_new_game_mode(self):
        self._seed_four_species()

        # No new game mode added to mode labels, game_levels, or site_sections
        self.assertEqual(set(rules.MODE_LABELS.keys()), {rules.CHECK_PHOTO, rules.MATCH_BEETLE})
        self.assertEqual(rules.MODE_LABELS[rules.CHECK_PHOTO], "Morphology Map")
        self.assertNotIn("pin_review", game_levels.ALL_GAME_MODE_KEYS)
        self.assertNotIn("pin_review", str(site_sections.SECTIONS))

        seen_modes = set()
        for seed in range(30):
            rng = random.Random(seed)
            facts = morph_game._visible_trait_facts()
            pool = morph_game._eligible_pool()
            entries = [e for items in pool.values() for e in items]
            photos_by_sp, taxa_by_sp = morph_game._hydrate_beetles(entries)
            row = morph_game._make_check_photo(
                self.player,
                facts,
                photos_by_sp,
                taxa_by_sp,
                {},
                set(),
                set(),
                rng=rng,
            )
            self.assertIsNotNone(row)
            self.assertEqual(row.format, MorphGameAnswer.Format.CHECK_PHOTO)
            seen_modes.add(row.shown.get("mode"))
            q = morph_game.question(row)
            self.assertEqual(q["mode_label"], "Morphology Map")
            row.delete()
            if {"pin", "pin_review"} <= seen_modes:
                break

        self.assertEqual(seen_modes, {"pin", "pin_review"})

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=1.0)
    def test_pin_review_question_zero_leakage_and_excludes_self_pins(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]

        # Seed self pin (MUST be excluded) and another player's pin (MUST be included)
        MorphGameAnswer.objects.create(
            player=self.player,
            question="self-pin-prev",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id="other-fact",
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(beetle.id),
            pin_x=0.18,
            pin_y=0.22,
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin",
            shown={"mode": "pin"},
        )
        other_ans = MorphGameAnswer.objects.create(
            player=self.other,
            question="other-pin-prev",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(beetle.id),
            pin_x=0.52,
            pin_y=0.43,
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin",
            shown={"mode": "pin"},
        )

        row = morph_game.next_question(self.player, submode="locate", region="thorax", group="species:M-1")
        self.assertIsNotNone(row)
        self.assertEqual(row.shown["mode"], "pin_review")
        self.assertFalse(row.shown["needs_pin"])
        self.assertTrue(row.shown["has_real_pins"])

        # Server-side shown has 8 pins with other's pin and excludes self's pin
        server_pins = row.shown["review_pins"]
        self.assertEqual(len(server_pins), 8)
        self.assertEqual(row.shown["max_picks"], 2)
        self.assertTrue(any(p["source"] == "player" and p["answer_id"] == other_ans.pk for p in server_pins))
        self.assertFalse(any(abs(p["x"] - 0.18) < 1e-3 and abs(p["y"] - 0.22) < 1e-3 and p["source"] == "player" for p in server_pins))

        # Frontend question(row) NEVER leaks source, answer_id, has_real_pins, species, beetle_id, kind, or pin_check
        q = morph_game.question(row)
        self.assertTrue(q["is_pin_review"])
        self.assertFalse(q["needs_pin"])
        self.assertEqual(q["mode"], "pin_review")
        self.assertEqual(q["mode_label"], "Morphology Map")
        self.assertEqual(q["review_max_picks"], 2)
        self.assertEqual(len(q["review_pins"]), 8)
        for p in q["review_pins"]:
            self.assertEqual(set(p.keys()), {"slot", "label", "x", "y"})

        serialized = json.dumps(q)
        for forbidden in ("source", "answer_id", "has_real_pins", "species_id", "species_name", "beetle_id", "fact_id", "pin_check"):
            self.assertNotIn(forbidden, q)
        self.assertNotIn(str(beetle.id), serialized)
        self.assertNotIn(data["M-1"]["taxon"].scientific_name, serialized)

    def test_peer_policing_real_pin_picks_promote_consensus_and_reject_outlier(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]

        good_player = self._make_proven_user("good_pinner")
        junk_player = self._make_proven_user("junk_pinner")
        rev1 = self._make_proven_user("reviewer_1")
        rev2 = self._make_proven_user("reviewer_2")

        # Good player places pronotum pin at (0.50, 0.40); junk player places far outlier at (0.90, 0.90)
        good_ans = MorphGameAnswer.objects.create(
            player=good_player,
            question="good-pin-1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(beetle.id),
            pin_x=0.50,
            pin_y=0.40,
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin",
            paid=True,
            shown={"mode": "pin"},
        )
        MorphGameAnswer.objects.create(
            player=junk_player,
            question="junk-pin-1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(beetle.id),
            pin_x=0.90,
            pin_y=0.90,
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin",
            paid=True,
            shown={"mode": "pin"},
        )
        scores.recompute_consensus(str(beetle.id), "pronotum")
        cons = MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum")
        self.assertFalse(cons.settled)

        # Two proven reviewers get pin_review showing both pins and pick the good player's pin
        with override_settings(GAME_MORPH_PIN_REVIEW_SHARE=1.0):
            for reviewer in (rev1, rev2):
                rev_row = morph_game.next_question(reviewer, submode="locate", region="thorax", group="species:M-1")
                self.assertEqual(rev_row.shown["mode"], "pin_review")
                good_slot = next(
                    p["slot"] for p in rev_row.shown["review_pins"]
                    if p["source"] == "player" and p["answer_id"] == good_ans.pk
                )
                ans, fresh = morph_game.answer(reviewer, rev_row.pk, f"pin_slot:{good_slot}")
                self.assertTrue(fresh)
                self.assertEqual(ans.shown["chosen_source"], "player")

        cons.refresh_from_db()
        self.assertTrue(cons.settled)
        self.assertFalse(cons.not_visible)
        self.assertEqual(cons.n_pins, 4)  # good_player + junk_player + rev1 + rev2 (3/4 = 75% inliers!)
        self.assertLess(math.hypot(cons.x - 0.50, cons.y - 0.40), 0.03)

    def test_crowdsourcing_guard_random_bootstrap_picks_never_lock_consensus_but_still_earn_retro_bonus(self):
        data = self._seed_four_species()
        beetle = data["M-2"]["beetle"]
        fact = data["M-2"]["pron_fact"]

        reviewers = [self._make_proven_user(f"boot_rev_{i}") for i in range(4)]
        # Fixed cold-start random pin at (0.48, 0.42) so all 4 proven reviewers pick the exact same random dot
        fixed_random_pins = [
            {"slot": 0, "label": "1", "x": 0.48, "y": 0.42, "source": "random", "answer_id": None},
            {"slot": 1, "label": "2", "x": 0.20, "y": 0.20, "source": "random", "answer_id": None},
            {"slot": 2, "label": "3", "x": 0.80, "y": 0.20, "source": "random", "answer_id": None},
            {"slot": 3, "label": "4", "x": 0.80, "y": 0.80, "source": "random", "answer_id": None},
        ]

        rev_rows = []
        for idx, reviewer in enumerate(reviewers):
            row = MorphGameAnswer.objects.create(
                player=reviewer,
                question=f"cold-boot-{idx}",
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                kind=MorphGameAnswer.Kind.REAL,
                fact_id=fact.fact_id,
                subject="species:M-2",
                body_part="pronotum",
                body_region="thorax",
                beetle_id=str(beetle.id),
                pin_check=False,
                shown={
                    "format": MorphGameAnswer.Format.CHECK_PHOTO,
                    "mode": "pin_review",
                    "needs_pin": False,
                    "species_id": "M-2",
                    "species_name": data["M-2"]["taxon"].scientific_name,
                    "beetle_id": str(beetle.id),
                    "body_part": "pronotum",
                    "body_part_display": "pronotum",
                    "body_region": "thorax",
                    "review_pins": fixed_random_pins,
                    "has_real_pins": False,
                    "radius": 0.18,
                },
            )
            ans, _ = morph_game.answer(reviewer, row.pk, "pin_slot:0")
            self.assertEqual(ans.points, 2.0)  # large pronotum open upfront = 2.0
            self.assertEqual(ans.shown["chosen_source"], "random")
            self.assertAlmostEqual(ans.pin_x, 0.48, places=4)
            rev_rows.append(ans)

        # Consensus MUST NOT settle from random bootstrap picks!
        cons = MorphPartConsensus.objects.filter(beetle_id=str(beetle.id), body_part="pronotum").first()
        if cons is not None:
            self.assertFalse(cons.settled)
            self.assertEqual(cons.n_pins, 0)

        # Random bootstrap picks must NOT leak into _existing_pins_for_review or _community_pins
        self.assertEqual(morph_game._existing_pins_for_review(beetle.id, "pronotum", self.player), [])
        self.assertEqual(morph_game._community_pins(rev_rows[0]), ([], 0))

        # Once a curator (or real player pins) settles consensus near (0.50, 0.40), rescore() pays retroactive bonus!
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
        scores.rescore()
        rev_rows[0].refresh_from_db()
        self.assertTrue(rev_rows[0].pin_hit)
        self.assertTrue(rev_rows[0].right)
        self.assertEqual(rev_rows[0].points, 4.0)  # 2.0 open + 2.0 retroactive consensus bonus!

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=1.0)
    def test_rendered_pin_review_question_and_result_html_and_verified_scoring(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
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
        self.client.force_login(self.player)

        with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.10):
            res_next = self.client.post(
                reverse("morph_game_next"),
                {"submode": "locate", "region": "thorax"},
            )
        self.assertEqual(res_next.status_code, 200)
        q_html = res_next.json()["card"]
        parsed_q = _parse_html(q_html)
        testids_q = [attrs.get("data-testid", "") for _tag, attrs in parsed_q.elements]

        self.assertIn("Pick up to 2 locations closest to the", parsed_q.visible_text)
        self.assertIn("Pick 1 or 2 locations.", parsed_q.visible_text)
        self.assertIn("mg-pin-review-prompt", testids_q)
        self.assertIn("mg-not-visible", testids_q)
        self.assertIn("mg-skip", testids_q)
        self.assertIn("mg-back", testids_q)
        self.assertIn("mg-answer", testids_q)
        for slot in range(8):
            self.assertIn(f"mg-review-pin-{slot}", testids_q)
            self.assertIn(f"mg-review-choice-{slot}", testids_q)

        # Photo wrap sets data-needs-pin="0" and data-pin-review="1"; Submit starts disabled; hidden review-pick has data-max-picks="2"
        photo_wrap = next(attrs for _t, attrs in parsed_q.elements if attrs.get("data-mg") == "photo-wrap")
        self.assertEqual(photo_wrap.get("data-needs-pin"), "0")
        self.assertEqual(photo_wrap.get("data-pin-review"), "1")
        submit_attrs = next(attrs for t, attrs in parsed_q.elements if t == "button" and attrs.get("data-testid") == "mg-answer")
        self.assertIn("disabled", submit_attrs)
        review_pick_inputs = [attrs for t, attrs in parsed_q.elements if t == "input" and attrs.get("data-mg") == "review-pick"]
        self.assertEqual(len(review_pick_inputs), 1)
        self.assertEqual(review_pick_inputs[0].get("data-max-picks"), "2")
        self.assertIsNone(PROSE_DASH_RE.search(parsed_q.visible_text))

        pending = MorphGameAnswer.objects.filter(player=self.player, choice="").latest("pk")
        self.assertEqual(pending.shown["mode"], "pin_review")
        self.assertEqual(len(pending.shown["review_pins"]), 8)

        # Invalid slot and >2 picks both return 400
        bad_res = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "pin_slot:9"},
        )
        self.assertEqual(bad_res.status_code, 400)
        too_many_res = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "pin_slot:0,1,2"},
        )
        self.assertEqual(too_many_res.status_code, 400)

        # Pick consensus slot when on M-1 (or slot 0 otherwise) -> 200 result card with 8 numbered pins & Back/Next footer
        cons_slots = [p["slot"] for p in pending.shown["review_pins"] if p["source"] == "consensus"]
        chosen_slot = cons_slots[0] if cons_slots else 0
        ok_res = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": f"pin_slot:{chosen_slot}"},
        )
        self.assertEqual(ok_res.status_code, 200)
        res_html = ok_res.json()["card"]
        parsed_r = _parse_html(res_html)
        testids_r = [attrs.get("data-testid", "") for _tag, attrs in parsed_r.elements]

        self.assertIn("mg-result", testids_r)
        self.assertIn("mg-back", testids_r)
        self.assertIn("mg-next", testids_r)
        self.assertIn("mg-result-summary", testids_r)
        self.assertIn(f"Location {chosen_slot + 1}", parsed_r.visible_text)
        for slot in range(8):
            self.assertIn(f"mg-result-review-pin-{slot}", testids_r)
        chosen_el = next(
            attrs for _t, attrs in parsed_r.elements
            if attrs.get("data-testid") == f"mg-result-review-pin-{chosen_slot}"
        )
        self.assertIn("is-selected", chosen_el.get("class", ""))
        self.assertIsNone(PROSE_DASH_RE.search(parsed_r.visible_text))

        # Test explicit verified single hit, 2-pick partial hit (1 hit + 1 miss), and verified miss on M-1
        MorphGameAnswer.objects.filter(player=self.other).delete()
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.10):
            row_hit = morph_game.next_question(self.other, submode="locate", region="thorax", group="species:M-1")
        self.assertTrue(row_hit.pin_check)
        self.assertEqual(row_hit.shown["mode"], "pin_review")
        hit_slot = next(p["slot"] for p in row_hit.shown["review_pins"] if p["source"] == "consensus")
        ans_hit, _ = morph_game.answer(self.other, row_hit.pk, f"pin_slot:{hit_slot}")
        self.assertTrue(ans_hit.pin_hit)
        self.assertTrue(ans_hit.right)
        self.assertEqual(ans_hit.points, 3.5)  # large pronotum verified check = 3.5

        u_partial = User.objects.create_user("rev_partial_user", password="pw")
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.10):
            row_partial = morph_game.next_question(u_partial, submode="locate", region="thorax", group="species:M-1")
        p_hit_slot = next(p["slot"] for p in row_partial.shown["review_pins"] if p["source"] == "consensus")
        p_miss_slot = next(
            p["slot"] for p in row_partial.shown["review_pins"]
            if not rules.pin_within_radius(p["x"], p["y"], 0.50, 0.40, "pronotum", "thorax")
        )
        ans_partial, _ = morph_game.answer(u_partial, row_partial.pk, f"pin_slot:{p_hit_slot},{p_miss_slot}")
        self.assertTrue(ans_partial.pin_hit)
        self.assertTrue(ans_partial.right)
        self.assertEqual(ans_partial.points, 1.75)  # 50% of 3.5 large pronotum check
        self.assertEqual(ans_partial.shown["chosen_slots"], sorted([p_hit_slot, p_miss_slot]))
        self.assertEqual(ans_partial.shown["chosen_source"], "multi")
        partial_ctx = morph_game.look(ans_partial)
        self.assertEqual(partial_ctx["verdict"], "partly")
        self.assertEqual(partial_ctx["verdict_text"], "Partly correct \u00b7 1 of 2 locations matched")
        self.assertAlmostEqual(partial_ctx["agreement_score"], 0.6667, places=3)
        self.assertIn("hsl(142,", partial_ctx["verdict_color"])
        from beetlesgallery.beetles_app import morph_game_views as mgv
        partial_cel = mgv._morph_celebrate(ans_partial, ans_partial.points)
        self.assertIsNotNone(partial_cel)
        self.assertIn(partial_cel["kind"], ("partial", "pop"))
        self.assertNotEqual(partial_cel["kind"], "validated")
        self.assertEqual(mgv._morph_celebrate(ans_partial, 20.0)["kind"], "partial")
        s_lo, s_hi = sorted([p_hit_slot, p_miss_slot])
        self.assertEqual(partial_ctx["picked_label"], f"Locations {s_lo + 1} and {s_hi + 1}")
        rf = RequestFactory()
        req = rf.get("/game/morphology/")
        req.user = u_partial
        partial_html = render_to_string("beetles/includes/morph_game_result.html", partial_ctx, req)
        parsed_partial = _parse_html(partial_html)
        hit_pin_cls = next(
            attrs.get("class", "") for _t, attrs in parsed_partial.elements
            if attrs.get("data-testid") == f"mg-result-review-pin-{p_hit_slot}"
        )
        miss_pin_cls = next(
            attrs.get("class", "") for _t, attrs in parsed_partial.elements
            if attrs.get("data-testid") == f"mg-result-review-pin-{p_miss_slot}"
        )
        self.assertIn("is-hit", hit_pin_cls)
        self.assertIn("is-miss", miss_pin_cls)
        self.assertIn("Your picks", parsed_partial.visible_text)

        u_miss = User.objects.create_user("rev_miss_user", password="pw")
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.10):
            row_miss = morph_game.next_question(u_miss, submode="locate", region="thorax", group="species:M-1")
        self.assertTrue(row_miss.pin_check)
        self.assertEqual(row_miss.shown["mode"], "pin_review")
        miss_slot = next(
            p["slot"] for p in row_miss.shown["review_pins"]
            if not rules.pin_within_radius(p["x"], p["y"], 0.50, 0.40, "pronotum", "thorax")
        )
        ans_miss, _ = morph_game.answer(u_miss, row_miss.pk, f"pin_slot:{miss_slot}")
        self.assertFalse(ans_miss.pin_hit)
        self.assertFalse(ans_miss.right)
        self.assertEqual(ans_miss.points, 0.0)
        miss_ctx = morph_game.look(ans_miss)
        self.assertEqual(miss_ctx["verdict"], "wrong")
        self.assertEqual(miss_ctx["verdict_text"], "Not quite \u00b7 Another location was closer")

    def test_morph_result_unpaid_and_held_copy_uses_friendly_wording(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        row = MorphGameAnswer.objects.create(
            player=self.player,
            question="unpaid-held-copy",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(beetle.id),
            pin_x=0.5,
            pin_y=0.4,
            choice=MorphGameAnswer.Choice.MISMATCH,
            picked="none",
            paid=False,
            flag=MorphGameAnswer.Flag.HELD,
            right=None,
            points=0.0,
            points_first=0.0,
            shown={
                "format": MorphGameAnswer.Format.CHECK_PHOTO,
                "mode": "pin",
                "species_id": "M-1",
                "species_name": data["M-1"]["taxon"].scientific_name,
                "beetle_id": str(beetle.id),
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "body_region": "thorax",
            },
        )
        rf = RequestFactory()
        req = rf.get("/game/morphology/")
        req.user = self.player
        html = render_to_string("beetles/includes/morph_game_result.html", morph_game.look(row), req)
        parsed = _parse_html(html)
        self.assertNotIn('data-testid="mg-unpaid"', html)
        self.assertIn('data-testid="mg-held"', html)
        self.assertNotIn(
            "Your answer is saved. You will receive points once it is reviewed or when other players agree with your choice.",
            parsed.visible_text,
        )
        self.assertNotIn('data-testid="mg-points"', html)
        self.assertIn(
            "Your report is saved and will be shared with curators once confirmed by review or other players.",
            parsed.visible_text,
        )
        self.assertNotIn("too many of your latest", html)
        self.assertNotIn("earns nothing just now", html)
        self.assertIsNone(PROSE_DASH_RE.search(parsed.visible_text))

    def test_two_pick_unsettled_pin_review_evaluates_both_chosen_slots(self):
        from beetlesgallery.beetles_app import morph_game_scores as morph_scores

        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        row = MorphGameAnswer.objects.create(
            player=self.player,
            question="two-pick-peer-agr",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            beetle_id=str(beetle.id),
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin_slot:0,1",
            pin_x=0.10,
            pin_y=0.10,
            paid=True,
            shown={
                "mode": "pin_review",
                "chosen_slot": 0,
                "chosen_slots": [0, 1],
                "review_pins": [
                    {"slot": 0, "x": 0.10, "y": 0.10},
                    {"slot": 1, "x": 0.85, "y": 0.85},
                ],
                "beetle_id": str(beetle.id),
                "body_part": "pronotum",
                "body_region": "thorax",
            },
        )
        # Peer matches slot 1 (0.85, 0.85) and misses slot 0 (0.10, 0.10) -> balanced 0.5 / 0.5 (not 0.0 / 1.0)
        peer_map = {(str(beetle.id), "pronotum"): [(self.other.id, "pin", 0.85, 0.85, True, 0.9)]}
        agree, disagree = morph_scores.peer_agreement_for_row(row, peer_map=peer_map, for_points=False)
        self.assertGreater(agree, 0.0)
        self.assertAlmostEqual(agree, disagree, places=4)


class FactCheckFriendlyUnpaidCopyTests(ReadingCase):
    """Verify updated friendly pending-points & held copy in Fact Check and zero stale occurrences across templates."""

    def test_fact_result_unpaid_and_held_copy_uses_friendly_wording(self):
        for right in (True, False, False, False, False):
            self.check(self.anna, right)
        row = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        from beetlesgallery.beetles_app import fact_game

        ans, _ = fact_game.answer(self.anna, row.pk, "no", "Abies alba")
        self.assertFalse(ans.paid)
        self.assertEqual(ans.flag, FactGameAnswer.Flag.HELD)

        rf = RequestFactory()
        req = rf.get("/game/source/")
        req.user = self.anna
        html = render_to_string("beetles/includes/fact_game_result.html", fact_game.look(ans), req)
        parsed = _parse_html(html)

        self.assertIn('data-testid="fg-unpaid"', html)
        self.assertIn('data-testid="fg-held"', html)
        self.assertIn(
            "Your answer is saved. You will receive points once it is reviewed or when other players agree with your choice.",
            parsed.visible_text,
        )
        self.assertIn(
            "Your answer is saved and will be shared with editors once confirmed by review or other players.",
            parsed.visible_text,
        )
        self.assertNotIn("too many of your latest", html)
        self.assertNotIn("earns nothing just now", html)
        self.assertIsNone(PROSE_DASH_RE.search(parsed.visible_text))

    def test_no_template_contains_old_punitive_unpaid_copy(self):
        for path in sorted(TEMPLATES_DIR.rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(template=path.name):
                self.assertNotIn("too many of your latest", text)
                self.assertNotIn("earns nothing just now", text)


class PinReviewJsRuntimeTests(SimpleTestCase):
    """Node.js runtime tests verifying MorphGameCard pin_review selection, keyboard shortcuts, and Back button."""

    def test_morph_game_card_pin_review_bidirectional_sync_and_back_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")

        mg_js_path = str((STATIC_JS / "morph_game.js").resolve())
        harness = r"""
const fs = require("fs");
const vm = require("vm");

function makeEl(tag, attrs = {}, parent = null) {
  const listeners = {};
  const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
  const el = {
    tagName: tag.toUpperCase(),
    attrs: { ...attrs },
    children: [],
    parentNode: parent,
    parentElement: parent,
    type: attrs.type || "",
    name: attrs.name || "",
    value: attrs.value || "",
    disabled: "disabled" in attrs,
    hidden: "hidden" in attrs,
    textContent: attrs.text || "",
    scrollTop: 0,
    style: { setProperty() {}, removeProperty() {} },
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      toggle(c, force) {
        if (force === undefined) { if (classes.has(c)) classes.delete(c); else classes.add(c); return classes.has(c); }
        if (force) classes.add(c); else classes.delete(c);
        return classes.has(c);
      },
      contains(c) { return classes.has(c); },
    },
    getAttribute(k) { return k in el.attrs ? String(el.attrs[k]) : null; },
    setAttribute(k, v) { el.attrs[k] = String(v); },
    removeAttribute(k) { delete el.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    dispatchEvent(ev) {
      ev.target = ev.target || el;
      let cur = el;
      while (cur) {
        (cur._listeners[ev.type] || []).forEach((fn) => fn(ev));
        if (!ev.bubbles) break;
        cur = cur.parentNode;
      }
      return !ev.defaultPrevented;
    },
    click() {
      const ev = {
        type: "click",
        bubbles: true,
        target: el,
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() {},
      };
      el.dispatchEvent(ev);
      return ev;
    },
    focus() {},
    matches(sel) {
      return sel.split(",").map((s) => s.trim()).some((part) => {
        if (part.startsWith(".")) return classes.has(part.slice(1));
        if (part === "form[data-mg='answer']") return el.tagName === "FORM" && el.getAttribute("data-mg") === "answer";
        if (part === "form[data-mg='next']") return el.tagName === "FORM" && el.getAttribute("data-mg") === "next";
        if (part === "input[data-mg='review-pick']") return el.tagName === "INPUT" && el.getAttribute("data-mg") === "review-pick";
        if (part === "[data-mg='review-pin']") return el.getAttribute("data-mg") === "review-pin";
        if (part === "[data-mg='review-choice']") return el.getAttribute("data-mg") === "review-choice";
        if (part === "[data-mg='photo-wrap']") return el.getAttribute("data-mg") === "photo-wrap";
        if (part === "[data-mg='back']") return el.getAttribute("data-mg") === "back";
        if (part === "[data-testid='mg-answer']") return el.getAttribute("data-testid") === "mg-answer";
        if (part === "[data-testid='mg-back']") return el.getAttribute("data-testid") === "mg-back";
        if (part === "[data-testid='mg-next']") return el.getAttribute("data-testid") === "mg-next";
        if (part === "[data-testid='mg-result']") return el.getAttribute("data-testid") === "mg-result";
        if (part === "[data-testid='mg-nothing-left']") return el.getAttribute("data-testid") === "mg-nothing-left";
        if (part === "[data-mg='pin-x']") return el.getAttribute("data-mg") === "pin-x";
        if (part === "[data-mg='pin-y']") return el.getAttribute("data-mg") === "pin-y";
        if (part === "input[type='radio'][name='pick']") return el.tagName === "INPUT" && el.type === "radio" && el.name === "pick";
        return false;
      });
    },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      (function walk(node) {
        node.children.forEach((child) => {
          if (child.matches(sel)) out.push(child);
          walk(child);
        });
      })(el);
      return out;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    appendChild(child) {
      child.parentNode = el;
      child.parentElement = el;
      el.children.push(child);
      return child;
    },
    remove() {
      if (el.parentNode) {
        el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
        el.parentNode = null;
      }
    },
    _listeners: listeners,
  };
  return el;
}

function buildPinReviewQuestion(parent, count = 8, maxPicks = 2) {
  parent.children = [];
  const form = makeEl("form", { class: "mg-card", action: "/game/morphology/answer/", "data-mg": "answer", "data-format": "check_photo" }, parent);
  parent.appendChild(form);
  const pickInput = makeEl("input", { type: "hidden", name: "pick", value: "", "data-mg": "review-pick", "data-max-picks": String(maxPicks) }, form);
  form.appendChild(pickInput);
  const wrap = makeEl("div", { "data-mg": "photo-wrap", "data-needs-pin": "0", "data-pin-review": "1" }, form);
  form.appendChild(wrap);
  const photoPins = [];
  const sideBtns = [];
  for (let i = 0; i < count; i += 1) {
    const pp = makeEl("button", { type: "button", class: "mg-review-pin", "data-mg": "review-pin", "data-slot": String(i), "aria-pressed": "false" }, wrap);
    wrap.appendChild(pp);
    photoPins.push(pp);
    const sb = makeEl("button", { type: "button", class: "mg-review-choice", "data-mg": "review-choice", "data-slot": String(i), "aria-pressed": "false" }, form);
    form.appendChild(sb);
    sideBtns.push(sb);
  }
  const backBtn = makeEl("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, form);
  const submitBtn = makeEl("button", { type: "submit", "data-testid": "mg-answer", disabled: "" }, form);
  form.appendChild(backBtn);
  form.appendChild(submitBtn);
  return { form, pickInput, photoPins, sideBtns, backBtn, submitBtn };
}

function buildResultDom(parent, rowId) {
  parent.children = [];
  const card = makeEl("div", { class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": String(rowId) }, parent);
  parent.appendChild(card);
  const backBtn = makeEl("button", { type: "button", "data-mg": "back", "data-testid": "mg-back", "aria-disabled": "true" }, card);
  const nextBtn = makeEl("button", { type: "submit", "data-testid": "mg-next" }, card);
  card.appendChild(backBtn);
  card.appendChild(nextBtn);
  return { card, backBtn, nextBtn };
}

class FakeFormData {
  constructor(form) {
    this.map = new Map();
    if (form) {
      const rp = form.querySelector("input[data-mg='review-pick']");
      if (rp) this.map.set("pick", rp.value);
    }
  }
  set(k, v) { this.map.set(k, String(v)); }
  get(k) { return this.map.get(k); }
}

let nowMs = 10000;
const fetchCalls = [];
let nextRowId = 201;
const hostEl = makeEl("div", { id: "mixed-extra" });
const cardEl = makeEl("div", { id: "mixed-extra-inner" }, hostEl);
hostEl.appendChild(cardEl);
const prevDialog = makeEl("dialog", { id: "mg-previous-dialog" });
prevDialog.open = false;
prevDialog.showModal = () => { prevDialog.open = true; };
prevDialog.close = () => { prevDialog.open = false; };
const prevBody = makeEl("div", { id: "mg-previous-body" }, prevDialog);
prevDialog.appendChild(prevBody);

let lastDom = null;
Object.defineProperty(cardEl, "innerHTML", {
  set(html) {
    this._html = html;
    if (html === "__Q__") lastDom = buildPinReviewQuestion(cardEl);
    else if (html && html.startsWith("__R:")) lastDom = buildResultDom(cardEl, html.slice(4));
    else cardEl.children = [];
  },
  get() { return this._html || ""; },
});

const sandbox = {
  console,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Map,
  URL,
  Date: { now: () => nowMs },
  setTimeout: () => 1,
  clearTimeout: () => {},
  FormData: FakeFormData,
  Event: class FakeEvent { constructor(type, opts) { this.type = type; this.bubbles = Boolean(opts && opts.bubbles); } },
  location: { href: "http://localhost/game/morphology/", origin: "http://localhost", pathname: "/game/morphology/" },
  fetch(url, opts) {
    const fd = opts.body;
    fetchCalls.push({ url, pick: fd.get("pick") });
    const rid = nextRowId++;
    return Promise.resolve({
      ok: true,
      json: () => Promise.resolve({ ok: true, card: "__R:" + rid }),
    });
  },
  document: {
    body: { classList: { toggle() {} } },
    getElementById(id) {
      if (id === "mg-previous-dialog") return prevDialog;
      if (id === "mg-previous-body") return prevBody;
      return null;
    },
    querySelector() { return null; },
  },
  window: null,
};
sandbox.window = sandbox;

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const host = sandbox.window.MorphGameCard.createHost({
  hostEl,
  cardEl,
  isActive: () => true,
});

(async () => {
  host.mountHtml("__Q__");
  nowMs += 1000;
  let q = lastDom;
  const initiallyDisabled = q.submitBtn.disabled;

  // Click photo pin 2 -> syncs both photo pin 2 and sidebar choice 2, sets pin_slot:2, enables Submit, 0 fetches
  q.photoPins[2].click();
  const afterPhotoPinClick = {
    pickVal: q.pickInput.value,
    photoSelected: q.photoPins[2].classList.contains("is-selected"),
    sideSelected: q.sideBtns[2].classList.contains("is-selected"),
    sideAria: q.sideBtns[2].getAttribute("aria-pressed"),
    submitDisabled: q.submitBtn.disabled,
    fetchCount: fetchCalls.length,
  };

  // Press digit 1 -> adds slot 0 (up to 2 picks), disables remaining 6 pins/buttons without auto-submitting
  host.handleKeydown({ key: "1", target: hostEl, repeat: false, preventDefault() {} });
  const afterDigit1 = {
    pickVal: q.pickInput.value,
    photo0Selected: q.photoPins[0].classList.contains("is-selected"),
    photo2Selected: q.photoPins[2].classList.contains("is-selected"),
    side0Selected: q.sideBtns[0].classList.contains("is-selected"),
    photo5Disabled: q.photoPins[5].classList.contains("is-disabled") && q.photoPins[5].getAttribute("aria-disabled") === "true",
    side5Disabled: q.sideBtns[5].classList.contains("is-disabled") && q.sideBtns[5].getAttribute("aria-disabled") === "true",
    fetchCount: fetchCalls.length,
  };

  // Clicking a 3rd pin (slot 5) while at max 2 is ignored; clicking selected slot 2 toggles it off and re-enables slot 5
  q.photoPins[5].click();
  const afterBlockedThird = q.pickInput.value;
  q.photoPins[2].click();
  const afterUntickTwo = {
    pickVal: q.pickInput.value,
    photo2Selected: q.photoPins[2].classList.contains("is-selected"),
    photo5Disabled: q.photoPins[5].classList.contains("is-disabled"),
  };

  // Add slot 7 via digit 8 and press Enter while focus is on sidebar choice button -> submits pin_slot:0,7
  host.handleKeydown({ key: "8", target: hostEl, repeat: false, preventDefault() {} });
  host.handleKeydown({ key: "Enter", target: q.sideBtns[0], repeat: false, preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  const afterEnterSubmit = {
    fetchCount: fetchCalls.length,
    firstPick: fetchCalls[0] && fetchCalls[0].pick,
    result1BackDisabled: lastDom.backBtn.getAttribute("aria-disabled"),
  };

  // Mount Question 2 -> Back enabled; submit pin_slot:3 -> Result 2 Back opens Result 1
  host.mountHtml("__Q__");
  nowMs += 1000;
  q = lastDom;
  const q2BackDisabled = q.backBtn.getAttribute("aria-disabled");
  q.sideBtns[3].click();
  q.form.dispatchEvent({ type: "submit", bubbles: true, target: q.form, preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  const result2BackDisabled = lastDom.backBtn.getAttribute("aria-disabled");
  lastDom.backBtn.click();
  const prevOpenedResult1 = prevDialog.open && prevBody.innerHTML === "__R:201";

  console.log(JSON.stringify({
    initiallyDisabled,
    afterPhotoPinClick,
    afterDigit1,
    afterBlockedThird,
    afterUntickTwo,
    afterEnterSubmit,
    q2BackDisabled,
    result2BackDisabled,
    prevOpenedResult1,
  }));
})();
"""
        proc = subprocess.run(
            [node, "-e", harness, mg_js_path],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)
        self.assertTrue(res["initiallyDisabled"])
        self.assertEqual(res["afterPhotoPinClick"]["pickVal"], "pin_slot:2")
        self.assertTrue(res["afterPhotoPinClick"]["photoSelected"])
        self.assertTrue(res["afterPhotoPinClick"]["sideSelected"])
        self.assertEqual(res["afterPhotoPinClick"]["sideAria"], "true")
        self.assertFalse(res["afterPhotoPinClick"]["submitDisabled"])
        self.assertEqual(res["afterPhotoPinClick"]["fetchCount"], 0)

        self.assertEqual(res["afterDigit1"]["pickVal"], "pin_slot:0,2")
        self.assertTrue(res["afterDigit1"]["photo0Selected"])
        self.assertTrue(res["afterDigit1"]["photo2Selected"])
        self.assertTrue(res["afterDigit1"]["side0Selected"])
        self.assertTrue(res["afterDigit1"]["photo5Disabled"])
        self.assertTrue(res["afterDigit1"]["side5Disabled"])
        self.assertEqual(res["afterDigit1"]["fetchCount"], 0)

        self.assertEqual(res["afterBlockedThird"], "pin_slot:0,2")
        self.assertEqual(res["afterUntickTwo"]["pickVal"], "pin_slot:0")
        self.assertFalse(res["afterUntickTwo"]["photo2Selected"])
        self.assertFalse(res["afterUntickTwo"]["photo5Disabled"])

        self.assertEqual(res["afterEnterSubmit"]["fetchCount"], 1)
        self.assertEqual(res["afterEnterSubmit"]["firstPick"], "pin_slot:0,7")
        self.assertEqual(res["afterEnterSubmit"]["result1BackDisabled"], "true")
        self.assertEqual(res["q2BackDisabled"], "false")
        self.assertEqual(res["result2BackDisabled"], "false")
        self.assertTrue(res["prevOpenedResult1"])
