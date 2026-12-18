"""
Tests for bulk upload of Morphology Alignments under Taxonomy -> Data
(beetlesgallery/beetles_app/morph_alignment_upload.py).

Covers CSV, CSV.gz, and JSON uploads, round-trip compatibility with /game/morphology/export.{csv,json},
dry-run preview vs atomic apply, validation edge cases, region inference, zero N+1 batching,
retroactive Morphology rescoring + cache invalidation, file size limits, template download,
permission gating (BULK_FACTS / LOAD_DATA), and Taxonomy -> Data modal UI + theme guardrails.
"""
import csv
import gzip
import io
import json
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas, morph_alignment_upload, morph_game
from beetlesgallery.beetles_app.knowledge_models import KnowledgeFact
from beetlesgallery.beetles_app.models import AreaGrant, PlayerScore
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer, MorphGamePlayer, MorphPartConsensus
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


def _make_csv_bytes(headers, rows):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


class MorphAlignmentUploadTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.bulk_user = User.objects.create_user("morph_bulk_curator", password="pw")
        AreaGrant.objects.create(user=self.bulk_user, area=areas.BULK_FACTS)

        self.load_user = User.objects.create_user("morph_load_admin", password="pw")
        AreaGrant.objects.create(user=self.load_user, area=areas.LOAD_DATA)

        self.species_only_user = User.objects.create_user("morph_species_only", password="pw")
        AreaGrant.objects.create(user=self.species_only_user, area=areas.SPECIES)

        self.facts_only_user = User.objects.create_user("morph_facts_only", password="pw")
        AreaGrant.objects.create(user=self.facts_only_user, area=areas.FACTS)

        self.taxon_a = make_taxon(
            valid_species_id="UP-1",
            scientific_name="Uploadus alpha",
            subfamily="Testinae",
            tribe="Testini",
            genus="Uploadus",
            species="alpha",
        )
        self.taxon_b = make_taxon(
            valid_species_id="UP-2",
            scientific_name="Uploadus beta",
            subfamily="Testinae",
            tribe="Testini",
            genus="Uploadus",
            species="beta",
        )
        self.img_a = make_image(is_validated=True, image_width=800, image_height=600)
        self.img_b = make_image(is_validated=True, image_width=800, image_height=600)
        self.beetle_a = make_beetle(
            image=self.img_a,
            taxon=self.taxon_a,
            bbox=None,
            bbox_is_validated=True,
            aspect="dorsal",
            bbox_x=0.1,
            bbox_y=0.2,
            bbox_width=0.5,
            bbox_height=0.5,
        )
        self.beetle_b = make_beetle(
            image=self.img_b,
            taxon=self.taxon_b,
            bbox=None,
            bbox_is_validated=True,
            aspect="lateral",
            bbox_x=0.15,
            bbox_y=0.15,
            bbox_width=0.6,
            bbox_height=0.6,
        )
        self.upload_url = reverse("taxonomy_morph_alignments_upload")
        self.template_url = reverse("taxonomy_morph_alignments_template")

    def _post_file(self, filename, content_bytes, *, content_type="text/csv", dry_run=None, curator_verified=None):
        data = {"file": SimpleUploadedFile(filename, content_bytes, content_type=content_type)}
        if dry_run is not None:
            data["dry_run"] = "1" if dry_run else "0"
        if curator_verified is not None:
            data["curator_verified"] = "1" if curator_verified else "0"
        return self.client.post(self.upload_url, data, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def test_csv_dry_run_apply_update_and_idempotent_skip(self):
        self.client.force_login(self.bulk_user)
        payload = _make_csv_bytes(
            ["beetle_id", "body_part", "region", "x", "y", "not_visible", "curator_verified"],
            [
                [str(self.beetle_a.id), "Pronotum ", "Thorax", "0.52", "0.38", "false", "true"],
                [str(self.beetle_b.id), "Frons", "head", "", "", "true", "true"],
            ],
        )

        # Dry-run validates and previews counts without writing to DB
        res_dry = self._post_file("pins.csv", payload, dry_run=True)
        self.assertEqual(res_dry.status_code, 200)
        body_dry = res_dry.json()
        self.assertTrue(body_dry["success"])
        self.assertTrue(body_dry["dry_run"])
        self.assertFalse(body_dry["applied"])
        self.assertEqual(body_dry["rows_read"], 2)
        self.assertEqual(body_dry["valid_rows"], 2)
        self.assertEqual(body_dry["created"], 2)
        self.assertEqual(body_dry["updated"], 0)
        self.assertEqual(body_dry["skipped"], 0)
        self.assertEqual(body_dry["errors"], [])
        self.assertEqual(MorphPartConsensus.objects.count(), 0)

        # Apply writes both rows atomically
        res_apply = self._post_file("pins.csv", payload, dry_run=False)
        self.assertEqual(res_apply.status_code, 200)
        body_apply = res_apply.json()
        self.assertTrue(body_apply["success"])
        self.assertFalse(body_apply["dry_run"])
        self.assertTrue(body_apply["applied"])
        self.assertEqual(body_apply["created"], 2)
        self.assertEqual(body_apply["updated"], 0)
        self.assertEqual(body_apply["skipped"], 0)
        self.assertEqual(body_apply["morph_export"], {"total": 2, "consensus": 0, "curator": 2, "species": 2})

        c1 = MorphPartConsensus.objects.get(beetle_id=str(self.beetle_a.id), body_part="pronotum")
        self.assertEqual(c1.subject, "species:UP-1")
        self.assertEqual(c1.body_region, "thorax")
        self.assertAlmostEqual(c1.x, 0.52, places=6)
        self.assertAlmostEqual(c1.y, 0.38, places=6)
        self.assertEqual(c1.spread, 0.0)
        self.assertFalse(c1.not_visible)
        self.assertTrue(c1.settled)
        self.assertTrue(c1.curator_verified)
        self.assertEqual(c1.curator_id, self.bulk_user.pk)
        self.assertEqual(c1.n_pins, 1)

        c2 = MorphPartConsensus.objects.get(beetle_id=str(self.beetle_b.id), body_part="frons")
        self.assertEqual(c2.subject, "species:UP-2")
        self.assertEqual(c2.body_region, "head")
        self.assertIsNone(c2.x)
        self.assertIsNone(c2.y)
        self.assertIsNone(c2.spread)
        self.assertTrue(c2.not_visible)
        self.assertTrue(c2.settled)
        self.assertTrue(c2.curator_verified)
        self.assertEqual(c2.n_not_visible, 1)

        # Re-uploading identical CSV skips both rows cleanly
        res_repeat = self._post_file("pins.csv", payload, dry_run=False)
        self.assertEqual(res_repeat.status_code, 200)
        body_repeat = res_repeat.json()
        self.assertEqual((body_repeat["created"], body_repeat["updated"], body_repeat["skipped"]), (0, 0, 2))

        # Updating one coordinate and keeping one unchanged updates 1 and skips 1
        updated_payload = _make_csv_bytes(
            ["beetle_id", "body_part", "region", "x", "y", "not_visible", "curator_verified", "spread"],
            [
                [str(self.beetle_a.id), "pronotum", "thorax", "0.60", "0.42", "false", "true", "0.02"],
                [str(self.beetle_b.id), "frons", "head", "", "", "yes", "true", ""],
            ],
        )
        res_upd = self._post_file("pins_update.csv", updated_payload, dry_run=False)
        self.assertEqual(res_upd.status_code, 200)
        body_upd = res_upd.json()
        self.assertEqual((body_upd["created"], body_upd["updated"], body_upd["skipped"]), (0, 1, 1))
        c1.refresh_from_db()
        self.assertAlmostEqual(c1.x, 0.60, places=6)
        self.assertAlmostEqual(c1.y, 0.42, places=6)
        self.assertAlmostEqual(c1.spread, 0.02, places=6)

    def test_csv_gz_and_json_uploads_and_export_round_trip(self):
        self.client.force_login(self.bulk_user)

        # 1. Upload via .csv.gz with forgiving header aliases and default curator_verified=False
        csv_bytes = _make_csv_bytes(
            ["roi_id", "part", "pin_x_roi", "pin_y_roi", "hidden"],
            [
                [str(self.beetle_a.id), "Elytral Declivity", "0.75", "0.65", "0"],
                [str(self.beetle_b.id), "Scutellum", "", "", "1"],
            ],
        )
        gz_bytes = gzip.compress(csv_bytes)
        res_gz = self._post_file(
            "alignments.csv.gz",
            gz_bytes,
            content_type="application/gzip",
            dry_run=False,
            curator_verified=False,
        )
        self.assertEqual(res_gz.status_code, 200)
        self.assertEqual(res_gz.json()["created"], 2)

        c_decliv = MorphPartConsensus.objects.get(beetle_id=str(self.beetle_a.id), body_part="elytral declivity")
        self.assertEqual(c_decliv.body_region, "elytra")
        self.assertFalse(c_decliv.curator_verified)
        self.assertIsNone(c_decliv.curator)
        self.assertTrue(c_decliv.settled)

        c_scut = MorphPartConsensus.objects.get(beetle_id=str(self.beetle_b.id), body_part="scutellum")
        self.assertEqual(c_scut.body_region, "scutellum")
        self.assertTrue(c_scut.not_visible)
        self.assertIsNone(c_scut.x)

        # 2. Export from /game/morphology/export.csv and upload straight back -> 100% round-trip skip
        exp_csv = self.client.get(reverse("morph_game_export_csv"))
        self.assertEqual(exp_csv.status_code, 200)
        exp_csv_bytes = b"".join(exp_csv.streaming_content)
        res_rt_csv = self._post_file("export.csv", exp_csv_bytes, dry_run=False)
        self.assertEqual(res_rt_csv.status_code, 200)
        self.assertEqual(
            (res_rt_csv.json()["created"], res_rt_csv.json()["updated"], res_rt_csv.json()["skipped"]),
            (0, 0, 2),
        )

        # 3. Export from /game/morphology/export.json, modify one row, upload straight back
        exp_json = self.client.get(reverse("morph_game_export_json"))
        self.assertEqual(exp_json.status_code, 200)
        payload = json.loads(exp_json.content)
        self.assertEqual(payload["count"], 2)
        for ann in payload["annotations"]:
            if ann["body_part"] == "elytral declivity":
                ann["pin_x_roi"] = 0.80
                ann["curator_verified"] = True
        res_rt_json = self._post_file(
            "export.json",
            json.dumps(payload).encode("utf-8"),
            content_type="application/json",
            dry_run=False,
        )
        self.assertEqual(res_rt_json.status_code, 200)
        self.assertEqual(
            (res_rt_json.json()["created"], res_rt_json.json()["updated"], res_rt_json.json()["skipped"]),
            (0, 1, 1),
        )
        c_decliv.refresh_from_db()
        self.assertAlmostEqual(c_decliv.x, 0.80, places=6)
        self.assertTrue(c_decliv.curator_verified)
        self.assertEqual(c_decliv.curator_id, self.bulk_user.pk)

        # 4. Top-level JSON list upload via raw application/json body
        raw_list = [
            {
                "beetle_id": str(self.beetle_a.id),
                "body_part": "antennal club",
                "x": 0.12,
                "y": 0.18,
            }
        ]
        res_raw_json = self.client.post(
            self.upload_url,
            json.dumps(raw_list),
            content_type="application/json",
        )
        self.assertEqual(res_raw_json.status_code, 200)
        self.assertEqual(res_raw_json.json()["created"], 1)
        c_ant = MorphPartConsensus.objects.get(beetle_id=str(self.beetle_a.id), body_part="antennal club")
        self.assertEqual(c_ant.body_region, "antenna")
        self.assertTrue(c_ant.curator_verified)

    def test_region_inferred_from_knowledge_facts_and_rules_fallback(self):
        # Add a KG trait fact mapping an unusual body part to a known region
        KnowledgeFact.objects.create(
            fact_id="up-fact-1",
            subject="species:UP-1",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            target="custom_ridge.shape",
            label="elevated",
            group="custom ridge",
            region="elytra",
            in_release=True,
        )
        self.client.force_login(self.bulk_user)
        payload = _make_csv_bytes(
            ["beetle_id", "body_part", "x", "y"],
            [
                [str(self.beetle_a.id), "custom ridge", "0.45", "0.55"],
                [str(self.beetle_b.id), "protibia", "0.30", "0.70"],
                [str(self.beetle_a.id), "abdominal ventrite", "0.50", "0.80"],
            ],
        )
        res = self._post_file("infer.csv", payload, dry_run=False)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            MorphPartConsensus.objects.get(beetle_id=str(self.beetle_a.id), body_part="custom ridge").body_region,
            "elytra",
        )
        self.assertEqual(
            MorphPartConsensus.objects.get(beetle_id=str(self.beetle_b.id), body_part="protibia").body_region,
            "legs",
        )
        self.assertEqual(
            MorphPartConsensus.objects.get(beetle_id=str(self.beetle_a.id), body_part="abdominal ventrite").body_region,
            "abdomen",
        )

    def test_validation_errors_atomicity_bounds_and_truncation(self):
        self.client.force_login(self.bulk_user)
        deleted_beetle = make_beetle(image=self.img_a, taxon=self.taxon_a, bbox="validated", is_deleted=True)
        nobbox_beetle = make_beetle(image=self.img_a, taxon=self.taxon_a, bbox=None)

        mixed_rows = [
            # Valid row (edge-margin coordinate within [PIN_ROI_MIN, PIN_ROI_MAX] = [-0.05, 1.05])
            [str(self.beetle_a.id), "pronotum", "-0.02", "1.02", "false", "0.0"],
            # Invalid UUID
            ["not-a-uuid", "pronotum", "0.5", "0.5", "false", ""],
            # Unknown UUID
            [str(uuid.uuid4()), "pronotum", "0.5", "0.5", "false", ""],
            # Soft-deleted ROI
            [str(deleted_beetle.id), "pronotum", "0.5", "0.5", "false", ""],
            # ROI without bounding box
            [str(nobbox_beetle.id), "pronotum", "0.5", "0.5", "false", ""],
            # Missing body_part
            [str(self.beetle_a.id), "   ", "0.5", "0.5", "false", ""],
            # Missing x/y when not_visible=false
            [str(self.beetle_a.id), "frons", "", "0.5", "false", ""],
            # Out-of-bounds x/y (> 1.05)
            [str(self.beetle_a.id), "head", "1.20", "0.5", "false", ""],
            # Out-of-bounds negative (< -0.05)
            [str(self.beetle_a.id), "head", "-0.20", "0.5", "false", ""],
            # NaN coordinate
            [str(self.beetle_a.id), "head", "nan", "0.5", "false", ""],
            # Invalid not_visible boolean
            [str(self.beetle_a.id), "head", "0.5", "0.5", "maybe", ""],
            # Negative spread
            [str(self.beetle_a.id), "head", "0.5", "0.5", "false", "-0.1"],
            # Duplicate (beetle_id, body_part) matching row 2
            [str(self.beetle_a.id), "Pronotum", "0.4", "0.4", "false", ""],
        ]
        csv_bytes = _make_csv_bytes(["beetle_id", "body_part", "x", "y", "not_visible", "spread"], mixed_rows)

        # Dry-run returns 200 with full preview + all 12 row errors
        res_dry = self._post_file("mixed.csv", csv_bytes, dry_run=True)
        self.assertEqual(res_dry.status_code, 200)
        dry = res_dry.json()
        self.assertFalse(dry["success"])
        self.assertEqual(dry["rows_read"], 13)
        self.assertEqual(dry["valid_rows"], 1)
        self.assertEqual(dry["created"], 1)
        self.assertEqual(dry["error_count"], 12)
        self.assertEqual(len(dry["errors"]), 12)
        self.assertEqual(dry["more_errors"], 0)
        self.assertEqual(MorphPartConsensus.objects.count(), 0)

        # Apply is strictly atomic all-or-nothing: returns 400 and writes ZERO rows
        res_apply = self._post_file("mixed.csv", csv_bytes, dry_run=False)
        self.assertEqual(res_apply.status_code, 400)
        body = res_apply.json()
        self.assertFalse(body["success"])
        self.assertFalse(body["applied"])
        self.assertEqual(body["created"], 0)
        self.assertEqual(body["error_count"], 12)
        self.assertEqual(MorphPartConsensus.objects.count(), 0)

        # Truncation: 30 invalid rows -> first 25 errors returned, more_errors == 5
        many_bad = [["bad-uuid", "pronotum", "0.5", "0.5"] for _ in range(30)]
        res_many = self._post_file(
            "many_bad.csv",
            _make_csv_bytes(["beetle_id", "body_part", "x", "y"], many_bad),
            dry_run=True,
        )
        self.assertEqual(res_many.status_code, 200)
        many = res_many.json()
        self.assertEqual(many["error_count"], 30)
        self.assertEqual(len(many["errors"]), 25)
        self.assertEqual(many["more_errors"], 5)
        self.assertEqual(many["errors"][0]["row_number"], 2)
        self.assertEqual(many["errors"][-1]["row_number"], 26)

    def test_file_level_errors_and_size_limit(self):
        self.client.force_login(self.bulk_user)

        # Missing file
        res_empty = self.client.post(self.upload_url, {}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(res_empty.status_code, 400)

        # Unsupported extension
        res_ext = self._post_file("pins.xlsx", b"dummy", content_type="application/octet-stream")
        self.assertEqual(res_ext.status_code, 400)
        self.assertIn("Unsupported file type", res_ext.json()["error"])

        # Corrupt gzip
        res_bad_gz = self._post_file("broken.csv.gz", b"not-gzip-bytes", content_type="application/gzip")
        self.assertEqual(res_bad_gz.status_code, 400)
        self.assertIn("decompressed", res_bad_gz.json()["error"])

        # Malformed JSON
        res_bad_json = self._post_file("bad.json", b"{not json", content_type="application/json")
        self.assertEqual(res_bad_json.status_code, 400)

        # Missing required columns
        res_cols = self._post_file("no_cols.csv", _make_csv_bytes(["x", "y"], [["0.5", "0.5"]]))
        self.assertEqual(res_cols.status_code, 400)
        self.assertIn("required columns", res_cols.json()["error"])

        # Header-only CSV (zero rows)
        res_norows = self._post_file("empty.csv", _make_csv_bytes(["beetle_id", "body_part", "x", "y"], []))
        self.assertEqual(res_norows.status_code, 400)

        # Oversized file refused before parsing
        big_csv = _make_csv_bytes(
            ["beetle_id", "body_part", "x", "y"],
            [[str(self.beetle_a.id), "pronotum", "0.5", "0.5"]] * 10,
        )
        with override_settings(MAX_UPLOAD_SIZE_CSV=128):
            res_big = self._post_file("big.csv", big_csv)
        self.assertEqual(res_big.status_code, 400)
        self.assertIn("too large", res_big.json()["error"])
        self.assertEqual(MorphPartConsensus.objects.count(), 0)

        # Gzip decompression bomb guard
        gz_small = gzip.compress(big_csv)
        with mock.patch.object(morph_alignment_upload, "MAX_DECOMPRESSED_BYTES", 64):
            res_bomb = self._post_file("bomb.csv.gz", gz_small, content_type="application/gzip")
        self.assertEqual(res_bomb.status_code, 400)
        self.assertIn("expands beyond", res_bomb.json()["error"])

    def test_apply_rescores_existing_answers_and_clears_morph_cache(self):
        player = User.objects.create_user("morph_pin_player", password="pw")
        # Player submitted an open anatomy pin before any consensus existed (+10 open_work, pin_hit=None)
        ans = MorphGameAnswer.objects.create(
            player=player,
            question="upload-rescore-q1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id="up-f1",
            subject="species:UP-1",
            character="pronotum.sculpture",
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(self.beetle_a.id),
            shown={"format": "check_photo", "mode": "pin", "needs_pin": True},
            pin_x=0.50,
            pin_y=0.40,
            pin_hit=None,
            pin_check=False,
            choice=MorphGameAnswer.Choice.MATCH,
            picked="pin",
            paid=True,
            points_first=2.0,
            points=2.0,
            answered_at=timezone.now(),
        )
        # Seed morph_game caches to verify clear_cache() evicts them
        cache.set(morph_game.AVAILABLE_CACHE_KEY, True, 300)
        cache.set(morph_game.ELIGIBLE_POOL_CACHE_KEY, {"UP-1": []}, 300)
        cache.set(morph_game.NOT_VISIBLE_CACHE_KEY, [], 60)

        self.client.force_login(self.bulk_user)
        csv_bytes = _make_csv_bytes(
            ["beetle_id", "body_part", "region", "x", "y"],
            [[str(self.beetle_a.id), "pronotum", "thorax", "0.51", "0.41"]],
        )
        res = self._post_file("gold.csv", csv_bytes, dry_run=False)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["rescored_answers"], 1)

        # Player answer now gets pin_hit=True and retroactive +2.0 bonus (2.0 + 2.0 = 4.0 on large pronotum)
        ans.refresh_from_db()
        self.assertTrue(ans.pin_hit)
        self.assertEqual(ans.points, 4.0)
        self.assertEqual(MorphGamePlayer.objects.get(pk=player.pk).points, 4.0)
        self.assertEqual(PlayerScore.objects.get(player=player).score, 4.0)

        # Morphology caches cleared
        self.assertIsNone(cache.get(morph_game.AVAILABLE_CACHE_KEY))
        self.assertIsNone(cache.get(morph_game.ELIGIBLE_POOL_CACHE_KEY))
        self.assertIsNone(cache.get(morph_game.NOT_VISIBLE_CACHE_KEY))

    def test_batch_validation_has_zero_n_plus_1_queries(self):
        beetles = [
            make_beetle(
                image=self.img_a,
                taxon=self.taxon_a,
                bbox=None,
                bbox_is_validated=True,
                bbox_x=0.1,
                bbox_y=0.1,
                bbox_width=0.5,
                bbox_height=0.5,
            )
            for _ in range(15)
        ]
        small_csv = _make_csv_bytes(
            ["beetle_id", "body_part", "region", "x", "y"],
            [[str(b.id), "pronotum", "thorax", "0.5", "0.4"] for b in beetles[:2]],
        )
        large_csv = _make_csv_bytes(
            ["beetle_id", "body_part", "region", "x", "y"],
            [[str(b.id), "pronotum", "thorax", "0.5", "0.4"] for b in beetles],
        )

        with CaptureQueriesContext(connection) as q_small:
            r_small = morph_alignment_upload.process_upload(small_csv, filename="s.csv", user=self.bulk_user, dry_run=True)
        with CaptureQueriesContext(connection) as q_large:
            r_large = morph_alignment_upload.process_upload(large_csv, filename="l.csv", user=self.bulk_user, dry_run=True)

        self.assertEqual(r_small["created"], 2)
        self.assertEqual(r_large["created"], 15)
        self.assertEqual(len(q_small), len(q_large))

    def test_template_csv_download_format(self):
        self.client.force_login(self.bulk_user)
        res = self.client.get(self.template_url)
        self.assertEqual(res.status_code, 200)
        self.assertIn("text/csv", res["Content-Type"])
        self.assertIn("morphology_alignments_template.csv", res["Content-Disposition"])
        raw = res.content.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(raw))
        rows = list(reader)
        self.assertEqual(
            rows[0],
            ["beetle_id", "body_part", "region", "x", "y", "not_visible", "curator_verified"],
        )
        self.assertEqual(len(rows), 3)  # header + 2 example rows
        self.assertEqual(rows[1][1], "pronotum")
        self.assertEqual(rows[2][1], "frons")
        self.assertEqual(rows[2][5], "true")

    def test_permissions_and_taxonomy_data_modal_ui(self):
        sample_csv = _make_csv_bytes(
            ["beetle_id", "body_part", "region", "x", "y"],
            [[str(self.beetle_a.id), "pronotum", "thorax", "0.5", "0.4"]],
        )

        # Visitor -> 302 to login
        self.assertRedirectsToLogin(self.client.get(self.template_url))
        self.assertRedirectsToLogin(self._post_file("p.csv", sample_csv, dry_run=True))

        # Unauthorized signed-in users -> 403
        for denied_user in (self.user, self.staff, self.species_only_user, self.facts_only_user):
            with self.subTest(user=denied_user.username):
                self.client.force_login(denied_user)
                self.assertEqual(self.client.get(self.template_url).status_code, 403)
                r_post = self._post_file("p.csv", sample_csv, dry_run=True)
                self.assertEqual(r_post.status_code, 403)
                self.assertIn("error", r_post.json())

        # SPECIES-only user can open /taxonomy/data/ but does NOT see upload morphology alignments modal
        self.client.force_login(self.species_only_user)
        sp_page = self.client.get(reverse("taxonomy_data"))
        self.assertEqual(sp_page.status_code, 200)
        self.assertNotContains(sp_page, 'data-testid="open-morph-alignments-upload"')
        self.assertNotContains(sp_page, 'data-testid="morph-export-open-upload"')
        self.assertNotContains(sp_page, 'id="modal-morph-alignments-upload"')

        # BULK_FACTS, LOAD_DATA, and superuser see ONE unified Morphology alignments row opening the
        # Species-tables-style modal with the Upload alignments action inside it (no second duplicate row).
        for allowed_user in (self.bulk_user, self.load_user, self.superuser):
            with self.subTest(allowed=allowed_user.username):
                self.client.force_login(allowed_user)
                self.assertEqual(self.client.get(self.template_url).status_code, 200)
                self.assertEqual(self._post_file("p.csv", sample_csv, dry_run=True).status_code, 200)
                page = self.client.get(reverse("taxonomy_data"))
                self.assertEqual(page.status_code, 200)
                html = page.content.decode("utf-8")
                self.assertIn('data-testid="open-morph-alignments"', html)
                self.assertNotIn('data-testid="open-morph-alignments-upload"', html)
                self.assertIn('id="modal-morph-alignments"', html)
                self.assertIn('data-testid="morph-alignments-help"', html)
                self.assertIn('data-testid="morph-export-open-upload"', html)
                self.assertIn('id="modal-morph-alignments-upload"', html)
                self.assertIn('data-testid="morph-alignments-size-limit"', html)
                self.assertIn("<strong>Size limit:</strong> the file must be less than 10 MB.", html)
                self.assertIn(self.template_url, html)
                self.assertIn(self.upload_url, html)
                self.assertIn('data-testid="morph-upload-curator-verified"', html)
                self.assertIn('data-testid="morph-upload-preview-btn"', html)
                self.assertIn('data-testid="morph-upload-apply-btn"', html)
                self.assertIn('data-testid="morph-upload-columns-help"', html)
                self.assertIn('data-for="morph-alignments-file"', html)
                self.assertIn("loading-spinner loading-spinner-sm", html)
