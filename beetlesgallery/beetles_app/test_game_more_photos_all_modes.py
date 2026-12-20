"""
Comprehensive backend, security, and Node.js runtime tests for mode-agnostic
"More photos of each beetle" (game_levels.SPECIMEN_PHOTOS) support across:
- Aspect (standalone orient_game + embedded Aspect in All modes game_play.html)
- Morphology Map (pin, pin_review, mcq; standalone + All modes)
- Morphology Picker (match_beetle; standalone + All modes)
- Classic grid modes (odd, select) via bulk specimen lookup
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    game,
    game_answer_review,
    game_crops,
    game_levels,
    game_views,
    morph_game,
    orient_game,
)
from beetlesgallery.beetles_app.models import (
    GameAnswer,
    GamePreference,
    GameReport,
    GameRound,
    MorphGameAnswer,
    OrientGameAnswer,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_JS = REPO_ROOT / "static" / "js"
TEMPLATES = REPO_ROOT / "templates" / "beetles"
PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


def _make_user(username):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="test-password-123",
    )


def _grant_perks(user, *perks):
    pref, _ = GamePreference.objects.get_or_create(player=user)
    merged = list(dict.fromkeys([*(pref.granted_perks or []), *perks]))
    pref.granted_perks = merged
    pref.save(update_fields=["granted_perks"])
    return pref


def _close_response(resp):
    stream = getattr(resp, "file_to_stream", None)
    if stream is not None:
        stream.close()


class _SpecimenMediaMixin:
    def _make_real_image(self, filename, color=(110, 90, 70)):
        img_dir = Path(self.media_root) / "tests"
        img_dir.mkdir(parents=True, exist_ok=True)
        path = img_dir / filename
        Image.new("RGB", (200, 200), color=color).save(path, format="PNG")
        return make_image(
            image_file=f"tests/{filename}",
            image_width=200,
            image_height=200,
        )

    def _make_specimen_set(self, specimen_id, taxon, aspects=("dorsal", "lateral", "ventral"), prefix="sp"):
        rois = []
        for idx, asp in enumerate(aspects):
            asset = self._make_real_image(
                f"{prefix}_{specimen_id}_{idx}.png",
                color=(80 + idx * 30, 90 + idx * 15, 70),
            )
            roi = make_beetle(
                image=asset,
                taxon=taxon,
                bbox="validated",
                depicts_specimen=specimen_id,
                aspect=asp,
            )
            rois.append(roi)
        return rois


class SpecimenPhotoHelpersTests(_SpecimenMediaMixin, PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.player = _make_user("bulk_helper_player")
        self.taxon = make_taxon(
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            scientific_name="Xyleborus affinis",
        )
        self.other_taxon = make_taxon(
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Ambrosiodmus",
            species="tachygraphus",
            scientific_name="Ambrosiodmus tachygraphus",
        )

    def test_specimen_photos_bulk_matches_single_helper_and_filters_properly(self):
        dorsal, lateral, ventral = self._make_specimen_set("UF-BULK-1", self.taxon, prefix="b1")
        # Multi-beetle image with same specimen id must never be returned
        crowded_asset = self._make_real_image("crowded.png")
        make_beetle(image=crowded_asset, taxon=self.taxon, bbox="validated", depicts_specimen="UF-BULK-1", aspect="frontal")
        make_beetle(image=crowded_asset, taxon=self.taxon, bbox="validated", depicts_specimen="UF-OTHER", aspect="dorsal")
        # Label photo with same specimen id must never be returned
        label_asset = self._make_real_image("label.png")
        make_beetle(image=label_asset, taxon=self.taxon, bbox="validated", depicts_specimen="UF-BULK-1", aspect="label")
        # Solo specimen without siblings
        solo = self._make_specimen_set("UF-SOLO", self.other_taxon, aspects=("dorsal",), prefix="b2")[0]

        bulk = game.specimen_photos_bulk([dorsal, solo, None])
        self.assertEqual(bulk[dorsal.id], game.specimen_photos(dorsal))
        self.assertEqual([r.id for r in bulk[dorsal.id]], [lateral.id, ventral.id])
        self.assertEqual(bulk[solo.id], [])

    def test_parse_photo_index_rejects_bad_inputs(self):
        self.assertEqual(game.parse_photo_index(None), 0)
        self.assertEqual(game.parse_photo_index(""), 0)
        self.assertEqual(game.parse_photo_index("0"), 0)
        self.assertEqual(game.parse_photo_index(0), 0)
        self.assertEqual(game.parse_photo_index("2"), 2)
        self.assertEqual(game.parse_photo_index(3), 3)
        for bad in (-1, "-1", "abc", "1.5", True, False, "1234567", [1], {"a": 1}):
            with self.subTest(bad=bad):
                self.assertIsNone(game.parse_photo_index(bad))

    def test_classic_grid_mode_populates_specimen_photos_when_unlocked(self):
        dorsal, lateral = self._make_specimen_set("UF-GRID-1", self.taxon, aspects=("dorsal", "lateral"), prefix="gr1")
        solo1 = self._make_specimen_set("UF-GRID-2", self.taxon, aspects=("dorsal",), prefix="gr2")[0]
        solo2 = self._make_specimen_set("UF-GRID-3", self.taxon, aspects=("dorsal",), prefix="gr3")[0]
        odd = self._make_specimen_set("UF-GRID-4", self.other_taxon, aspects=("dorsal",), prefix="gr4")[0]
        tiles = [str(dorsal.id), str(solo1.id), str(solo2.id), str(odd.id)]
        rnd = GameRound.objects.create(
            player=self.player,
            mode="odd",
            items=[{"a": str(dorsal.id), "b": None, "tiles": tiles, "odd": 3, "rank": "genus", "check": True}],
        )
        # Locked player sees count only, never photo URLs
        locked_payload = game_views._item_payload(rnd, 0)
        self.assertEqual(locked_payload["images"][0]["more"], 1)
        self.assertNotIn("photos", locked_payload["images"][0])
        self.assertEqual(locked_payload["more_level"], game_levels.perk_level(game_levels.SPECIMEN_PHOTOS))

        # Unlocked player receives the extra specimen photos on the grid tile
        _grant_perks(self.player, game_levels.SPECIMEN_PHOTOS)
        unlocked_payload = game_views._item_payload(rnd, 0)
        self.assertEqual(unlocked_payload["images"][0]["more"], 1)
        self.assertEqual([p["aspect"] for p in unlocked_payload["images"][0]["photos"]], ["lateral"])
        self.assertNotIn("photos", unlocked_payload["images"][1])

        # Grid review (Back) also attaches extra specimen photos for unlocked players
        ans = GameAnswer.objects.create(
            round=rnd,
            index=0,
            player=self.player,
            mode="odd",
            roi=dorsal,
            tiles=tiles,
            picks=[3],
            grid_rank="genus",
            grid_group={"subfamily": "Scolytinae", "tribe": "Xyleborini", "genus": "Xyleborus"},
        )
        rev = game_answer_review.review(ans, rnd.items[0])
        self.assertEqual([p["aspect"] for p in rev["images"][0]["photos"]], ["lateral"])
        self.assertNotIn("photos", rev["images"][1])


class OrientMorePhotosTests(_SpecimenMediaMixin, PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.player = _make_user("orient_more_player")
        self.other_user = _make_user("orient_other_player")
        self.taxon = make_taxon(
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="ferrugineus",
            scientific_name="Xyleborus ferrugineus",
        )
        self.primary, self.extra_lat, self.extra_ven = self._make_specimen_set(
            "UF-OR-1",
            self.taxon,
            aspects=("dorsal", "lateral", "ventral"),
            prefix="or",
        )
        self.row = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=self.primary,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal",
        )

    def test_locked_player_gets_no_extra_photos_and_403_on_crop_and_report(self):
        # Question payload stays strictly unchanged (no extra_photos key)
        q = orient_game.question(self.row)
        self.assertEqual(set(q.keys()), {"id", "crop_small", "crop_large", "aspect_ratio", "choices"})

        self.client.force_login(self.player)
        page = self.client.get(reverse("orient_game"))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertNotIn("data-og-more-photos", html)
        self.assertNotIn("?photo=1", html)

        # Primary crop works (200), extra crop blocked (403)
        ok_primary = self.client.get(reverse("orient_game_crop", args=[self.row.pk, "small"]))
        self.assertEqual(ok_primary.status_code, 200)
        _close_response(ok_primary)

        denied = self.client.get(reverse("orient_game_crop", args=[self.row.pk, "small"]) + "?photo=1")
        self.assertEqual(denied.status_code, 403)

        # Reporting photo=1 while locked returns 403 and creates zero reports
        rep = self.client.post(
            reverse("orient_game_report_image"),
            {"id": str(self.row.pk), "reason": "bad_image", "photo": "1"},
        )
        self.assertEqual(rep.status_code, 403)
        self.assertEqual(GameReport.objects.count(), 0)

    def test_unlocked_player_gets_zero_leakage_gallery_owner_scoped_crops_and_extra_flagging(self):
        _grant_perks(self.player, game_levels.SPECIMEN_PHOTOS)
        _grant_perks(self.other_user, game_levels.SPECIMEN_PHOTOS)

        # Question payload includes 2 extra photos with zero ROI UUID / species / aspect leakage
        q = orient_game.question(self.row)
        self.assertIn("extra_photos", q)
        self.assertEqual(len(q["extra_photos"]), 2)
        self.assertEqual([ep["photo"] for ep in q["extra_photos"]], [1, 2])
        self.assertIn("photo=1", q["extra_photos"][0]["small"])
        self.assertIn("photo=2", q["extra_photos"][1]["large"])
        q_dump = json.dumps(q)
        for secret in (
            str(self.primary.id),
            str(self.extra_lat.id),
            str(self.extra_ven.id),
            "Xyleborus",
            "ferrugineus",
            "UF-OR-1",
        ):
            self.assertNotIn(secret, q_dump)
        for ep in q["extra_photos"]:
            self.assertNotIn("aspect", ep)

        # Standalone page renders More photos chip (+2) and lightbox gallery controls
        self.client.force_login(self.player)
        page = self.client.get(reverse("orient_game"))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertIn("data-og-more-photos", html)
        self.assertIn('data-testid="more-photos"', html)
        self.assertIn("+2", html)
        self.assertIn('id="og-lightbox-count"', html)
        self.assertIn('id="og-lb-prev"', html)
        self.assertIn('id="og-lb-next"', html)
        self.assertIn('id="og-lb-flag"', html)
        self.assertIn('id="og-lb-light-toggle"', html)
        for secret in (str(self.extra_lat.id), str(self.extra_ven.id), "Xyleborus", "ferrugineus"):
            self.assertNotIn(secret, html)

        # Extra crop URLs serve real cropped image bytes to owner
        for ep in q["extra_photos"]:
            resp = self.client.get(ep["small"])
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp["Content-Type"].startswith("image/"))
            _close_response(resp)

        # Out-of-range and malformed ?photo values return 404
        for bad in ("3", "abc", "-1"):
            self.assertEqual(
                self.client.get(reverse("orient_game_crop", args=[self.row.pk, "small"]) + f"?photo={bad}").status_code,
                404,
            )

        # Cross-user isolation: another user (even unlocked) gets 404
        self.client.force_login(self.other_user)
        self.assertEqual(
            self.client.get(reverse("orient_game_crop", args=[self.row.pk, "small"]) + "?photo=1").status_code,
            404,
        )

        # Flagging extra photo=1 reports exact extra ROI without skipping the active question!
        self.client.force_login(self.player)
        rep = self.client.post(
            reverse("orient_game_report_image"),
            {"id": str(self.row.pk), "reason": "bad_image", "note": "Blurry side shot", "photo": "1"},
        )
        self.assertEqual(rep.status_code, 200)
        rep_body = rep.json()
        self.assertTrue(rep_body["ok"])
        self.assertFalse(rep_body["advanced"])
        self.assertEqual(rep_body["photo"], 1)
        self.assertTrue(
            GameReport.objects.filter(
                roi_id=self.extra_lat.id,
                reporter=self.player,
                reason=GameReport.Reason.BAD_IMAGE,
            ).exists()
        )
        self.assertFalse(GameReport.objects.filter(roi_id=self.primary.id).exists())
        self.row.refresh_from_db()
        self.assertEqual(self.row.choice, "")

        # Result phase ALSO carries extra_photos and renders More photos chip
        ans = self.client.post(
            reverse("orient_game_answer"),
            json.dumps({"id": self.row.pk, "choice": "dorsal", "seconds": 4}),
            content_type="application/json",
        )
        self.assertEqual(ans.status_code, 200)
        ans_body = ans.json()
        self.assertEqual(len(ans_body["result"]["extra_photos"]), 2)
        self.assertIn("data-og-more-photos", ans_body["card"])


class MorphMorePhotosTests(_SpecimenMediaMixin, PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.player = _make_user("morph_more_player")
        self.other_user = _make_user("morph_other_player")
        self.taxon_a = make_taxon(
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="dispar",
            scientific_name="Xyleborus dispar",
        )
        self.taxon_b = make_taxon(
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Ambrosiodmus",
            species="rubricollis",
            scientific_name="Ambrosiodmus rubricollis",
        )
        self.map_primary, self.map_extra_1, self.map_extra_2 = self._make_specimen_set(
            "UF-MP-1",
            self.taxon_a,
            aspects=("dorsal", "lateral", "ventral"),
            prefix="mp",
        )
        self.solo_roi = self._make_specimen_set(
            "UF-MP-SOLO",
            self.taxon_b,
            aspects=("dorsal",),
            prefix="mpsolo",
        )[0]

    def _make_map_row(self, mode="pin"):
        shown = {
            "format": MorphGameAnswer.Format.CHECK_PHOTO,
            "mode": mode,
            "species_id": str(self.taxon_a.id),
            "species_name": self.taxon_a.scientific_name,
            "beetle_id": str(self.map_primary.id),
            "crop_v": game_crops.crop_key(self.map_primary),
            "aspect": "dorsal",
            "photo_ar": 1.2,
            "body_part": "pronotum",
            "body_part_display": "pronotum",
            "body_region": "thorax",
            "character": "pronotum.surface",
            "character_label": "surface",
            "sex": "",
            "recorded_state": "asperate",
            "statement": "pronotum surface: asperate",
            "options": ["asperate", "smooth", "punctate"] if mode == "mcq" else [],
            "candidate_index": 0 if mode == "mcq" else None,
            "needs_pin": mode == "pin",
            "spotlight_pin": {"x": 0.5, "y": 0.5} if mode == "mcq" else None,
            "radius": 0.14,
        }
        if mode == "pin_review":
            shown["review_pins"] = [
                {"slot": 0, "label": "1", "x": 0.4, "y": 0.4, "source": "player"},
                {"slot": 1, "label": "2", "x": 0.7, "y": 0.6, "source": "random"},
            ]
        return MorphGameAnswer.objects.create(
            player=self.player,
            question=morph_game._question_key("check_photo", mode, self.map_primary.id),
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            subject=f"species:{self.taxon_a.id}",
            character="pronotum.surface",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(self.map_primary.id),
            shown=shown,
        )

    def _make_picker_row(self):
        shown = {
            "format": MorphGameAnswer.Format.MATCH_BEETLE,
            "species_id": str(self.taxon_a.id),
            "species_name": self.taxon_a.scientific_name,
            "body_part": "pronotum",
            "body_part_display": "pronotum",
            "body_region": "thorax",
            "character": "pronotum.surface",
            "character_label": "surface",
            "recorded_state": "asperate",
            "grid_step": 1,
            "target_slots": [0],
            "slots": [
                {
                    "slot": 0,
                    "beetle_id": str(self.map_primary.id),
                    "crop_v": game_crops.crop_key(self.map_primary),
                    "species_id": str(self.taxon_a.id),
                    "species_name": self.taxon_a.scientific_name,
                    "state": "asperate",
                    "aspect": "dorsal",
                    "photo_ar": 1.2,
                },
                {
                    "slot": 1,
                    "beetle_id": str(self.solo_roi.id),
                    "crop_v": game_crops.crop_key(self.solo_roi),
                    "species_id": str(self.taxon_b.id),
                    "species_name": self.taxon_b.scientific_name,
                    "state": "smooth",
                    "aspect": "dorsal",
                    "photo_ar": 1.2,
                },
            ],
        }
        return MorphGameAnswer.objects.create(
            player=self.player,
            question=morph_game._question_key("match_beetle", self.map_primary.id),
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SURE,
            subject=f"species:{self.taxon_a.id}",
            character="pronotum.surface",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(self.map_primary.id),
            shown=shown,
        )

    def test_locked_player_gets_no_extra_photos_and_403_in_morphology_map_and_picker(self):
        map_row = self._make_map_row("pin")
        picker_row = self._make_picker_row()

        q_map = morph_game.question(map_row)
        self.assertEqual(q_map["extra_photos"], [])
        self.assertEqual(q_map["extra_photos_by_slot"], {})

        q_picker = morph_game.question(picker_row)
        self.assertEqual(q_picker["extra_photos_by_slot"], {})
        self.assertTrue(all(p["extra_photos"] == [] for p in q_picker["photos"]))

        self.client.force_login(self.player)
        # Primary crop allowed (200), extra crop blocked (403)
        ok = self.client.get(reverse("morph_game_crop", args=[map_row.pk, 0, "small"]))
        self.assertEqual(ok.status_code, 200)
        _close_response(ok)
        self.assertEqual(
            self.client.get(reverse("morph_game_crop", args=[map_row.pk, 0, "small"]) + "?photo=1").status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("morph_game_crop", args=[picker_row.pk, 0, "small"]) + "?photo=1").status_code,
            403,
        )
        # Reporting photo=1 while locked returns 403
        rep = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(map_row.pk), "slot": "0", "photo": "1", "reason": "bad_image"},
        )
        self.assertEqual(rep.status_code, 403)
        self.assertEqual(GameReport.objects.count(), 0)

    def test_unlocked_player_in_morphology_map_and_picker_zero_leakage_and_flagging(self):
        _grant_perks(self.player, game_levels.SPECIMEN_PHOTOS, game_levels.MORPH_PAIR)
        _grant_perks(self.other_user, game_levels.SPECIMEN_PHOTOS, game_levels.MORPH_PAIR)

        # 1. Morphology Map (pin, pin_review, mcq): multiple specimen photos disabled even when perk is unlocked
        for mode in ("pin", "pin_review", "mcq"):
            row = self._make_map_row(mode)
            q = morph_game.question(row)
            self.assertEqual(q["extra_photos"], [], mode)
            self.assertEqual(q["extra_photos_by_slot"], {}, mode)
            q_dump = json.dumps(q)
            for secret in (
                str(self.map_primary.id),
                str(self.map_extra_1.id),
                str(self.map_extra_2.id),
                "Xyleborus",
                "dispar",
                "UF-MP-1",
            ):
                self.assertNotIn(secret, q_dump)

        # Render question & result templates for Map: zero More photos chip or extra photos JSON
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        rf = RequestFactory()
        req = rf.get("/game/morphology/locate/")
        req.user = self.player
        pin_row = self._make_map_row("pin_review")
        q_html = render_to_string(
            "beetles/includes/morph_game_question.html",
            {"q": morph_game.question(pin_row), "note": "", "areas": {"game_flag": True}},
            request=req,
        )
        self.assertNotIn('data-mg="more-photos"', q_html)
        self.assertNotIn("data-mg-extra-photos-json", q_html)
        for secret in (str(self.map_extra_1.id), "Xyleborus", "dispar"):
            self.assertNotIn(secret, q_html)

        # 2. Morphology Picker: multiple specimen photos disabled on question & result cards
        picker_row = self._make_picker_row()
        q_picker = morph_game.question(picker_row)
        self.assertEqual(q_picker["photos"][0]["extra_photos"], [])
        self.assertEqual(q_picker["photos"][1]["extra_photos"], [])
        self.assertEqual(q_picker["extra_photos_by_slot"], {})
        picker_q_html = render_to_string(
            "beetles/includes/morph_game_question.html",
            {"q": q_picker, "note": "", "areas": {"game_flag": True}},
            request=req,
        )
        self.assertNotIn('data-testid="mg-tile-more-0"', picker_q_html)
        self.assertNotIn('data-testid="mg-tile-more-1"', picker_q_html)
        self.assertNotIn('data-mg="more-photos"', picker_q_html)
        self.assertNotIn("data-mg-extra-photos-json", picker_q_html)
        for secret in (str(self.map_extra_1.id), "Xyleborus", "dispar", "Ambrosiodmus"):
            self.assertNotIn(secret, picker_q_html)

        picker_row.choice = MorphGameAnswer.Choice.MATCH
        picker_row.picked = "slot:0"
        picker_row.save(update_fields=["choice", "picked"])
        picker_res_ctx = morph_game.look(picker_row)
        self.assertEqual(picker_res_ctx["extra_photos_by_slot"], {})
        self.assertTrue(all(p["extra_photos"] == [] for p in picker_res_ctx["match_photos"]))
        res_picker_html = render_to_string(
            "beetles/includes/morph_game_result.html",
            {**picker_res_ctx, "areas": {"game_flag": True}},
            request=req,
        )
        self.assertNotIn('data-testid="mg-tile-more-0"', res_picker_html)
        self.assertNotIn('data-testid="mg-tile-more-1"', res_picker_html)
        self.assertNotIn('data-mg="more-photos"', res_picker_html)
        self.assertNotIn("data-mg-extra-photos-json", res_picker_html)

        # Crop endpoint: owner gets 200 image bytes for primary & extra, bad params get 404, other user gets 404
        self.client.force_login(self.player)
        for photo_idx in (0, 1, 2):
            url = reverse("morph_game_crop", args=[picker_row.pk, 0, "small"])
            if photo_idx:
                url += f"?photo={photo_idx}"
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp["Content-Type"].startswith("image/"))
            _close_response(resp)
        for bad in ("3", "bad", "-1"):
            self.assertEqual(
                self.client.get(reverse("morph_game_crop", args=[picker_row.pk, 0, "small"]) + f"?photo={bad}").status_code,
                404,
            )
        self.client.force_login(self.other_user)
        self.assertEqual(
            self.client.get(reverse("morph_game_crop", args=[picker_row.pk, 0, "small"]) + "?photo=1").status_code,
            404,
        )

        # Flagging extra photo=1 on a pending Morphology Map row reports exact extra ROI without auto-skipping!
        self.client.force_login(self.player)
        rep = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pin_row.pk), "slot": "0", "photo": "1", "reason": "bad_image", "note": "Cut off leg"},
        )
        self.assertEqual(rep.status_code, 200)
        rep_body = rep.json()
        self.assertTrue(rep_body["ok"])
        self.assertFalse(rep_body["advance"])
        self.assertEqual(rep_body["photo"], 1)
        self.assertTrue(
            GameReport.objects.filter(
                roi_id=self.map_extra_1.id,
                reporter=self.player,
                reason=GameReport.Reason.BAD_IMAGE,
            ).exists()
        )
        self.assertFalse(GameReport.objects.filter(roi_id=self.map_primary.id).exists())
        pin_row.refresh_from_db()
        self.assertEqual(pin_row.choice, "")

        # Flagging primary photo=0 still targets primary ROI and auto-skips pending row
        rep0 = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pin_row.pk), "slot": "0", "photo": "0", "reason": "bad_image"},
        )
        self.assertEqual(rep0.status_code, 200)
        self.assertTrue(rep0.json()["advance"])
        self.assertTrue(GameReport.objects.filter(roi_id=self.map_primary.id).exists())
        pin_row.refresh_from_db()
        self.assertEqual(pin_row.choice, MorphGameAnswer.Choice.SKIP)


def _run_node(script):
    node = shutil.which("node")
    if not node:
        return None
    with tempfile.NamedTemporaryFile("w", suffix=".cjs", delete=False, encoding="utf-8") as fh:
        fh.write(script)
        path = fh.name
    try:
        proc = subprocess.run([node, path], capture_output=True, text=True, timeout=20, check=False)
        if proc.returncode != 0:
            raise AssertionError(f"Node script failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return json.loads(proc.stdout.strip())
    finally:
        Path(path).unlink(missing_ok=True)


class MorePhotosRuntimeJsTests(SimpleTestCase):
    def test_zero_prose_dashes_in_modified_templates(self):
        for rel in (
            "orient_game.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
            "includes/morph_game_dialogs.html",
        ):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            # Strip Django comments and HTML comments before checking rendered text
            cleaned = re.sub(r"\{#.*?#\}|\{% comment %\}.*?\{% endcomment %\}|<!--.*?-->", "", src, flags=re.S)
            self.assertIsNone(PROSE_DASH_RE.search(cleaned), f"Prose dash found in {rel}")

    def test_orient_game_js_gallery_navigation_lighting_and_flagging(self):
        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")
        script = f"""
const vm = require("vm");

function makeEl(tag, attrs, parent) {{
  const el = {{
    tagName: tag.toUpperCase(),
    id: (attrs && attrs.id) || "",
    attrs: Object.assign({{}}, attrs || {{}}),
    dataset: {{}},
    children: [],
    parentNode: null,
    parentElement: null,
    style: {{ _props: {{}}, setProperty(k, v) {{ this._props[k] = v; }}, removeProperty(k) {{ delete this._props[k]; }} }},
    hidden: Boolean(attrs && attrs.hidden),
    disabled: Boolean(attrs && attrs.disabled),
    open: false,
    src: (attrs && attrs.src) || "",
    alt: "",
    value: (attrs && attrs.value) || "100",
    textContent: (attrs && attrs.textContent) || "",
    isConnected: true,
    _classes: new Set(((attrs && attrs.class) || "").split(/\\s+/).filter(Boolean)),
    _listeners: {{}},
    classList: null,
    getAttribute(k) {{
      if (k === "id") return this.id || null;
      return k in this.attrs ? String(this.attrs[k]) : null;
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); if (k === "id") this.id = String(v); }},
    removeAttribute(k) {{ delete this.attrs[k]; if (k === "open") this.open = false; }},
    hasAttribute(k) {{ return k in this.attrs; }},
    addEventListener(type, fn) {{ (this._listeners[type] = this._listeners[type] || []).push(fn); }},
    dispatchEvent(ev) {{
      ev.target = ev.target || this;
      let cur = this;
      while (cur) {{
        for (const fn of (cur._listeners[ev.type] || [])) fn(ev);
        if (ev._stopped) break;
        cur = cur.parentNode;
      }}
    }},
    click() {{
      this.dispatchEvent({{ type: "click", target: this, preventDefault() {{}}, stopPropagation() {{ this._stopped = true; }} }});
    }},
    showModal() {{ this.open = true; }},
    close() {{ this.open = false; }},
    focus() {{}},
    scrollIntoView() {{}},
    getBoundingClientRect() {{ return {{ left: 0, top: 0, width: 400, height: 300 }}; }},
    contains(other) {{
      let c = other;
      while (c) {{ if (c === this) return true; c = c.parentNode; }}
      return false;
    }},
    matches(sel) {{
      return sel.split(",").map((s) => s.trim()).some((part) => {{
        if (!part) return false;
        if (part.startsWith("#")) return this.id === part.slice(1);
        if (part.startsWith(".")) return this._classes.has(part.slice(1));
        if (part.startsWith("[") && part.endsWith("]")) {{
          const inner = part.slice(1, -1);
          const eq = inner.indexOf("=");
          if (eq === -1) return inner in this.attrs;
          const k = inner.slice(0, eq);
          const v = inner.slice(eq + 1).replace(/^['"]|['"]$/g, "");
          return String(this.attrs[k] || "") === v;
        }}
        return this.tagName.toLowerCase() === part.toLowerCase();
      }});
    }},
    closest(sel) {{
      let c = this;
      while (c) {{ if (c.matches(sel)) return c; c = c.parentNode; }}
      return null;
    }},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
    querySelectorAll(sel) {{
      const out = [];
      const parts = sel.split(",").map((s) => s.trim());
      function walk(node) {{
        for (const ch of node.children) {{
          for (const p of parts) {{
            if (p.includes(" ")) {{
              const [anc, desc] = p.split(/\\s+/);
              if (ch.matches(desc) && ch.parentNode && ch.parentNode.closest(anc)) {{ out.push(ch); break; }}
            }} else if (ch.matches(p)) {{ out.push(ch); break; }}
          }}
          walk(ch);
        }}
      }}
      walk(this);
      return out;
    }},
    appendChild(ch) {{ ch.parentNode = this; ch.parentElement = this; this.children.push(ch); return ch; }},
  }};
  el.classList = {{
    add(...cs) {{ cs.forEach((c) => el._classes.add(c)); }},
    remove(...cs) {{ cs.forEach((c) => el._classes.delete(c)); }},
    toggle(c, force) {{
      if (force === undefined) {{ if (el._classes.has(c)) el._classes.delete(c); else el._classes.add(c); }}
      else if (force) el._classes.add(c); else el._classes.delete(c);
    }},
    contains(c) {{ return el._classes.has(c); }},
  }};
  Object.keys(el.attrs).forEach((k) => {{
    if (k.startsWith("data-")) {{
      const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      el.dataset[camel] = el.attrs[k];
    }}
  }});
  if (parent) parent.appendChild(el);
  return el;
}}

const byId = {{}};
const docListeners = {{}};
const shell = makeEl("div", {{
  id: "og-shell",
  "data-next-url": "/game/orientation/next/",
  "data-answer-url": "/game/orientation/answer/",
  "data-report-url": "/game/orientation/report-image/",
  "data-home-url": "/game/",
}});
const card = makeEl("div", {{ id: "og-card" }}, shell);
const stage = makeEl("div", {{
  class: "og-stage",
  "data-og-phase": "question",
  "data-row-id": "42",
  "data-crop-small": "/game/orientation/crop/42/small/?v=p0",
  "data-crop-large": "/game/orientation/crop/42/large/?v=p0",
}}, card);
const extrasHolder = makeEl("div", {{ "data-og-extra-photos-json": "", hidden: true }}, stage);
makeEl("script", {{
  id: "og-card-extra-photos",
  textContent: JSON.stringify([
    {{ photo: 1, small: "/game/orientation/crop/42/small/?photo=1&v=p1", large: "/game/orientation/crop/42/large/?photo=1&v=p1", ar: 1.2 }},
    {{ photo: 2, small: "/game/orientation/crop/42/small/?photo=2&v=p2", large: "/game/orientation/crop/42/large/?photo=2&v=p2", ar: 1.1 }},
  ]),
}}, extrasHolder);
const frame = makeEl("div", {{ "data-og-frame": "" }}, stage);
makeEl("img", {{ "data-og-img": "", src: "/game/orientation/crop/42/small/?v=p0", "data-src-large": "/game/orientation/crop/42/large/?v=p0" }}, frame);
const moreBtn = makeEl("button", {{ "data-og-more-photos": "" }}, stage);

const lbDlg = makeEl("dialog", {{ id: "og-lightbox" }}, shell);
const lbCount = makeEl("span", {{ id: "og-lightbox-count", hidden: true }}, lbDlg);
const lbFlag = makeEl("button", {{ id: "og-lb-flag", "data-og-lb-flag": "" }}, lbDlg);
const lbLightToggle = makeEl("button", {{ id: "og-lb-light-toggle", "data-og-lb-light-toggle": "" }}, lbDlg);
const lbLightPanel = makeEl("div", {{ id: "og-lb-light-panel", "data-og-lb-light-panel": "", hidden: true }}, lbDlg);
const lbBright = makeEl("input", {{ "data-og-brightness": "", value: "100" }}, lbLightPanel);
const lbFrame = makeEl("div", {{ "data-og-lb-frame": "" }}, lbDlg);
const lbPrev = makeEl("button", {{ id: "og-lb-prev", "data-og-lb-prev": "", hidden: true }}, lbFrame);
const lbImg = makeEl("img", {{ id: "og-lightbox-img" }}, lbFrame);
const lbNext = makeEl("button", {{ id: "og-lb-next", "data-og-lb-next": "", hidden: true }}, lbFrame);

[shell, card, lbDlg, lbCount, lbFlag, lbLightToggle, lbLightPanel, lbPrev, lbImg, lbNext].forEach((el) => {{ if (el.id) byId[el.id] = el; }});

const flagCalls = [];
const toasts = [];
const document = {{
  cookie: "",
  activeElement: null,
  getElementById(id) {{ return byId[id] || null; }},
  querySelector(sel) {{
    if (sel === "dialog[open]") return lbDlg.open ? lbDlg : null;
    return shell.querySelector(sel);
  }},
  createElement(tag) {{ return makeEl(tag, {{}}); }},
  addEventListener(type, fn) {{ (docListeners[type] = docListeners[type] || []).push(fn); }},
}};
function fireKey(key) {{
  let prevented = false;
  const ev = {{ key, repeat: false, ctrlKey: false, metaKey: false, altKey: false, defaultPrevented: false, target: shell, preventDefault() {{ prevented = true; this.defaultPrevented = true; }} }};
  for (const fn of (docListeners.keydown || [])) fn(ev);
  return prevented;
}}
const window = {{
  location: {{ href: "http://testserver/game/orientation/", origin: "http://testserver" }},
  matchMedia: () => ({{ matches: true }}),
  addEventListener() {{}},
  GamePopups: {{ show(ev) {{ toasts.push(ev); }} }},
  FlagRoiModal: {{
    open(cfg) {{
      flagCalls.push(cfg.payload);
      if (cfg.onSuccess) cfg.onSuccess({{ ok: true, advanced: false }});
    }},
  }},
}};
class FakeImage {{ set src(_v) {{ if (this.onload) this.onload(); }} }}

vm.runInNewContext({json.dumps(og_js)}, {{
  window, document, URL, Image: FakeImage, performance: {{ now: () => 1000 }}, getComputedStyle: () => ({{ display: "flex" }}), fetch: () => Promise.resolve({{ ok: true, json: () => Promise.resolve({{}}) }}),
}});

// 1. Open via More photos chip
moreBtn.click();
const step0 = {{ open: lbDlg.open, count: lbCount.textContent, src: lbImg.src, prevHidden: lbPrev.hidden, nextHidden: lbNext.hidden }};

// 2. Click Next -> photo 2
lbNext.click();
const step1 = {{ count: lbCount.textContent, src: lbImg.src }};

// 3. Press 'd' -> photo 3
fireKey("d");
const step2 = {{ count: lbCount.textContent, src: lbImg.src }};

// 4. Press ArrowRight -> wraps to photo 1
fireKey("ArrowRight");
const stepWrap = {{ count: lbCount.textContent, src: lbImg.src }};

// 5. Press 'a' -> back to photo 3
fireKey("a");
const stepBack = {{ count: lbCount.textContent, src: lbImg.src }};

// 6. Lighting toggle via 'l' and brightness slider in lightbox
fireKey("l");
const lightOpened = !lbLightPanel.hidden;
lbBright.value = "140";
lbBright.dispatchEvent({{ type: "input", target: lbBright }});
const filterVal = shell.style._props["--og-photo-filter"];

// 7. Flag photo 3 (photo=2) from lightbox -> payload has photo: 2, stage stays mounted
lbFlag.click();
const flagExtraPayload = flagCalls[flagCalls.length - 1];

// 8. Reopen and flag photo 1 (photo=0) -> payload omits photo (backward compatible)
moreBtn.click();
lbFlag.click();
const flagPrimaryPayload = flagCalls[flagCalls.length - 1];

console.log(JSON.stringify({{
  step0, step1, step2, stepWrap, stepBack, lightOpened, filterVal,
  flagExtraPayload, flagPrimaryPayload, toastTitles: toasts.map((t) => t.title),
}}));
"""
        res = _run_node(script)
        if res is None:
            self.skipTest("node binary not available")
        self.assertTrue(res["step0"]["open"])
        self.assertEqual(res["step0"]["count"], "Photo in question (1 / 3)")
        self.assertFalse(res["step0"]["prevHidden"])
        self.assertFalse(res["step0"]["nextHidden"])
        self.assertIn("/crop/42/large/?v=p0", res["step0"]["src"])
        self.assertEqual(res["step1"]["count"], "Other view of same specimen (2 / 3)")
        self.assertIn("photo=1", res["step1"]["src"])
        self.assertEqual(res["step2"]["count"], "Other view of same specimen (3 / 3)")
        self.assertIn("photo=2", res["step2"]["src"])
        self.assertEqual(res["stepWrap"]["count"], "Photo in question (1 / 3)")
        self.assertEqual(res["stepBack"]["count"], "Other view of same specimen (3 / 3)")
        self.assertTrue(res["lightOpened"])
        self.assertIn("brightness(140%)", res["filterVal"])
        self.assertEqual(res["flagExtraPayload"], {"id": "42", "photo": 2})
        self.assertEqual(res["flagPrimaryPayload"], {"id": "42"})
        self.assertIn("Other photo flagged", res["toastTitles"])

    def test_morph_game_js_gallery_hides_pins_on_extra_photos_for_embedded_and_standalone(self):
        mg_js = (STATIC_JS / "morph_game.js").read_text(encoding="utf-8")
        script = f"""
const vm = require("vm");

function makeEl(tag, attrs, parent) {{
  const el = {{
    tagName: tag.toUpperCase(),
    id: (attrs && attrs.id) || "",
    attrs: Object.assign({{}}, attrs || {{}}),
    children: [],
    parentNode: null,
    parentElement: null,
    style: {{ _props: {{}}, setProperty(k, v) {{ this._props[k] = v; }}, removeProperty(k) {{ delete this._props[k]; }} }},
    hidden: Boolean(attrs && attrs.hidden),
    disabled: Boolean(attrs && attrs.disabled),
    open: false,
    src: (attrs && attrs.src) || "",
    alt: "",
    value: (attrs && attrs.value) || "",
    textContent: (attrs && attrs.textContent) || "",
    isConnected: true,
    _classes: new Set(((attrs && attrs.class) || "").split(/\\s+/).filter(Boolean)),
    _listeners: {{}},
    classList: null,
    getAttribute(k) {{
      if (k === "id") return this.id || null;
      return k in this.attrs ? String(this.attrs[k]) : null;
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); if (k === "id") this.id = String(v); }},
    removeAttribute(k) {{ delete this.attrs[k]; if (k === "open") this.open = false; }},
    hasAttribute(k) {{ return k in this.attrs; }},
    addEventListener(type, fn) {{ (this._listeners[type] = this._listeners[type] || []).push(fn); }},
    dispatchEvent(ev) {{
      ev.target = ev.target || this;
      let cur = this;
      while (cur) {{
        for (const fn of (cur._listeners[ev.type] || [])) fn(ev);
        if (ev._stopped) break;
        cur = cur.parentNode;
      }}
    }},
    click() {{
      this.dispatchEvent({{ type: "click", target: this, preventDefault() {{}}, stopPropagation() {{ this._stopped = true; }} }});
    }},
    showModal() {{ this.open = true; }},
    close() {{ this.open = false; }},
    focus() {{}},
    getBoundingClientRect() {{ return {{ left: 0, top: 0, width: 400, height: 300 }}; }},
    contains(other) {{
      let c = other;
      while (c) {{ if (c === this) return true; c = c.parentNode; }}
      return false;
    }},
    matches(sel) {{
      return sel.split(",").map((s) => s.trim()).some((part) => {{
        if (!part) return false;
        const notDisabled = part.includes(":not(:disabled)");
        const clean = part.replace(":not(:disabled)", "");
        if (notDisabled && this.disabled) return false;
        if (clean.startsWith("#")) return this.id === clean.slice(1);
        if (clean.startsWith(".")) return this._classes.has(clean.slice(1));
        if (clean.startsWith("[") && clean.endsWith("]")) {{
          const inner = clean.slice(1, -1);
          const eq = inner.indexOf("=");
          if (eq === -1) return inner in this.attrs;
          const k = inner.slice(0, eq);
          const v = inner.slice(eq + 1).replace(/^['"]|['"]$/g, "");
          return String(this.attrs[k] || "") === v;
        }}
        return this.tagName.toLowerCase() === clean.toLowerCase();
      }});
    }},
    closest(sel) {{
      let c = this;
      while (c) {{ if (c.matches(sel)) return c; c = c.parentNode; }}
      return null;
    }},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
    querySelectorAll(sel) {{
      const out = [];
      const parts = sel.split(",").map((s) => s.trim());
      function walk(node) {{
        for (const ch of node.children) {{
          for (const p of parts) {{
            if (p.includes(" ")) {{
              const [anc, desc] = p.split(/\\s+/);
              if (ch.matches(desc) && ch.parentNode && ch.parentNode.closest(anc)) {{ out.push(ch); break; }}
            }} else if (ch.matches(p)) {{ out.push(ch); break; }}
          }}
          walk(ch);
        }}
      }}
      walk(this);
      return out;
    }},
    appendChild(ch) {{ ch.parentNode = this; ch.parentElement = this; this.children.push(ch); return ch; }},
  }};
  el.classList = {{
    add(...cs) {{ cs.forEach((c) => el._classes.add(c)); }},
    remove(...cs) {{ cs.forEach((c) => el._classes.delete(c)); }},
    toggle(c, force) {{
      if (force === undefined) {{ if (el._classes.has(c)) el._classes.delete(c); else el._classes.add(c); }}
      else if (force) el._classes.add(c); else el._classes.delete(c);
    }},
    contains(c) {{ return el._classes.has(c); }},
  }};
  if (parent) parent.appendChild(el);
  return el;
}}

function runHarness(mode) {{
  const byId = {{}};
  const docListeners = {{}};
  const root = makeEl("div", {{
    id: mode === "standalone" ? "morph-game" : "mixed-extra",
    "data-report-image-url": "/game/morphology/report-image/",
  }});
  const cardEl = makeEl("div", {{ id: mode === "standalone" ? "mg-card" : "mixed-extra-inner" }}, root);
  const mgCard = makeEl("div", {{ class: "mg-card", "data-testid": "mg-result", "data-mg-row-id": "77" }}, cardEl);
  const extraHolder = makeEl("div", {{ "data-mg-extra-photos-json": "", hidden: true }}, mgCard);
  makeEl("script", {{
    id: "mg-card-extra-photos",
    textContent: JSON.stringify({{
      "0": [
        {{ photo: 1, small: "/game/morphology/crop/77/0/small/?photo=1&v=e1", large: "/game/morphology/crop/77/0/large/?photo=1&v=e1", ar: 1.1 }},
      ],
    }}),
  }}, extraHolder);
  const wrap = makeEl("div", {{ class: "mg-photo-wrap", "data-mg": "photo-wrap" }}, mgCard);
  const moreBtn = makeEl("button", {{
    "data-mg": "more-photos",
    "data-zoom-src": "/game/morphology/crop/77/0/large/?v=p0",
    "data-zoom-slot": "0",
    "data-zoom-label": "Pronotum",
  }}, wrap);
  const primaryReportBtn = makeEl("button", {{
    "data-mg-report-open": "",
    "data-row-id": "77",
    "data-slot": "0",
    "data-answered": "1",
  }}, wrap);

  // Also a Picker tile without extra photos (slot 1)
  const tile1Wrap = makeEl("div", {{ class: "mg-match-frame" }}, mgCard);
  const tile1Zoom = makeEl("button", {{
    "data-mg": "zoom-open",
    "data-zoom-src": "/game/morphology/crop/77/1/large/?v=t1",
    "data-zoom-slot": "1",
    "data-zoom-label": "Candidate 2",
  }}, tile1Wrap);

  const lb = makeEl("dialog", {{ id: "mg-lightbox", "data-report-image-url": "/game/morphology/report-image/" }}, root);
  const lbTitle = makeEl("h2", {{ id: "mg-lightbox-title" }}, lb);
  const lbCount = makeEl("span", {{ id: "mg-lightbox-count", hidden: true }}, lb);
  const lbPrev = makeEl("button", {{ id: "mg-lightbox-prev", "data-mg": "lb-prev", hidden: true }}, lb);
  const lbNext = makeEl("button", {{ id: "mg-lightbox-next", "data-mg": "lb-next", hidden: true }}, lb);
  const lbVp = makeEl("div", {{ id: "mg-lightbox-viewport" }}, lb);
  const lbCanvas = makeEl("div", {{ id: "mg-lightbox-canvas" }}, lbVp);
  const lbImg = makeEl("img", {{ id: "mg-lightbox-img" }}, lbCanvas);
  const lbOverlay = makeEl("div", {{ id: "mg-lightbox-overlay", hidden: true }}, lbCanvas);
  const lbFlag = makeEl("button", {{ id: "mg-lightbox-flag", hidden: true }}, lb);
  const lbLightToggle = makeEl("button", {{ id: "mg-lightbox-light-toggle", "data-mg": "light-toggle" }}, lb);
  const lbLightPanel = makeEl("div", {{ id: "mg-lightbox-light-panel", "data-mg": "light-panel", hidden: true }}, lb);
  const lbBright = makeEl("input", {{ "data-mg": "brightness", value: "100" }}, lbLightPanel);

  [root, cardEl, lb, lbTitle, lbCount, lbPrev, lbNext, lbVp, lbCanvas, lbImg, lbOverlay, lbFlag, lbLightToggle, lbLightPanel].forEach((el) => {{
    if (el.id) byId[el.id] = el;
  }});

  let syncCalls = 0;
  let clearCalls = 0;
  const flagPayloads = [];
  const toasts = [];
  const document = {{
    body: makeEl("body", {{}}),
    cookie: "",
    activeElement: null,
    getElementById(id) {{ return byId[id] || null; }},
    querySelector(sel) {{ if (sel === "dialog[open]") return lb.open ? lb : null; return root.querySelector(sel); }},
    querySelectorAll(sel) {{ return root.querySelectorAll(sel); }},
    createElement(tag) {{ return makeEl(tag, {{}}); }},
    addEventListener(type, fn) {{ (docListeners[type] = docListeners[type] || []).push(fn); }},
  }};
  const window = {{
    location: {{ href: "http://testserver/game/morphology/", origin: "http://testserver", pathname: "/game/morphology/" }},
    matchMedia: () => ({{ matches: true }}),
    addEventListener() {{}},
    MorphPinOverlay: {{
      syncLightboxOverlay(_src, _canv, ov) {{ syncCalls += 1; ov.hidden = false; }},
      clearLightboxOverlay(ov) {{ clearCalls += 1; ov.hidden = true; }},
      updateLightboxCommunityPins() {{ syncCalls += 1; }},
    }},
    GamePopups: {{ show(ev) {{ toasts.push(ev); }} }},
    FlagRoiModal: {{
      isOpen: () => false,
      open(cfg) {{
        flagPayloads.push(cfg.payload);
        if (cfg.onSuccess) cfg.onSuccess({{ ok: true, advance: false, slot: 0, photo: cfg.payload.photo || 0 }});
      }},
    }},
  }};
  class FakeImage {{ set src(_v) {{ if (this.onload) this.onload(); }} }}

  vm.runInNewContext({json.dumps(mg_js)}, {{
    window, document, URL, Image: FakeImage,
    getComputedStyle: () => ({{ gridTemplateColumns: "1fr 1fr" }}),
    requestAnimationFrame: (fn) => fn(),
  }});

  let host = null;
  if (mode === "embedded") {{
    host = window.MorphGameCard.createHost({{
      hostEl: root,
      cardEl,
      isActive: () => true,
      onToast: (ev) => toasts.push(ev),
    }});
  }}
  function sendKey(key) {{
    const ev = {{ key, repeat: false, ctrlKey: false, metaKey: false, altKey: false, defaultPrevented: false, target: root, preventDefault() {{ this.defaultPrevented = true; }} }};
    if (mode === "embedded") host.handleKeydown(ev);
    else for (const fn of (docListeners.keydown || [])) fn(ev);
  }}

  // 1. Click More photos on Map card -> Photo 1 with pins synced!
  moreBtn.click();
  const at0 = {{ open: lb.open, count: lbCount.textContent, overlayHidden: lbOverlay.hidden, syncCalls, prevHidden: lbPrev.hidden, nextHidden: lbNext.hidden }};

  // 2. Step to Photo 2 via 'd' key -> overlay cleared & hidden!
  sendKey("d");
  // Simulate async image load on Photo 2 -> overlay must STAY hidden!
  lbImg.dispatchEvent({{ type: "load", target: lbImg }});
  const at1 = {{ count: lbCount.textContent, src: lbImg.src, overlayHidden: lbOverlay.hidden, clearCalls }};

  // 3. Step back to Photo 1 via ArrowLeft -> overlay re-synced & visible!
  const syncsBeforeBack = syncCalls;
  sendKey("ArrowLeft");
  const atBack = {{ count: lbCount.textContent, overlayHidden: lbOverlay.hidden, resynced: syncCalls > syncsBeforeBack }};

  // 4. Lighting works in lightbox on Photo 2
  sendKey("d");
  lbBright.value = "130";
  lbBright.dispatchEvent({{ type: "input", target: lbBright }});
  const lbFilter = (mode === "embedded" ? lb.style._props["--mg-photo-filter"] : root.style._props["--mg-photo-filter"]);

  // 5. Flag Photo 2 -> payload includes photo: 1 and does NOT disable primaryReportBtn!
  lbFlag.click();
  const extraFlagPayload = flagPayloads[flagPayloads.length - 1];
  const primaryStillEnabled = !primaryReportBtn.disabled;

  // 6. Open slot 1 (no extra photos) -> nav buttons and counter hidden
  tile1Zoom.click();
  const soloState = {{ countHidden: lbCount.hidden, prevHidden: lbPrev.hidden, nextHidden: lbNext.hidden }};

  return {{ at0, at1, atBack, lbFilter, extraFlagPayload, primaryStillEnabled, soloState }};
}}

console.log(JSON.stringify({{
  standalone: runHarness("standalone"),
  embedded: runHarness("embedded"),
}}));
"""
        res = _run_node(script)
        if res is None:
            self.skipTest("node binary not available")
        for mode in ("standalone", "embedded"):
            with self.subTest(mode=mode):
                m = res[mode]
                self.assertTrue(m["at0"]["open"])
                self.assertEqual(m["at0"]["count"], "Photo in question (1 / 2)")
                self.assertFalse(m["at0"]["overlayHidden"])
                self.assertFalse(m["at0"]["prevHidden"])
                self.assertFalse(m["at0"]["nextHidden"])
                self.assertEqual(m["at1"]["count"], "Other view of same specimen (2 / 2)")
                self.assertIn("photo=1", m["at1"]["src"])
                self.assertTrue(m["at1"]["overlayHidden"])
                self.assertGreaterEqual(m["at1"]["clearCalls"], 1)
                self.assertEqual(m["atBack"]["count"], "Photo in question (1 / 2)")
                self.assertFalse(m["atBack"]["overlayHidden"])
                self.assertTrue(m["atBack"]["resynced"])
                self.assertIn("brightness(130%)", m["lbFilter"])
                self.assertEqual(m["extraFlagPayload"], {"id": "77", "slot": "0", "photo": 1})
                self.assertTrue(m["primaryStillEnabled"])
                self.assertTrue(m["soloState"]["countHidden"])
                self.assertTrue(m["soloState"]["prevHidden"])
                self.assertTrue(m["soloState"]["nextHidden"])

    def test_game_play_embedded_aspect_more_photos_and_flag_contract(self):
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        # Embedded Aspect wires extra_photos into image.more/image.photos, uses explicit Photo in question labels,
        # passes photo index to orient_report_url, and preserves Classic's "Photo X of Y" label.
        self.assertIn("function buildOrientImage(q)", play_html)
        self.assertIn('? "Photo in question (1 / " + gallery.length + ")"', play_html)
        self.assertIn(': "Other view of same specimen (" + (galleryAt + 1) + " / " + gallery.length + ")";', play_html)
        self.assertIn('"Photo " + (galleryAt + 1) + " of " + gallery.length', play_html)
        self.assertIn("if (phase === \"answer\" && photoIdx === 0 && (!data || data.advanced !== false)) advanceMixed();", play_html)
        self.assertIn("if (oim) openLightbox(oim.url, oim.box || null, 0, galleryOf(oim), { orientRowId: viewingPreviousOrient.rowId });", play_html)
        self.assertIn('if ($("mg-lightbox") && $("mg-lightbox").open && mixedMorphHost)', play_html)

        # Runtime check of extracted buildOrientImage + galleryOf + showCount logic in Node
        start_build = play_html.index("function buildOrientImage(q)")
        end_build = play_html.index("async function startOrientCard()", start_build)
        build_src = play_html[start_build:end_build]
        start_gal = play_html.index("function galleryOf(im)")
        end_gal = play_html.index("// One whole photo", start_gal)
        gal_src = play_html[start_gal:end_gal]
        start_cnt = play_html.index("function showCount()")
        end_cnt = play_html.index("function showLightboxNames", start_cnt)
        cnt_src = play_html[start_cnt:end_cnt]

        script = f"""
let MODE = "orient";
let gallery = [];
let galleryAt = 0;
const lbCount = {{ textContent: "" }};
const $ = (id) => (id === "lb-count" ? lbCount : null);
{build_src}
{gal_src}
{cnt_src}

const orientImg = buildOrientImage({{
  crop_small: "/game/orientation/crop/9/small/?v=a",
  crop_large: "/game/orientation/crop/9/large/?v=a",
  aspect_ratio: 1.3,
  extra_photos: [
    {{ photo: 1, small: "/game/orientation/crop/9/small/?photo=1&v=b", large: "/game/orientation/crop/9/large/?photo=1&v=b", ar: 1.2 }},
    {{ photo: 2, small: "/game/orientation/crop/9/small/?photo=2&v=c", large: "/game/orientation/crop/9/large/?photo=2&v=c", ar: 1.1 }},
  ],
}});
gallery = galleryOf(orientImg);
galleryAt = 0; showCount(); const o0 = lbCount.textContent;
galleryAt = 1; showCount(); const o1 = lbCount.textContent;

MODE = "classify";
gallery = [{{ url: "/a.jpg", aspect: "dorsal" }}, {{ url: "/b.jpg", aspect: "lateral" }}];
galleryAt = 0; showCount(); const c0 = lbCount.textContent;
galleryAt = 1; showCount(); const c1 = lbCount.textContent;

console.log(JSON.stringify({{ more: orientImg.more, galleryLen: galleryOf(orientImg).length, o0, o1, c0, c1 }}));
"""
        res = _run_node(script)
        if res is None:
            self.skipTest("node binary not available")
        self.assertEqual(res["more"], 2)
        self.assertEqual(res["galleryLen"], 3)
        self.assertEqual(res["o0"], "Photo in question (1 / 3)")
        self.assertEqual(res["o1"], "Other view of same specimen (2 / 3)")
        self.assertEqual(res["c0"], "Photo 1 of 2 · dorsal")
        self.assertEqual(res["c1"], "Photo 2 of 2 · lateral")
