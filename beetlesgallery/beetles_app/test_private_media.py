"""The media folder is served to anyone, so files that must stay private are refused even if they end up in it."""
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.test import RequestFactory, TestCase

from beetlesgallery import urls
from beetlesgallery.beetles_app.models import DownloadJob, UpdateBatch, UploadBatch

User = get_user_model()


class PrivateMediaTests(TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "db_full_backup.sql").write_text("-- dump")
        (self.root / "thumbs").mkdir()
        (self.root / "thumbs" / "beetle.jpg").write_bytes(b"jpg")
        (self.root / ".env").write_text("SECRET=1")

        self.owner = User.objects.create_user("media-owner", password="pw")
        self.other = User.objects.create_user("media-other", password="pw")
        self.superuser = User.objects.create_superuser("media-super", password="pw")

    def write(self, rel_path, data=b"secret"):
        full = self.root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(data)

    def get(self, path, user=None):
        req = RequestFactory().get(f"/media/{path}")
        req.user = user if user is not None else AnonymousUser()
        return urls.media_serve_with_cache(req, path, document_root=self.root)

    def test_a_database_dump_is_never_served(self):
        for path in ("db_full_backup.sql", "DB.SQL", "a/b/dump.sql.gz", "x.dump", "worker.log", ".env", "a/.git/config"):
            res = self.client.get(f"/media/{path}")
            self.assertEqual(res.status_code, 404, path)
        for path in ("db_full_backup.sql", ".env"):   # files that are there
            with self.assertRaises(Http404):
                self.get(path)

    def test_images_are_still_served(self):
        res = self.get("thumbs/beetle.jpg")
        self.assertEqual(res.status_code, 200)
        self.assertIn("max-age", res["Cache-Control"])
        self.assertIsNone(urls.PRIVATE_MEDIA.search("display/2026/10/beetle_1.sql_notes.jpg"))

    def test_download_results_are_gated_to_owner_or_superuser_with_no_store(self):
        csv_rel = "downloads/results/2026/12/beetles_job.csv"
        zip_rel = "downloads/results/2026/12/beetles_job.zip"
        self.write(csv_rel, b"record_id\n1\n")
        self.write(zip_rel, b"PK\x03\x04zipdata")
        DownloadJob.objects.create(
            requested_by=self.owner,
            selection_mode="ids",
            status=DownloadJob.Status.READY,
            csv_file=csv_rel,
            zip_file=zip_rel,
        )

        for rel in (csv_rel, zip_rel):
            for denied_user in (None, self.other):
                res = self.get(rel, user=denied_user)
                self.assertEqual(res.status_code, 403, (rel, denied_user))
                self.assertEqual(res["Cache-Control"], "no-store", rel)
                self.assertIn("Cookie", res.get("Vary", ""), rel)

            for allowed_user in (self.owner, self.superuser):
                res = self.get(rel, user=allowed_user)
                self.assertEqual(res.status_code, 200, (rel, allowed_user))
                self.assertEqual(res["Cache-Control"], "private, no-store", rel)
                self.assertIn("Cookie", res.get("Vary", ""), rel)
                b"".join(res.streaming_content)

    def test_error_logs_and_update_reports_are_owner_only_and_raw_staging_is_blocked(self):
        err_rel = "upload_error_logs/import_errors_1.txt"
        rej_err_rel = "uploads/rejected/2026/12/batch_errors.txt"
        raw_upload_rel = "uploads/staging/2026/12/batch.csv"
        upd_report_rel = "updates/reports/2026/12/u1/report.txt"
        raw_update_rel = "updates/staging/2026/12/u1.csv"
        pred_rel = "prediction_uploads/preds.csv"
        tmp_rel = "tmp_uploads/part.bin"
        dl_tmp_rel = "downloads/tmp/abc/beetles.zip"

        for rel in (err_rel, rej_err_rel, raw_upload_rel, upd_report_rel, raw_update_rel, pred_rel, tmp_rel, dl_tmp_rel):
            self.write(rel, b"data")

        UploadBatch.objects.create(
            uploaded_by=self.owner,
            original_filename="b.csv",
            file=raw_upload_rel,
            error_report_file=err_rel,
        )
        UploadBatch.objects.create(
            uploaded_by=self.owner,
            original_filename="b2.csv",
            file="uploads/rejected/2026/12/batch.csv",
            error_report_file=rej_err_rel,
        )
        UpdateBatch.objects.create(
            uploaded_by=self.owner,
            original_filename="u.csv",
            file=raw_update_rel,
            report_file=upd_report_rel,
        )

        # Owner can read their own error logs and update report with private, no-store
        for rel in (err_rel, rej_err_rel, upd_report_rel):
            res = self.get(rel, user=self.owner)
            self.assertEqual(res.status_code, 200, rel)
            self.assertEqual(res["Cache-Control"], "private, no-store", rel)
            self.assertIn("Cookie", res.get("Vary", ""), rel)
            b"".join(res.streaming_content)

            for denied in (None, self.other):
                r2 = self.get(rel, user=denied)
                self.assertEqual(r2.status_code, 403, (rel, denied))
                self.assertEqual(r2["Cache-Control"], "no-store", rel)
                self.assertIn("Cookie", r2.get("Vary", ""), rel)

        # Raw upload/update staging files are forbidden to non-superusers (even the uploader)
        for rel in (raw_upload_rel, raw_update_rel):
            for denied in (None, self.owner, self.other):
                r = self.get(rel, user=denied)
                self.assertEqual(r.status_code, 403, (rel, denied))
                self.assertEqual(r["Cache-Control"], "no-store", rel)

        # Raw prediction_uploads, tmp_uploads, downloads/tmp are blocked for everyone including superuser
        for rel in (pred_rel, tmp_rel, dl_tmp_rel):
            for user in (None, self.owner, self.other, self.superuser):
                r = self.get(rel, user=user)
                self.assertEqual(r.status_code, 403, (rel, user))
                self.assertEqual(r["Cache-Control"], "no-store", rel)
                self.assertIn("Cookie", r.get("Vary", ""), rel)
