"""
Regression tests for the standardized ROI / image flag modal and single canonical reason registry
(roi_reports.py + includes/flag_roi_modal.html + flag_roi_modal.css + flag_roi_modal.js).
"""
import json
from pathlib import Path
import re

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    game_views,
    morph_game,
    orient_game,
    roi_reports,
)
from beetlesgallery.beetles_app.knowledge_models import KnowledgeFact
from beetlesgallery.beetles_app.models import GameAnswer, GamePreference, GameReport, GameRound, OrientGameAnswer
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer
from beetlesgallery.beetles_app.test_game import GameCase

REPO_ROOT = Path(settings.BASE_DIR)
MODAL_TEMPLATE = REPO_ROOT / "beetlesgallery" / "templates" / "beetles" / "includes" / "flag_roi_modal.html"
MODAL_CSS = REPO_ROOT / "beetlesgallery" / "static" / "css" / "flag_roi_modal.css"
MODAL_JS = REPO_ROOT / "beetlesgallery" / "static" / "js" / "flag_roi_modal.js"

FORBIDDEN_DASH_RE = re.compile(r"(?:\u2014|\u2013|&mdash;|&ndash;| - )")


class CanonicalReasonRegistryTests(SimpleTestCase):
    def test_roi_reports_is_the_single_source_of_truth(self):
        expected_photo_only = (
            ("bad_box", "Bad box", "Misses the beetle or frames only empty space"),
            ("bad_image", "Bad photo", "Too blurry, dark, or broken to inspect"),
            ("other", "Something else", "Any other issue with this photo"),
        )
        expected_with_name = (
            ("wrong_label", "Wrong name", "Species or taxon name looks incorrect"),
            *expected_photo_only,
        )
        self.assertEqual(roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY, expected_photo_only)
        self.assertEqual(roi_reports.ROI_REPORT_REASONS_WITH_NAME, expected_with_name)
        self.assertEqual(
            roi_reports.REASONS,
            [(k, lbl) for k, lbl, _hint in expected_with_name],
        )

        # Every game module imports the exact canonical tuples from roi_reports.py
        self.assertEqual(orient_game.REPORT_REASONS, roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY)
        self.assertEqual(morph_game.IMAGE_REPORT_REASONS, roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY)
        self.assertEqual(morph_game.IMAGE_REVIEW_REPORT_REASONS, (roi_reports.ROI_REPORT_REASON_WRONG_NAME,))
        self.assertEqual(
            game_views.FEED_REPORT_REASONS,
            [(k, lbl) for k, lbl, _hint in roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY],
        )
        self.assertEqual(
            game_views.REVIEW_REPORT_REASONS,
            [(roi_reports.ROI_REPORT_REASON_WRONG_NAME[0], roi_reports.ROI_REPORT_REASON_WRONG_NAME[1])],
        )
        self.assertEqual(game_views.FEED_REPORT_HINTS, roi_reports.ROI_REPORT_HINTS)

    def test_canonical_modal_assets_have_no_forbidden_dashes_in_ui_copy(self):
        for key, label, hint in roi_reports.ROI_REPORT_REASONS_WITH_NAME:
            with self.subTest(reason=key):
                self.assertIsNone(FORBIDDEN_DASH_RE.search(label))
                self.assertIsNone(FORBIDDEN_DASH_RE.search(hint))

        for path in (MODAL_TEMPLATE, MODAL_JS):
            with self.subTest(file=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(FORBIDDEN_DASH_RE.search(text), f"Forbidden dash in {path.name}")

        self.assertTrue(MODAL_CSS.is_file())


class StandardizedModalRenderingTests(GameCase):
    def setUp(self):
        super().setUp()
        self.sample_roi = self.roi(self.t_affinis)
        # Ensure Morphology game is unlocked and available for page rendering checks
        GamePreference.objects.update_or_create(player=self.user, defaults={"kept_perks": ["morphology"]})
        KnowledgeFact.objects.create(
            fact_id="f:flag-modal-test",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="pronotum.sculpture",
            label="punctate",
            group="pronotum",
            region="thorax",
            aspect="sculpture",
            in_release=True,
        )
        morph_game.clear_cache()
        orient_game.clear_cache()

    def _assert_has_canonical_modal(self, html, page_name):
        self.assertIn('data-testid="flag-roi-dialog"', html, page_name)
        self.assertIn('id="flag-roi-dialog"', html, page_name)
        self.assertIn("Flag photo for curators", html, page_name)
        self.assertIn('class="fi fi-rr-flag"', html, page_name)
        self.assertIn('maxlength="500"', html, page_name)
        self.assertIn('placeholder="Add a short note for curators"', html, page_name)
        self.assertIn(">Submit flag<", html, page_name)
        self.assertIn(">Cancel<", html, page_name)
        self.assertIn("flag_roi_modal.js", html, page_name)
        self.assertIn("flag_roi_modal.css", html, page_name)

        for key, label, hint in roi_reports.ROI_REPORT_REASONS_WITH_NAME:
            self.assertIn(f'data-reason="{key}"', html, f"{page_name}: missing {key}")
            self.assertIn(f"<strong>{label}</strong>", html, f"{page_name}: missing {label}")
            self.assertIn(f"<small>{hint}</small>", html, f"{page_name}: missing hint for {key}")

        # Legacy custom flag menus/dialogs must be gone
        for legacy in (
            'id="og-report-dialog"',
            'id="mg-report-dialog"',
            'id="report-menu"',
            'id="report-roi-menu"',
            'id="pv-flag-menu"',
            'id="aiFlagPanel"',
            'id="sheet-form"',
        ):
            self.assertNotIn(legacy, html, f"{page_name}: legacy {legacy} still present")

        # Zero em-dashes, en-dashes, or spaced hyphens inside rendered modal markup
        start = html.index('id="flag-roi-dialog"')
        modal_html = html[start:html.index("</dialog>", start) + len("</dialog>")]
        self.assertIsNone(FORBIDDEN_DASH_RE.search(modal_html), f"{page_name}: forbidden dash in modal")

    def test_all_flagging_pages_include_canonical_modal_and_script(self):
        self.client.force_login(self.user)
        finished = GameRound.objects.create(
            player=self.user,
            mode="classify",
            items=[{"a": str(self.sample_roi.id), "b": None, "check": True, "mode": "classify"}],
            finished_at=self.sample_roi.last_updated_at,
        )
        GameAnswer.objects.create(
            round=finished,
            player=self.user,
            mode="classify",
            index=0,
            roi=self.sample_roi,
            is_check=True,
            subfamily="Scolytinae",
        )

        pages = [
            ("beetle_detail", reverse("beetle_detail", args=[self.sample_roi.id])),
            ("tool_classify", reverse("tool_classify")),
            ("game_play", reverse("game_play", args=["mixed"])),
            ("game_round_review", reverse("game_round_review", args=[finished.id])),
            ("orient_game", reverse("orient_game")),
            ("morph_game", reverse("morph_game")),
        ]
        for name, url in pages:
            with self.subTest(page=name):
                res = self.client.get(url)
                self.assertEqual(res.status_code, 200, f"{name} returned {res.status_code}")
                self._assert_has_canonical_modal(res.content.decode("utf-8"), name)


class StandardizedFlagEndpointTests(GameCase):
    def setUp(self):
        super().setUp()
        self.target = self.roi(self.t_affinis)
        self.client.force_login(self.user)
        GamePreference.objects.update_or_create(player=self.user, defaults={"kept_perks": ["morphology"]})

    def test_report_roi_accepts_canonical_reasons_and_rejects_invalid(self):
        url = reverse("report_roi", args=[self.target.id])
        bad = self.client.post(url, json.dumps({"reason": "not_a_reason"}), content_type="application/json")
        self.assertEqual(bad.status_code, 400)

        for key, _label, _hint in roi_reports.ROI_REPORT_REASONS_WITH_NAME:
            GameReport.objects.all().delete()
            res = self.client.post(
                url,
                json.dumps({"reason": key, "note": f"note for {key}"}),
                content_type="application/json",
            )
            self.assertEqual(res.status_code, 200, key)
            self.assertEqual(res.json(), {"status": "open", "already": False})
            rep = GameReport.objects.get()
            self.assertEqual((rep.reason, rep.note), (key, f"note for {key}"))

    def test_game_report_roi_accepts_canonical_reasons_and_rejects_invalid(self):
        rnd = GameRound.objects.create(
            player=self.user,
            mode="classify",
            items=[{"a": str(self.target.id), "b": None, "check": True, "mode": "classify"}],
            finished_at=self.target.last_updated_at,
        )
        GameAnswer.objects.create(round=rnd, player=self.user, mode="classify", index=0, roi=self.target, is_check=True)
        url = reverse("game_report_roi")

        bad = self.client.post(
            url,
            json.dumps({"round": str(rnd.id), "index": 0, "roi": str(self.target.id), "reason": "bogus"}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        for key, _label, _hint in roi_reports.ROI_REPORT_REASONS_WITH_NAME:
            GameReport.objects.all().delete()
            res = self.client.post(
                url,
                json.dumps({"round": str(rnd.id), "index": 0, "roi": str(self.target.id), "reason": key, "note": "check"}),
                content_type="application/json",
            )
            self.assertEqual(res.status_code, 200, key)
            self.assertEqual(GameReport.objects.get().reason, key)

    def test_orient_game_report_image_accepts_photo_only_and_rejects_invalid(self):
        url = reverse("orient_game_report_image")
        for key, _label, _hint in roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY:
            GameReport.objects.all().delete()
            OrientGameAnswer.objects.all().delete()
            row = OrientGameAnswer.objects.create(player=self.user, beetle=self.target, kind="open", expected="")
            res = self.client.post(url, {"id": str(row.pk), "reason": key, "note": "blurry"})
            self.assertEqual(res.status_code, 200, key)
            self.assertTrue(res.json()["ok"])
            self.assertEqual(GameReport.objects.get().reason, key)

        OrientGameAnswer.objects.all().delete()
        row_bad = OrientGameAnswer.objects.create(player=self.user, beetle=self.target, kind="open", expected="")
        for invalid in ("bogus", "wrong_label"):
            res = self.client.post(url, {"id": str(row_bad.pk), "reason": invalid})
            self.assertEqual(res.status_code, 400, invalid)

    def test_morph_game_report_image_accepts_canonical_reasons_and_rejects_invalid(self):
        url = reverse("morph_game_report_image")

        # Unanswered (blind): accepts photo-only reasons, rejects wrong_label and invalid
        pending = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-pending",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SURE,
            beetle_id=str(self.target.id),
            shown={"beetle_id": str(self.target.id)},
        )
        for invalid in ("bogus", "wrong_label"):
            res = self.client.post(url, {"id": str(pending.pk), "slot": "0", "reason": invalid})
            self.assertEqual(res.status_code, 400, invalid)

        for key, _label, _hint in roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY:
            GameReport.objects.all().delete()
            row = MorphGameAnswer.objects.create(
                player=self.user,
                question=f"q-{key}",
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                kind=MorphGameAnswer.Kind.SURE,
                beetle_id=str(self.target.id),
                shown={"beetle_id": str(self.target.id)},
            )
            res = self.client.post(url, {"id": str(row.pk), "slot": "0", "reason": key, "note": "bad"})
            self.assertEqual(res.status_code, 200, key)
            self.assertTrue(res.json()["ok"])
            self.assertEqual(GameReport.objects.get().reason, key)

        # Answered (result screen): accepts wrong_label as well
        GameReport.objects.all().delete()
        answered = MorphGameAnswer.objects.create(
            player=self.user,
            question="q-answered",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SURE,
            choice=MorphGameAnswer.Choice.MATCH,
            beetle_id=str(self.target.id),
            shown={"beetle_id": str(self.target.id)},
        )
        res_wrong = self.client.post(url, {"id": str(answered.pk), "slot": "0", "reason": "wrong_label", "note": "wrong sp"})
        self.assertEqual(res_wrong.status_code, 200)
        self.assertFalse(res_wrong.json()["advance"])
        self.assertEqual(GameReport.objects.get().reason, "wrong_label")
