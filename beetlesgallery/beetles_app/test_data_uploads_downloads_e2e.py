"""
Comprehensive local end-to-end integration tests for every data upload and download
workflow across Images, Taxonomy, Pathogens, AI Identification, Account -> My data,
Access CSV, and Game Settings exports, plus data-hub description standardization guards.

All tests exercise real Django views, real PIL images / ZIPs / CSVs / XLSXs,
real importers / exporters / management commands, and real HTTP responses (no mocked pipelines).
"""
import csv
import gzip
import io
import itertools
import os
import re
import uuid
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from functools import partial
from pathlib import Path
from unittest import mock

import openpyxl
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from beetlesgallery.beetles_app import (
    areas,
    knowledge_load_web,
    predictions,
)
from beetlesgallery.beetles_app.knowledge_models import KnowledgeEdit, KnowledgeLoadJob, KnowledgeUpload
from beetlesgallery.beetles_app.management.commands import process_single_upload as upload_cmd
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    Beetles,
    DownloadJob,
    ImageAsset,
    InteractionProposal,
    ModelPrediction,
    PathogenInteraction,
    PredictionUpload,
    Synonym,
    Taxon,
    UpdateBatch,
    UploadBatch,
)
from beetlesgallery.beetles_app.morph_game_models import MorphPartConsensus
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()
_shade = itertools.count(10)
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
STATIC_DOWNLOADS = Path(settings.BASE_DIR) / "beetlesgallery" / "static" / "downloads"


def _make_png_bytes(size=(32, 24)):
    n = next(_shade)
    buf = io.BytesIO()
    Image.new("RGB", size, ((n * 53) % 256, (n * 97) % 256, (n * 139) % 256)).save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg_with_gps(size=(400, 300)):
    n = next(_shade)
    img = Image.new("RGB", size, ((n * 41) % 256, (n * 83) % 256, (n * 127) % 256))
    exif = Image.Exif()
    exif[0x010F] = "TestCamera"
    exif[0x8825] = {1: "N", 2: (1.0, 2.0, 3.0)}
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _make_csv_bytes(rows, fieldnames=None):
    cols = fieldnames or list(dict.fromkeys(k for row in rows for k in row))
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _make_zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _quiet_command(*args, **kwargs):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        call_command(*args, stdout=io.StringIO(), stderr=io.StringIO(), **kwargs)


def _stream_bytes(response):
    return b"".join(response.streaming_content) if getattr(response, "streaming", False) else response.content


def _grant_user(username, *area_keys):
    user = User.objects.create_user(username, password="pw")
    AreaGrant.objects.bulk_create([AreaGrant(user=user, area=key) for key in area_keys])
    return user


# =========================================================================
# 1. IMAGES FULL LIFECYCLE E2E
# =========================================================================
class ImagesUploadDownloadUpdateE2ETests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        lock_path = os.path.join(self.media_root, "upload_pipeline.lock")
        self.enterContext(
            mock.patch.object(
                upload_cmd,
                "upload_pipeline_lock",
                partial(upload_cmd.upload_pipeline_lock, lock_path),
            )
        )
        self.taxon_a = make_taxon(
            valid_species_id="1001",
            scientific_name="Ips typographus",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
        )
        self.taxon_b = make_taxon(
            valid_species_id="2002",
            scientific_name="Xyleborus affinis",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )
        self.syn_a = Synonym.objects.create(
            taxon=self.taxon_a,
            name_id="SYN-1001",
            described_scientific_name="Bostrichus typographus",
        )
        self.uploader = _grant_user("e2e_uploader", areas.UPLOAD, areas.UPDATE, areas.DOWNLOAD, areas.DETAILS, areas.MY_DATA)
        self.other_user = _grant_user("e2e_other", areas.DOWNLOAD, areas.DETAILS, areas.MY_DATA)

    def test_static_templates_have_expected_headers_and_safe_defaults(self):
        upload_csv = (STATIC_DOWNLOADS / "beetles_upload_template.csv").read_text(encoding="utf-8-sig")
        update_csv = (STATIC_DOWNLOADS / "beetles_update_template.csv").read_text(encoding="utf-8-sig")

        up_reader = csv.DictReader(io.StringIO(upload_csv))
        for col in ("full_path_at_import", "alias_id", "aspect", "depicts_valid_name_id", "specimen_sex"):
            self.assertIn(col, up_reader.fieldnames)
        up_rows = list(up_reader)
        self.assertGreaterEqual(len(up_rows), 1)
        self.assertNotIn(None, up_rows[0])

        upd_reader = csv.DictReader(io.StringIO(update_csv))
        for col in ("record_id", "image_id", "alias_id", "aspect", "label_source", "label_source_detail"):
            self.assertIn(col, upd_reader.fieldnames)
        upd_rows = list(upd_reader)
        self.assertGreaterEqual(len(upd_rows), 2)
        for row in upd_rows:
            self.assertNotIn(None, row)
            self.assertEqual(row["is_validated"], "")
            self.assertEqual(row["bbox_is_validated"], "")

    def test_images_upload_download_all_four_modes_detail_and_update_lifecycle(self):
        # --- Step A: Direct CSV + ZIP upload (AJAX keep_messages_for_reload) ---
        img1_bytes = _make_png_bytes((40, 30))
        img2_bytes = _make_png_bytes((44, 32))
        csv_rows = [
            {
                "full_path_at_import": "field/namibia_01.png",
                "alias_id": "00123",
                "aspect": "dorsal",
                "depicts_valid_name_id": "1001",
                "depicts_described_name_id": "SYN-1001",
                "collection_country": "NA",
                "specimen_sex": "Female",
                "photographer": "A. Collector",
                "bbox_x": "0.1",
                "bbox_y": "0.1",
                "bbox_width": "0.5",
                "bbox_height": "0.5",
                "bbox_is_validated": "true",
            },
        ]
        self.client.force_login(self.uploader)
        with mock.patch("beetlesgallery.beetles_app.views.process_upload_task") as task:
            resp = self.client.post(
                reverse("upload"),
                {
                    "next": reverse("images_data"),
                    "csv_file": SimpleUploadedFile("direct.csv", _make_csv_bytes(csv_rows), content_type="text/csv"),
                    "zip": SimpleUploadedFile("direct.zip", _make_zip_bytes({"field/namibia_01.png": img1_bytes})),
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"reload": True})
        batch1 = UploadBatch.objects.get(original_filename="direct.csv")
        task.delay.assert_called_once_with(batch1.id)

        _quiet_command("process_single_upload", id=str(batch1.id))
        batch1.refresh_from_db()
        self.assertEqual(batch1.status, UploadBatch.Status.IMPORTED, batch1.error_message)

        beetle1 = Beetles.objects.select_related("image_asset", "taxon").get(alias_id="00123")
        self.assertEqual(beetle1.image_asset.added_by, self.uploader)
        self.assertEqual(beetle1.image_asset.upload_batch, batch1)
        self.assertFalse(beetle1.image_asset.is_validated)
        self.assertFalse(beetle1.bbox_is_validated)
        self.assertEqual(beetle1.collection_country, "NA")
        self.assertEqual(beetle1.alias_id, "00123")
        self.assertEqual(beetle1.specimen_sex, "f")
        self.assertEqual(beetle1.depicts_described_name_id, "SYN-1001")
        self.assertEqual(beetle1.taxon, self.taxon_a)

        # --- Step B: Chunked ZIP upload + CSV ---
        chunk_zip = _make_zip_bytes({"batch2/second.png": img2_bytes})
        upload_id = str(uuid.uuid4())
        mid = len(chunk_zip) // 2
        for offset, piece in ((0, chunk_zip[:mid]), (mid, chunk_zip[mid:])):
            ch_res = self.client.post(
                reverse("upload_chunk"),
                {
                    "upload_id": upload_id,
                    "offset": offset,
                    "total": len(chunk_zip),
                    "chunk": SimpleUploadedFile("chunk", piece),
                },
            )
            self.assertEqual(ch_res.status_code, 200)

        csv_rows_2 = [
            {
                "full_path_at_import": "batch2/second.png",
                "alias_id": "00456",
                "aspect": "lateral",
                "depicts_valid_name_id": "2002",
                "collection_country": "Peru",
                "specimen_sex": "M",
            }
        ]
        with mock.patch("beetlesgallery.beetles_app.views.process_upload_task"):
            res2 = self.client.post(
                reverse("upload"),
                {
                    "csv_file": SimpleUploadedFile("chunked.csv", _make_csv_bytes(csv_rows_2), content_type="text/csv"),
                    "zip_upload_id": upload_id,
                    "zip_total": len(chunk_zip),
                    "zip_name": "chunked.zip",
                },
            )
        self.assertEqual(res2.status_code, 302)
        batch2 = UploadBatch.objects.get(original_filename="chunked.csv")
        _quiet_command("process_single_upload", id=str(batch2.id))
        batch2.refresh_from_db()
        self.assertEqual(batch2.status, UploadBatch.Status.IMPORTED, batch2.error_message)
        beetle2 = Beetles.objects.get(alias_id="00456")
        self.assertEqual(beetle2.specimen_sex, "m")

        # --- Step C: Invalid specimen_sex and unknown described_name_id rejected during validation ---
        for label, bad_row, expected_msg in (
            ("invalid sex", {"full_path_at_import": "bad1.png", "specimen_sex": "unknown_sex"}, "Invalid sex"),
            (
                "unknown synonym",
                {"full_path_at_import": "bad2.png", "depicts_described_name_id": "NO-SUCH-SYN"},
                "depicts_described_name_id",
            ),
        ):
            with self.subTest(case=label):
                img_name = bad_row["full_path_at_import"]
                with mock.patch("beetlesgallery.beetles_app.views.process_upload_task"):
                    self.client.post(
                        reverse("upload"),
                        {
                            "csv_file": SimpleUploadedFile(f"{label}.csv", _make_csv_bytes([bad_row])),
                            "zip": SimpleUploadedFile(f"{label}.zip", _make_zip_bytes({img_name: _make_png_bytes()})),
                        },
                    )
                bad_batch = UploadBatch.objects.get(original_filename=f"{label}.csv")
                _quiet_command("process_single_upload", id=str(bad_batch.id))
                bad_batch.refresh_from_db()
                self.assertEqual(bad_batch.status, UploadBatch.Status.REJECTED)
                self.assertIn(expected_msg, bad_batch.error_message)

        # --- Step D: All 4 download combinations + private media gating ---
        combos = [
            ("ids", "package", {"selection_mode": "ids", "selected_ids": f"{beetle1.id},{beetle2.id}", "download_type": "package"}),
            ("ids", "metadata_only", {"selection_mode": "ids", "selected_ids": str(beetle1.id), "download_type": "metadata_only"}),
            ("query", "package", {"selection_mode": "query", "q": "Ips", "download_type": "package"}),
            ("query", "metadata_only", {"selection_mode": "query", "q": "Xyleborus", "download_type": "metadata_only"}),
        ]
        downloaded_csv_text = None
        for mode, kind, post_data in combos:
            with self.subTest(mode=mode, kind=kind):
                with mock.patch("beetlesgallery.beetles_app.views.build_downloads_task"):
                    dl_resp = self.client.post(reverse("start_batch_download"), post_data)
                self.assertRedirects(dl_resp, reverse("data_management"), fetch_redirect_response=False)
                job = DownloadJob.objects.order_by("-created_at").first()
                _quiet_command("build_downloads", job=str(job.id))
                job.refresh_from_db()
                self.assertEqual(job.status, DownloadJob.Status.READY, job.error_message)
                self.assertTrue(bool(job.csv_file))
                self.assertEqual(bool(job.zip_file), kind == "package")

                # Owner can download CSV (and ZIP when package) with private, no-store + Vary: Cookie
                csv_resp = self.client.get(job.csv_file.url)
                self.assertEqual(csv_resp.status_code, 200)
                self.assertEqual(csv_resp["Cache-Control"], "private, no-store")
                self.assertIn("Cookie", csv_resp.get("Vary", ""))
                csv_text = _stream_bytes(csv_resp).decode("utf-8")
                parsed_rows = list(csv.DictReader(io.StringIO(csv_text)))
                self.assertGreaterEqual(len(parsed_rows), 1)
                for col in ("original_filename", "aspect", "label_source", "alias_id"):
                    self.assertIn(col, parsed_rows[0])

                if mode == "ids" and kind == "package":
                    downloaded_csv_text = csv_text
                    by_alias = {r["alias_id"]: r for r in parsed_rows}
                    self.assertEqual(by_alias["00123"]["original_filename"], "namibia_01.png")
                    self.assertEqual(by_alias["00123"]["aspect"], "dorsal")
                    self.assertEqual(by_alias["00123"]["collection_country"], "NA")

                if kind == "package":
                    zip_resp = self.client.get(job.zip_file.url)
                    self.assertEqual(zip_resp.status_code, 200)
                    self.assertEqual(zip_resp["Cache-Control"], "private, no-store")
                    self.assertIn("Cookie", zip_resp.get("Vary", ""))
                    with zipfile.ZipFile(io.BytesIO(_stream_bytes(zip_resp))) as zf:
                        self.assertGreaterEqual(len(zf.namelist()), 1)

                # Other user and anonymous are strictly forbidden (403 + no-store)
                self.client.force_login(self.other_user)
                other_res = self.client.get(job.csv_file.url)
                self.assertEqual(other_res.status_code, 403)
                self.assertEqual(other_res["Cache-Control"], "no-store")
                if kind == "package":
                    self.assertEqual(self.client.get(job.zip_file.url).status_code, 403)

                self.client.logout()
                anon_res = self.client.get(job.csv_file.url)
                self.assertEqual(anon_res.status_code, 403)
                self.assertEqual(anon_res["Cache-Control"], "no-store")

                self.client.force_login(self.uploader)

        # --- Step E: Specimen Detail original image download + gating ---
        detail_res = self.client.get(reverse("beetle_detail", args=[beetle1.id]))
        self.assertEqual(detail_res.status_code, 200)
        orig_url = beetle1.image_asset.image_file.url
        self.assertIn(f'href="{orig_url}" download', detail_res.content.decode())
        orig_res = self.client.get(orig_url)
        self.assertEqual(orig_res.status_code, 200)
        self.assertEqual(_stream_bytes(orig_res), img1_bytes)
        self.assertIn("private", orig_res["Cache-Control"])

        self.client.logout()
        self.assertEqual(self.client.get(orig_url).status_code, 403)
        self.client.force_login(self.uploader)

        # --- Step F: Edit downloaded CSV -> upload via /updates/ -> process_single_update ---
        dl_rows = list(csv.DictReader(io.StringIO(downloaded_csv_text)))
        edit_rows = []
        for row in dl_rows:
            if row["record_id"] == str(beetle1.id):
                row["collection_country"] = ""  # blank keeps "NA"
                row["depicts_described_name_id"] = "CLEAR"  # CLEAR empties optional field
                row["specimen_sex"] = "M"  # normalized to "Male"
                row["label_source"] = "expert"
                row["label_source_detail"] = "Dr. E2E"
                row["update_notes"] = "E2E round-trip edit"
                edit_rows.append(row)
        self.assertEqual(len(edit_rows), 1)
        edited_bytes = _make_csv_bytes(edit_rows, fieldnames=list(dl_rows[0].keys()))

        with mock.patch("beetlesgallery.beetles_app.views.process_update_task") as upd_task:
            upd_resp = self.client.post(
                reverse("update_upload"),
                {"csv_file": SimpleUploadedFile("roundtrip_update.csv", edited_bytes, content_type="text/csv")},
            )
        self.assertEqual(upd_resp.status_code, 302)
        upd_batch = UpdateBatch.objects.get(original_filename="roundtrip_update.csv")
        upd_task.delay.assert_called_once_with(upd_batch.id)
        _quiet_command("process_single_update", id=str(upd_batch.id))
        upd_batch.refresh_from_db()
        self.assertEqual(upd_batch.status, UpdateBatch.Status.APPLIED, upd_batch.error_message)

        beetle1.refresh_from_db()
        self.assertEqual(beetle1.collection_country, "NA")
        self.assertIsNone(beetle1.depicts_described_name_id)
        self.assertEqual(beetle1.specimen_sex, "Male")
        self.assertEqual(beetle1.label_source, "expert")
        self.assertEqual(beetle1.label_source_detail, "Dr. E2E")

        # Invalid updates: unknown valid_name_id, invalid sex, and soft-deleted record
        beetle2.delete()
        bad_edit_rows = []
        for row in dl_rows:
            if row["record_id"] == str(beetle1.id):
                bad_edit_rows.append({**row, "depicts_valid_name_id": "NO-SUCH-SPECIES"})
                bad_edit_rows.append({**row, "specimen_sex": "larva"})
            elif row["record_id"] == str(beetle2.id):
                bad_edit_rows.append({**row, "collection_country": "Chile"})
        for idx, bad_row in enumerate(bad_edit_rows):
            with mock.patch("beetlesgallery.beetles_app.views.process_update_task"):
                self.client.post(
                    reverse("update_upload"),
                    {"csv_file": SimpleUploadedFile(f"bad_upd_{idx}.csv", _make_csv_bytes([bad_row], fieldnames=list(dl_rows[0].keys())))},
                )
            b = UpdateBatch.objects.get(original_filename=f"bad_upd_{idx}.csv")
            _quiet_command("process_single_update", id=str(b.id))
            b.refresh_from_db()
            self.assertEqual(b.status, UpdateBatch.Status.APPLY_FAILED)

        # --- Step G: stream_updates returns expires_at and honors explicit tracked IDs ---
        old_dl = DownloadJob.objects.filter(requested_by=self.uploader, status=DownloadJob.Status.READY).first()
        # Age finished_at past the 5-minute cutoff to simulate a long-backgrounded tab
        DownloadJob.objects.filter(pk=old_dl.pk).update(finished_at=timezone.now() - timedelta(hours=2))
        ev_res = self.client.get(reverse("stream_updates"), {"download_ids": str(old_dl.id)})
        self.assertEqual(ev_res.status_code, 200)
        payload = ev_res.json()
        key = f"download_{old_dl.id}"
        self.assertIn(key, payload)
        self.assertEqual(payload[key]["status"], "ready")
        self.assertTrue(payload[key]["expires_at"])

    def test_download_builder_accounting_distinct_images_preflight_and_missing_file_warning(self):
        from beetlesgallery.beetles_app.management.commands.build_downloads import Command as BuildDownloadsCommand

        img = make_image(image_file="originals/aa/bb/test_multi.png")
        orig_path = Path(self.media_root) / img.image_file.name
        orig_path.parent.mkdir(parents=True, exist_ok=True)
        orig_path.write_bytes(b"X" * 1000)

        # 5 ROIs sharing ONE image -> estimated size should be ~1000 bytes, not 5000 bytes!
        rois = [make_beetle(image=img, bbox="unvalidated") for _ in range(5)]
        cmd = BuildDownloadsCommand()
        est, sampled, avg = cmd._estimate_total_bytes(Beetles.objects.filter(pk__in=[r.pk for r in rois]))
        self.assertEqual(sampled, 1)
        self.assertEqual(avg, 1000)
        self.assertEqual(est, 1000)

        # Preflight max_records sets total_requested before saving
        job_over = DownloadJob.objects.create(
            requested_by=self.uploader,
            selection_mode="ids",
            include_images=True,
            status=DownloadJob.Status.PENDING,
        )
        job_over.set_ids([str(r.id) for r in rois])
        job_over.save(update_fields=["selected_ids_json"])
        with self.settings(DOWNLOAD_MAX_RECORDS=2):
            _quiet_command("build_downloads", job=str(job_over.id))
        job_over.refresh_from_db()
        self.assertEqual(job_over.status, DownloadJob.Status.FAILED)
        self.assertEqual(job_over.total_requested, 5)

        # Missing original file records warning note in job.error_message instead of silently swallowing
        orig_path.unlink()
        job_missing = DownloadJob.objects.create(
            requested_by=self.uploader,
            selection_mode="ids",
            include_images=True,
            status=DownloadJob.Status.PENDING,
        )
        job_missing.set_ids([str(rois[0].id)])
        job_missing.save(update_fields=["selected_ids_json"])
        _quiet_command("build_downloads", job=str(job_missing.id))
        job_missing.refresh_from_db()
        self.assertEqual(job_missing.status, DownloadJob.Status.READY)
        self.assertIn("omitted from the ZIP", job_missing.error_message)


# =========================================================================
# 2. TAXONOMY FULL LIFECYCLE E2E
# =========================================================================
class TaxonomyUploadDownloadE2ETests(PageBehaviourCase):
    SPECIES_HEADER = (
        "valid_species_id,scientificName,scientificNameAuthority,subfamily,tribe,subtribe,"
        "genus,species,subspecies,authority,authorityYear,originalGenus"
    )
    NAMES_HEADER = (
        "name_id,name_valid_species_id,describedScientificName,describedScientificNameAuthority,"
        "name_genus,name_species,name_subspecies,name_authority,name_year"
    )

    def test_species_reference_csv_upload_archive_and_validate_before_overwrite(self):
        self.client.force_login(self.superuser)
        v1_species = (
            f"{self.SPECIES_HEADER}\n"
            '10,Ips typographus,"Linnaeus, 1758",Scolytinae,Ipini,,Ips,typographus,,Linnaeus,1758,Bostrichus\n'
        ).encode("utf-8-sig")
        v2_species = (
            f"{self.SPECIES_HEADER}\n"
            '10,Ips typographus,"Linnaeus, 1758",Scolytinae,Ipini,,Ips,typographus,,Linnaeus,1758,Bostrichus\n'
            '20,Xyleborus affinis,"Eichhoff, 1868",Scolytinae,Xyleborini,,Xyleborus,affinis,,Eichhoff,1868,Xyleborus\n'
        ).encode("utf-8-sig")
        v1_names = (
            f"{self.NAMES_HEADER}\n"
            '100,10,Bostrichus typographus,"Linnaeus, 1758",Bostrichus,typographus,,Linnaeus,1758\n'
        ).encode("utf-8-sig")
        v2_names = (
            f"{self.NAMES_HEADER}\n"
            '100,10,Bostrichus typographus,"Linnaeus, 1758",Bostrichus,typographus,,Linnaeus,1758\n'
            '200,20,Tomicus affinis,"Eichhoff, 1868",Tomicus,affinis,,Eichhoff,1868\n'
        ).encode("utf-8-sig")

        # 1. Initial uploads succeed and live downloads work
        with redirect_stdout(io.StringIO()):
            r1 = self.client.post(reverse("admin_valid_species"), {"csv_file": SimpleUploadedFile("vs1.csv", v1_species)})
            r2 = self.client.post(reverse("admin_described_names"), {"csv_file": SimpleUploadedFile("dn1.csv", v1_names)})
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(Taxon.objects.count(), 1)
        self.assertEqual(Synonym.objects.count(), 1)

        # 2. Second uploads with label archive the previous CSVs and replace live files
        with redirect_stdout(io.StringIO()):
            self.client.post(
                reverse("admin_valid_species"),
                {"csv_file": SimpleUploadedFile("vs2.csv", v2_species), "label": "spring-2026"},
            )
            self.client.post(
                reverse("admin_described_names"),
                {"csv_file": SimpleUploadedFile("dn2.csv", v2_names), "label": "spring-2026"},
            )
        self.assertEqual(Taxon.objects.count(), 2)
        self.assertEqual(Synonym.objects.count(), 2)

        # Check live downloads return v2 bytes
        live_vs = _stream_bytes(self.client.get(reverse("download_taxonomy_ref")))
        live_dn = _stream_bytes(self.client.get(reverse("download_described_names_ref")))
        self.assertEqual(live_vs, v2_species)
        self.assertEqual(live_dn, v2_names)

        # Check archive files exist, include label, and are downloadable
        _, vs_archives = default_storage.listdir("reference/archive/valid_species")
        _, dn_archives = default_storage.listdir("reference/archive/described_names")
        self.assertEqual(len(vs_archives), 1)
        self.assertEqual(len(dn_archives), 1)
        self.assertIn("spring-2026", vs_archives[0])
        self.assertEqual(
            _stream_bytes(self.client.get(reverse("download_taxonomy_archive", args=["valid_species", vs_archives[0]]))),
            v1_species,
        )
        self.assertEqual(
            _stream_bytes(self.client.get(reverse("download_taxonomy_archive", args=["described_names", dn_archives[0]]))),
            v1_names,
        )
        # Path traversal including backslash is rejected
        self.assertEqual(
            self.client.get(reverse("download_taxonomy_archive", args=["valid_species", r"..\valid_species.csv"])).status_code,
            404,
        )

        # 3. Malformed CSV fails rebuild AND leaves live download untouched!
        with redirect_stdout(io.StringIO()):
            self.client.post(
                reverse("admin_valid_species"),
                {"csv_file": SimpleUploadedFile("broken.csv", b"wrong_col\nfoo\n")},
            )
            self.client.post(
                reverse("admin_described_names"),
                {"csv_file": SimpleUploadedFile("broken_syn.csv", b"wrong_col\nfoo\n")},
            )
        self.assertEqual(Taxon.objects.count(), 2)
        self.assertEqual(Synonym.objects.count(), 2)
        self.assertEqual(_stream_bytes(self.client.get(reverse("download_taxonomy_ref"))), v2_species)
        self.assertEqual(_stream_bytes(self.client.get(reverse("download_described_names_ref"))), v2_names)

    def test_bulk_facts_chunked_csvgz_upload_and_spreadsheet_roundtrip(self):
        make_taxon(
            valid_species_id="1733",
            scientific_name="Ips typographus",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
        )
        self.client.force_login(self.superuser)

        # 1. Chunked .csv.gz upload -> POST /taxonomy/load/ -> run_load_job -> species facts.csv
        edge_csv = (
            "taxon_id,predicate,value,source_doi,source_citation,source_year\n"
            'species:1733,has_host,Picea abies,10.1000/e2e-host,"Author, 2025. Host notes.",2025\n'
        ).encode("utf-8")
        gz_bytes = gzip.compress(edge_csv)
        upload_id = str(uuid.uuid4())
        ch_res = self.client.post(
            reverse("upload_chunk"),
            {
                "upload_id": upload_id,
                "offset": 0,
                "total": len(gz_bytes),
                "chunk": SimpleUploadedFile("chunk", gz_bytes),
            },
        )
        self.assertEqual(ch_res.status_code, 200)

        with mock.patch("beetlesgallery.beetles_app.tasks.load_knowledge_release_task.delay") as delay:
            load_res = self.client.post(
                reverse("knowledge_load"),
                {
                    "version": "e2e-v1",
                    "data_file_upload_id": upload_id,
                    "data_file_total": len(gz_bytes),
                    "data_file_name": "facts_e2e.csv.gz",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(load_res.status_code, 200)
        load_data = load_res.json()
        self.assertTrue(load_data["success"])
        job_id = load_data["job_id"]
        delay.assert_called_once_with(job_id)

        knowledge_load_web.run_load_job(job_id)
        status_res = self.client.get(reverse("knowledge_load_status", args=[job_id]))
        self.assertEqual(status_res.status_code, 200)
        st = status_res.json()
        self.assertTrue(st["finished"])
        self.assertEqual(st["status"], KnowledgeLoadJob.Status.DONE)
        self.assertGreaterEqual(st["facts_loaded"], 1)

        sp_csv_res = self.client.get(reverse("species_csv", args=["1733"]))
        self.assertEqual(sp_csv_res.status_code, 200)
        sp_rows = list(csv.DictReader(io.StringIO(_stream_bytes(sp_csv_res).decode("utf-8-sig"))))
        self.assertTrue(any("Picea abies" in str(r.values()) for r in sp_rows), sp_rows)

        # 2. Bulk update facts spreadsheet round-trip: GET sheet.csv -> edit -> POST -> apply -> changes.csv
        sheet_res = self.client.get(reverse("facts_sheet"), {"taxon": "Ips typographus"})
        self.assertEqual(sheet_res.status_code, 200)
        sheet_text = _stream_bytes(sheet_res).decode("utf-8-sig")
        sheet_reader = csv.DictReader(io.StringIO(sheet_text))
        sheet_rows = list(sheet_reader)
        self.assertGreaterEqual(len(sheet_rows), 1)

        target_row = next(r for r in sheet_rows if r.get("what") == "Picea abies")
        target_row["what"] = "Pinus sylvestris"
        target_row["note"] = "Updated host in E2E"
        edited_sheet = _make_csv_bytes(sheet_rows, fieldnames=sheet_reader.fieldnames)

        bulk_res = self.client.post(
            reverse("facts_bulk"),
            {"file": SimpleUploadedFile("edited_facts.csv", edited_sheet, content_type="text/csv")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(bulk_res.status_code, 200)
        self.assertTrue(bulk_res.json()["success"])
        upload = KnowledgeUpload.objects.order_by("-pk").first()

        apply_res = self.client.post(reverse("facts_upload", args=[upload.pk]), {"do": "apply"})
        self.assertEqual(apply_res.status_code, 302)
        self.assertTrue(
            KnowledgeEdit.objects.filter(
                subject="species:1733",
                status=KnowledgeEdit.Status.ACCEPTED,
                after__label="Pinus sylvestris",
            ).exists()
        )
        # Live species facts.csv reflects the applied correction
        sp_csv_after = _stream_bytes(self.client.get(reverse("species_csv", args=["1733"]))).decode("utf-8-sig")
        self.assertIn("Pinus sylvestris", sp_csv_after)

        changes_res = self.client.get(reverse("changes_csv"))
        self.assertEqual(changes_res.status_code, 200)
        changes_text = _stream_bytes(changes_res).decode("utf-8-sig")
        self.assertIn("Pinus sylvestris", changes_text)

    def test_morphology_alignments_export_edit_and_upload_roundtrip(self):
        taxon = make_taxon(valid_species_id="555", scientific_name="Morphus testus", genus="Morphus", species="testus")
        img = make_image(is_validated=True, image_width=800, image_height=600)
        roi = make_beetle(
            image=img,
            taxon=taxon,
            bbox=None,
            bbox_is_validated=True,
            aspect="dorsal",
            bbox_x=0.1,
            bbox_y=0.2,
            bbox_width=0.5,
            bbox_height=0.5,
        )
        MorphPartConsensus.objects.create(
            beetle_id=str(roi.id),
            subject=f"species:{taxon.valid_species_id}",
            body_part="pronotum",
            body_region="thorax",
            x=0.25,
            y=0.35,
            spread=0.01,
            curator_verified=True,
            settled=True,
        )
        self.client.force_login(self.superuser)

        # Export CSV and JSON
        csv_res = self.client.get(reverse("morph_game_export_csv"))
        json_res = self.client.get(reverse("morph_game_export_json"))
        self.assertEqual(csv_res.status_code, 200)
        self.assertEqual(json_res.status_code, 200)

        exp_json = json_res.json()
        self.assertEqual(len(exp_json["annotations"]), 1)

        csv_text = _stream_bytes(csv_res).decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(csv_text))
        rows = list(reader)
        self.assertEqual(len(rows), 1)
        rows[0]["pin_x_roi"] = "0.42"
        rows[0]["pin_y_roi"] = "0.58"
        edited_bytes = _make_csv_bytes(rows, fieldnames=reader.fieldnames)

        # Dry-run preview does not save
        dry_res = self.client.post(
            reverse("taxonomy_morph_alignments_upload"),
            {"file": SimpleUploadedFile("morph.csv", edited_bytes), "dry_run": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(dry_res.status_code, 200)
        self.assertEqual(dry_res.json()["updated"], 1)
        self.assertFalse(dry_res.json()["applied"])
        self.assertAlmostEqual(MorphPartConsensus.objects.get(beetle_id=str(roi.id)).x, 0.25, places=3)

        # Real apply updates DB and re-export reflects new coordinates
        apply_res = self.client.post(
            reverse("taxonomy_morph_alignments_upload"),
            {"file": SimpleUploadedFile("morph.csv", edited_bytes), "dry_run": "0"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(apply_res.status_code, 200)
        self.assertTrue(apply_res.json()["applied"])

        re_export = self.client.get(reverse("morph_game_export_json")).json()
        self.assertAlmostEqual(re_export["annotations"][0]["pin_x_roi"], 0.42, places=3)
        self.assertAlmostEqual(re_export["annotations"][0]["pin_y_roi"], 0.58, places=3)


# =========================================================================
# 3. PATHOGENS FULL LIFECYCLE E2E
# =========================================================================
class PathogensUploadDownloadE2ETests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        make_taxon(valid_species_id="1733", scientific_name="Ips typographus", genus="Ips", species="typographus")
        self.existing = PathogenInteraction.objects.create(
            beetle_host="Ips typographus",
            beetle_host_id="1733",
            pathogen="Beauveria bassiana",
            category="Fungi",
            ecological_relationship="pathogen",
            country_or_region="Germany",
            source="Old, 2020",
            year="2020",
            title="Old paper (2020)",
            record_number="1",
            origin=PathogenInteraction.Origin.DATASET,
        )

    def test_interactions_export_upload_download_csv_xlsx_and_proposals(self):
        self.client.force_login(self.superuser)

        # 1. Export current interactions CSV
        exp_res = self.client.get(reverse("interactions_export"))
        self.assertEqual(exp_res.status_code, 200)
        exp_text = _stream_bytes(exp_res).decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(exp_text))
        rows = list(reader)
        self.assertEqual(len(rows), 1)

        # Modify existing row + add NEW row
        rows[0]["country_or_region"] = "Austria"
        new_row = {col: "" for col in reader.fieldnames}
        new_row.update({
            "record_id": "NEW",
            "beetle_host": "Ips typographus",
            "pathogen": "Metarhizium anisopliae",
            "category": "Fungi",
            "ecological_relationship": "pathogen",
            "country_or_region": "Poland",
            "source": "New, 2026",
            "year": "2026",
            "title": "New paper (2026)",
        })
        rows.append(new_row)

        up_res = self.client.post(
            reverse("upload_interactions"),
            {"csv_file": SimpleUploadedFile("interactions_edit.csv", _make_csv_bytes(rows, fieldnames=reader.fieldnames))},
        )
        self.assertEqual(up_res.status_code, 200)
        self.assertContains(up_res, "Saved interactions_edit.csv")
        self.assertEqual(PathogenInteraction.objects.count(), 2)

        # 2. Download dataset.csv and workbook.xlsx and verify both records appear
        ds_res = self.client.get(reverse("interactions_download", args=["dataset", "csv"]))
        self.assertEqual(ds_res.status_code, 200)
        ds_rows = list(csv.DictReader(io.StringIO(ds_res.content.decode("utf-8-sig"))))
        self.assertEqual(len(ds_rows), 2)
        by_pathogen = {r["pathogens"]: r for r in ds_rows}
        self.assertEqual(by_pathogen["Beauveria bassiana"]["country or region"], "Austria")
        self.assertEqual(by_pathogen["Metarhizium anisopliae"]["country or region"], "Poland")

        wb_res = self.client.get(reverse("interactions_download", args=["workbook", "xlsx"]))
        self.assertEqual(wb_res.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(wb_res.content))
        self.assertEqual(wb.sheetnames, ["Dataset", "Beetle Hosts", "References"])
        self.assertEqual(wb["Dataset"].max_row, 3)  # header + 2 rows
        self.assertEqual(wb["Beetle Hosts"].max_row, 2)  # header + 1 host
        self.assertEqual(wb["References"].max_row, 3)  # header + 2 citations

        # 3. Initial file download works
        init_res = self.client.get(reverse("interactions_initial_file"))
        self.assertEqual(init_res.status_code, 200)
        self.assertIn("record_id,records_id", init_res.content.decode("utf-8-sig"))

        # 4. Upload interaction proposals
        proposal_csv = (
            "beetle_name,partner_name,category,relationship,source_doi,source_title,evidence,evidence_location,score,collector\n"
            "Ips typographus,Nosema typographi,Microsporidia,parasite,10.1000/prop1,Test Study,Infected beetles observed.,abstract,0.92,e2e-bot\n"
        ).encode("utf-8")
        prop_res = self.client.post(
            reverse("upload_interaction_proposals"),
            {"csv_file": SimpleUploadedFile("props.csv", proposal_csv, content_type="text/csv")},
        )
        self.assertEqual(prop_res.status_code, 200)
        self.assertContains(prop_res, "Loaded props.csv")
        self.assertEqual(InteractionProposal.objects.count(), 1)

    def test_staff_tools_menu_visible_to_proposals_only_user_and_export_js_guards_zero_rows(self):
        proposer = _grant_user("e2e_proposer", areas.PATHOGENS_VIEW, areas.PATHOGENS_PROPOSALS)
        self.client.force_login(proposer)
        html = self.client.get(reverse("interactions_preview")).content.decode("utf-8")
        self.assertIn('data-testid="interaction-staff-tools"', html)
        self.assertIn(reverse("upload_interaction_proposals"), html)
        self.assertNotIn(reverse("upload_interactions"), html)
        self.assertIn('"Beetle Host IDs"', html)
        self.assertIn('"full text"', html)
        self.assertIn("No records match the current filters to export.", html)
        self.assertNotIn("if (filtered && filtered.length > 0)", html)


# =========================================================================
# 4. AI IDENTIFICATION & MODEL PREDICTIONS FULL LIFECYCLE E2E
# =========================================================================
class AiIdentifyAndPredictionsE2ETests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.taxon = make_taxon(
            valid_species_id="2210",
            scientific_name="Xyleborus affinis",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )

    def test_classify_keep_image_sets_owner_unvalidated_and_strips_gps_exif(self):
        self.client.force_login(self.user)
        jpg_with_gps = _make_jpeg_with_gps()
        with Image.open(io.BytesIO(jpg_with_gps)) as raw_im:
            self.assertIn(0x8825, raw_im.getexif())

        fake_ai = {
            "status": "success",
            "model_used": "ibbi-e2e",
            "class_names": ["Xyleborus affinis"],
            "detections": [{"box": [20, 20, 200, 180], "score": 0.92, "label": "Xyleborus_affinis", "probs": [0.92]}],
        }
        with mock.patch("beetlesgallery.beetles_app.classify_assist.call_classifier", return_value=fake_ai):
            res = self.client.post(
                reverse("tool_classify"),
                {"image": SimpleUploadedFile("gps_beetle.jpg", jpg_with_gps, content_type="image/jpeg")},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["saved"], "saved")

        asset = ImageAsset.objects.get()
        self.assertEqual(asset.added_by, self.user)
        self.assertFalse(asset.is_validated)
        saved_path = Path(self.media_root) / asset.image_file.name
        self.assertTrue(saved_path.exists())
        with Image.open(saved_path) as saved_im:
            self.assertNotIn(0x8825, saved_im.getexif())

    def test_predictions_template_ajax_upload_run_and_private_media_block(self):
        predictor = _grant_user("e2e_predictor", areas.PREDICTIONS)
        roi = make_beetle()
        tpl_header = (STATIC_DOWNLOADS / "predictions_upload_template.csv").read_text(encoding="utf-8-sig").strip().split(",")
        row = {col: "" for col in tpl_header}
        row.update({
            "record_id": str(roi.id),
            "valid_species_id": self.taxon.valid_species_id,
            "confidence": "0.89",
            "model_name": "ibbi-e2e",
            "model_version": "2026-12",
        })
        csv_bytes = _make_csv_bytes([row], fieldnames=tpl_header)

        self.client.force_login(predictor)
        with mock.patch("beetlesgallery.beetles_app.tasks.import_predictions_task.delay") as delay, \
                self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse("upload_predictions"),
                {"csv_file": SimpleUploadedFile("preds.csv", csv_bytes, content_type="text/csv")},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(res.status_code, 200)
        job = PredictionUpload.objects.get()
        delay.assert_called_once_with(str(job.id))

        # Raw /media/prediction_uploads/... MUST be blocked (403 + no-store) for everyone!
        raw_url = job.file.url
        for who in (None, predictor, self.superuser):
            self.client.logout()
            if who is not None:
                self.client.force_login(who)
            blocked = self.client.get(raw_url)
            self.assertEqual(blocked.status_code, 403, (raw_url, who))
            self.assertEqual(blocked["Cache-Control"], "no-store")

        self.client.force_login(predictor)
        predictions.run_upload(job.id)
        st = self.client.get(reverse("upload_predictions_status", args=[job.id])).json()
        self.assertTrue(st["done"])
        self.assertTrue(st["result"]["ok"])
        self.assertEqual(ModelPrediction.objects.filter(roi=roi, model_name="ibbi-e2e").count(), 1)


# =========================================================================
# 5. ACCOUNT -> MY DATA, ACCESS CSV & GAME SETTINGS EXPORTS E2E
# =========================================================================
class AccountAndGameExportsE2ETests(PageBehaviourCase):
    def test_my_data_shows_failed_upload_details_without_file_and_scopes_tables_by_area(self):
        # Failed UploadBatch with error_message only (no error_report_file) still renders Details button
        UploadBatch.objects.create(
            uploaded_by=self.superuser,
            original_filename="broken_upload.csv",
            status=UploadBatch.Status.REJECTED,
            error_message="Missing required columns: ['full_path_at_import']",
        )
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("data_management")).content.decode("utf-8")
        self.assertIn("broken_upload.csv", html)
        self.assertIn("viewText(", html)
        self.assertIn('data-testid="ai-data-link"', html)

        # UPLOAD-only user without update history sees My uploads but NOT My updates
        upload_only = _grant_user("e2e_up_only", areas.MY_DATA, areas.UPLOAD)
        self.client.force_login(upload_only)
        up_html = self.client.get(reverse("data_management")).content.decode("utf-8")
        self.assertIn("My uploads", up_html)
        self.assertNotIn("My updates", up_html)

        # UPDATE-only user without upload history sees My updates but NOT My uploads
        update_only = _grant_user("e2e_upd_only", areas.MY_DATA, areas.UPDATE)
        self.client.force_login(update_only)
        upd_html = self.client.get(reverse("data_management")).content.decode("utf-8")
        self.assertNotIn("My uploads", upd_html)
        self.assertIn("My updates", upd_html)

    def test_access_who_has_what_csv_and_game_settings_csv_exports(self):
        # Access CSV: superuser gets valid CSV, non-superuser is redirected/denied
        self.client.force_login(self.user)
        self.assertRedirectsToLogin(self.client.get(reverse("access_csv")))
        self.client.force_login(self.superuser)
        acc_res = self.client.get(reverse("access_csv"))
        self.assertEqual(acc_res.status_code, 200)
        acc_rows = list(csv.reader(io.StringIO(acc_res.content.decode("utf-8-sig"))))
        self.assertGreaterEqual(len(acc_rows), 2)

        # Game settings CSV exports: GAME_ADMIN gets 200 valid CSVs, non-admin gets 404
        game_admin = _grant_user("e2e_game_admin", areas.GAME_ADMIN)
        for kind in ("labels", "players", "skills"):
            with self.subTest(kind=kind):
                self.client.force_login(self.user)
                self.assertEqual(self.client.get(reverse("game_export", args=[kind])).status_code, 404)
                self.client.force_login(game_admin)
                res = self.client.get(reverse("game_export", args=[kind]))
                self.assertEqual(res.status_code, 200)
                self.assertIn("text/csv", res["Content-Type"])
                rows = list(csv.reader(io.StringIO(res.content.decode("utf-8"))))
                self.assertGreaterEqual(len(rows), 1)
                self.assertTrue(rows[0])


# =========================================================================
# 6. DESCRIPTION STANDARDIZATION GUARD TESTS
# =========================================================================
class DataHubDescriptionStandardizationTests(SimpleTestCase):
    DATA_TEMPLATES = (
        "images_data.html",
        "taxonomy_data.html",
        "upload_predictions.html",
        "data_management.html",
        "knowledge_load.html",
        "fact_bulk.html",
        "fact_changes.html",
        "upload_interactions.html",
        "upload_interaction_proposals.html",
        "includes/bulk_facts_columns_help.html",
        "includes/bulk_update_facts_columns_help.html",
        "includes/species_tables_columns_help.html",
    )

    def test_hub_titles_page_intros_size_limits_and_standardized_copy(self):
        img = (TEMPLATES / "images_data.html").read_text(encoding="utf-8")
        tax = (TEMPLATES / "taxonomy_data.html").read_text(encoding="utf-8")
        ai = (TEMPLATES / "upload_predictions.html").read_text(encoding="utf-8")
        load = (TEMPLATES / "knowledge_load.html").read_text(encoding="utf-8")
        bulk = (TEMPLATES / "fact_bulk.html").read_text(encoding="utf-8")
        changes = (TEMPLATES / "fact_changes.html").read_text(encoding="utf-8")
        inter = (TEMPLATES / "upload_interactions.html").read_text(encoding="utf-8")
        preview = (TEMPLATES / "interactions_preview.html").read_text(encoding="utf-8")

        # Standardized H1s & page intros across all 3 data hubs
        self.assertIn('<h1 class="page-title">Image data</h1>', img)
        self.assertIn('<h1 class="page-title">Taxonomy data</h1>', tax)
        self.assertIn('<h1 class="page-title">AI data</h1>', ai)
        self.assertIn("morphology alignments", tax.lower())
        self.assertIn("identification key logic rules", ai.lower())

        # Consistent "Size limit:" amber callout wording across upload modals & fallback
        self.assertEqual(img.count("<strong>Size limit:</strong>"), 2)
        self.assertEqual(tax.count("<strong>Size limit:</strong>"), 4)
        self.assertNotIn("Max file size:", tax)
        self.assertIn("<strong>Size limit:</strong>", ai)
        self.assertIn("<strong>Size limit:</strong>", load)
        self.assertIn("knowledge_load_example_csv", load)

        # Updated copy fixes
        self.assertIn("unvalidated", img)
        self.assertIn("Bulk validate", img)
        bulk_help = (TEMPLATES / "includes/bulk_update_facts_columns_help.html").read_text(encoding="utf-8")
        self.assertIn("bulk_update_facts_columns_help.html", tax)
        self.assertIn("bulk_update_facts_columns_help.html", bulk)
        self.assertIn("<code>page</code>: optional page", bulk_help)
        self.assertIn(">Edit history<", changes)
        self.assertIn("Template with sample row", inter)
        self.assertNotIn("Blank template", inter)
        self.assertIn("parasite-beetle", preview)
        self.assertNotIn("parasite\u2013beetle", preview)

        # Updated areas.py switch labels/descriptions and parallel Bulk upload / Bulk update naming
        self.assertEqual(areas.BY_KEY[areas.LOAD_DATA].label, "Bulk upload facts")
        self.assertIn("Bulk upload facts", tax)
        self.assertIn("Bulk update facts", tax)
        self.assertNotIn("Upload bulk facts", tax)
        self.assertIn("Bulk upload facts", load)
        self.assertNotIn("Upload bulk facts", load)
        self.assertIn("morphology alignment", areas.BY_KEY[areas.TAXONOMY_DOWNLOAD].description.lower())
        self.assertIn("morphology alignment", areas.BY_KEY[areas.BULK_FACTS].description.lower())

    def test_no_prose_em_dashes_en_dashes_or_spaced_hyphens_in_data_templates(self):
        # Strip <script>, <style>, HTML comments, and Django comments before scanning visible prose
        strip_blocks = re.compile(r"<(script|style)\b[^>]*>.*?</\1>|<!--.*?-->|\{#.*?#\}", re.S | re.I)
        strip_tags = re.compile(r"<[^>]+>|\{\%.*?\%\}|\{\{.*?\}\}", re.S)

        for name in self.DATA_TEMPLATES:
            src = (TEMPLATES / name).read_text(encoding="utf-8")
            prose = strip_tags.sub(" ", strip_blocks.sub(" ", src))
            with self.subTest(template=name):
                self.assertNotIn("\u2014", prose, f"Prose em-dash found in {name}")
                self.assertNotIn("\u2013", prose, f"Prose en-dash found in {name}")
                self.assertNotIn("&mdash;", prose, f"Prose &mdash; found in {name}")
                self.assertNotIn("&ndash;", prose, f"Prose &ndash; found in {name}")
                self.assertIsNone(re.search(r"\S - \S", prose), f"Prose spaced hyphen found in {name}")


class BulkUploadColumnGuidesTests(PageBehaviourCase):
    """Every bulk upload and update form across the site must document its CSV columns and formatting rules."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.superuser)

    def test_every_bulk_upload_and_update_page_explains_columns_and_formatting(self):
        # 1. Images -> Data (Upload new images + Update metadata)
        img_html = self.client.get(reverse("images_data")).content.decode("utf-8")
        self.assertIn('id="modal-field-definitions"', img_html)
        self.assertIn("Formatting rules:", img_html)
        for col in ("full_path_at_import", "record_id", "image_id", "alias_id", "aspect", "bbox_x", "is_validated"):
            self.assertIn(col, img_html)

        # 2. Taxonomy -> Data (Bulk upload facts, Bulk update facts, Species tables, Morphology alignments)
        tax_html = self.client.get(reverse("taxonomy_data")).content.decode("utf-8")
        for testid in (
            "bulk-facts-columns-help",
            "bulk-update-columns-help",
            "species-tables-columns-help",
            "species-upload-columns-help",
            "morph-upload-columns-help",
        ):
            self.assertIn(f'data-testid="{testid}"', tax_html)
        # All 16 bulk update facts columns + Excel formatting note
        for col in (
            "action", "fact_id", "taxon_id", "taxon", "kind", "what", "how", "group",
            "sex", "source", "citation", "page", "note", "works", "statement", "check",
        ):
            self.assertIn(f"<code>{col}</code>", tax_html)
        self.assertIn("4.5 to 5", tax_html)
        # All 12 valid_species.csv + 9 described_names.csv headers documented in both modals
        for col in (
            "valid_species_id", "scientificName", "scientificNameAuthority", "subfamily", "tribe",
            "subtribe", "genus", "species", "subspecies", "authority", "authorityYear", "originalGenus",
            "name_id", "name_valid_species_id", "describedScientificName", "describedScientificNameAuthority",
            "name_genus", "name_species", "name_subspecies", "name_authority", "name_year",
        ):
            self.assertIn(f"<code>{col}</code>", tax_html)
        self.assertIn("data-species-table-panel", tax_html)

        # 3. Standalone Bulk upload facts fallback (/taxonomy/data/load/) and Bulk update facts (/taxonomy/bulk/)
        load_html = self.client.post(reverse("knowledge_load"), {"version": ""}).content.decode("utf-8")
        self.assertIn('data-testid="bulk-facts-columns-help"', load_html)
        for col in ("taxon_id", "taxon_name", "predicate", "value", "source_doi"):
            self.assertIn(f"<code>{col}</code>", load_html)

        bulk_html = self.client.post(reverse("facts_bulk"), {}).content.decode("utf-8")
        self.assertIn('data-testid="bulk-update-columns-help"', bulk_html)
        self.assertIn("Formatting rules:", bulk_html)
        for col in ("action", "fact_id", "taxon_id", "what", "how", "group", "source", "citation", "page", "note"):
            self.assertIn(f"<code>{col}</code>", bulk_html)

        # 4. AI -> Data (Model predictions)
        pred_html = self.client.get(reverse("upload_predictions")).content.decode("utf-8")
        self.assertIn('id="modal-prediction-columns"', pred_html)
        self.assertIn("Formatting rules:", pred_html)
        for col in (
            "record_id", "valid_species_id", "confidence", "top_k",
            "subfamily_confidence", "tribe_confidence", "genus_confidence",
        ):
            self.assertIn(col, pred_html)

        # 5. Pathogens -> Upload/update interactions (all 19 EXPORT_COLUMNS documented)
        inter_html = self.client.get(reverse("upload_interactions")).content.decode("utf-8")
        self.assertIn('data-testid="interactions-columns-help"', inter_html)
        for col in (
            "record_id", "records_id", "beetle_host", "beetle_host_id", "pathogen", "category",
            "ecological_relationship", "country_or_region", "organism_source", "infection_site",
            "identification_method", "validation_type", "experimental_conditions",
            "source", "year", "title", "doi_or_full_text", "full_text_status", "origin",
        ):
            self.assertIn(col, inter_html)

        # 6. Pathogens -> Proposed interactions
        prop_html = self.client.get(reverse("upload_interaction_proposals")).content.decode("utf-8")
        self.assertIn('data-testid="proposals-columns-help"', prop_html)
        for col in (
            "beetle_name", "beetle_valid_species_id", "partner_name", "category", "relationship",
            "source_doi", "source_url", "source_id", "source_title", "source_authors",
            "source_journal", "source_year", "source_db", "open_access",
            "evidence", "evidence_location", "score", "collector",
        ):
            self.assertIn(col, prop_html)

        # 7. Admin fallback species reference upload tools
        vs_html = self.client.get(reverse("admin_valid_species")).content.decode("utf-8")
        self.assertIn('data-testid="required-headers"', vs_html)
        self.assertIn("Formatting rules:", vs_html)
        self.assertIn("unique stable ID", vs_html)

        dn_html = self.client.get(reverse("admin_described_names")).content.decode("utf-8")
        self.assertIn('data-testid="required-headers"', dn_html)
        self.assertIn("Formatting rules:", dn_html)
        self.assertIn("unique ID for each synonym", dn_html)
