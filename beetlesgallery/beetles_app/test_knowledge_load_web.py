"""
Loading bulk taxonomy facts (.csv / .csv.gz) and legacy knowledge-graph release ZIPs from the website:
access control, shared private dot-folder under MEDIA_ROOT blocked with HTTP 404, strict ZIP validation,
direct validation + immediate background queueing, cleanup, and concurrency lock.
Uses only tiny made-up rows (never real knowledge-graph data).
"""
import csv
import gzip
import io
import stat
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.urls import reverse

from beetlesgallery import urls as project_urls
from beetlesgallery.beetles_app import areas, knowledge_load, knowledge_load_web
from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeFact, KnowledgeLoadJob, KnowledgeRelease
from beetlesgallery.beetles_app.test_knowledge import small_release
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon


def _table_gz_bytes(rows):
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        text = io.TextIOWrapper(gz, encoding="utf-8", newline="")
        if rows:
            writer = csv.DictWriter(text, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        else:
            text.write("id\n")
        text.flush()
    return buf.getvalue()


def make_release_zip(tables=None, extra_members=None, omit=()):
    """Build an in-memory flat ZIP of made-up .csv.gz tables."""
    data = small_release() if tables is None else tables
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for table in knowledge_load.TABLES:
            if table in omit:
                continue
            zf.writestr(f"{table}.csv.gz", _table_gz_bytes(data.get(table, [])))
        for name, content in (extra_members or {}).items():
            zf.writestr(name, content)
    return buf.getvalue()


def uploaded_zip(raw_bytes, name="release.zip"):
    return SimpleUploadedFile(name, raw_bytes, content_type="application/zip")


class KnowledgeLoadWebTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(override_settings(KNOWLEDGE_UPLOAD_DIR=self.tmp.name))
        self.loader = self._make_loader("loader_user")
        make_taxon(valid_species_id="T-1", scientific_name="Testus unus", genus="Testus",
                   tribe="Testini", subfamily="Testinae")
        make_taxon(valid_species_id="T-2", scientific_name="Testus duo", genus="Testus",
                   tribe="Testini", subfamily="Testinae")

    def _make_loader(self, username):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user(username, password="pw")
        AreaGrant.objects.create(user=user, area=areas.LOAD_DATA)
        return user

    def test_access_control_and_admin_only_switch(self):
        self.assertNotIn(areas.LOAD_DATA, areas.requestable())
        url = reverse("knowledge_load")
        self.assertRedirectsToLogin(self.client.get(url))

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 403)

        AreaGrant.objects.create(user=self.user, area=areas.BULK_FACTS)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 403)

        expected = reverse("taxonomy_data") + "#upload-bulk-facts"
        self.client.force_login(self.loader)
        self.assertRedirects(self.client.get(url), expected, fetch_redirect_response=False)

        self.client.force_login(self.superuser)
        self.assertRedirects(self.client.get(url), expected, fetch_redirect_response=False)

    def test_private_upload_dir_is_outside_media_root(self):
        """Staged uploads live in the shared MEDIA_ROOT/.knowledge_uploads dot-folder blocked with HTTP 404."""
        with override_settings(KNOWLEDGE_UPLOAD_DIR=None):
            private_dir = knowledge_load_web.private_upload_dir().resolve()
        media_root = Path(settings.MEDIA_ROOT).resolve()
        self.assertEqual(private_dir, (media_root / ".knowledge_uploads").resolve())
        self.assertTrue(private_dir.is_relative_to(media_root))
        self.assertTrue(private_dir.name.startswith("."))

        probe = private_dir / "probe.csv"
        probe.write_text("x", encoding="utf-8")
        self.addCleanup(lambda: probe.unlink(missing_ok=True))

        self.assertEqual(self.client.get("/media/.knowledge_uploads/probe.csv").status_code, 404)
        with self.assertRaises(Http404):
            project_urls.media_serve_with_cache(
                RequestFactory().get("/media/.knowledge_uploads/probe.csv"),
                ".knowledge_uploads/probe.csv",
                document_root=media_root,
            )

    def test_security_rejections_and_cleanup(self):
        self.client.force_login(self.loader)
        bad_cases = [
            ("not-a-zip", b"hello world"),
            ("nested-folder", make_release_zip(extra_members={"data/facts.csv.gz": b"x"})),
            ("traversal", make_release_zip(extra_members={"../facts.csv.gz": b"x"})),
            ("unexpected-file", make_release_zip(extra_members={"extra.txt": b"nope"})),
            ("missing-table", make_release_zip(omit=("descriptions",))),
        ]
        for label, payload in bad_cases:
            with self.subTest(case=label):
                resp = self.client.post(reverse("knowledge_load"), {
                    "version": "v1.0",
                    "zip_file": uploaded_zip(payload),
                })
                self.assertEqual(resp.status_code, 400)
                self.assertContains(resp, 'data-testid="load-error"', status_code=400)
                self.assertEqual(list(Path(self.tmp.name).iterdir()), [])
                self.assertFalse(KnowledgeLoadJob.objects.exists())

        # Symlink inside ZIP is rejected
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            info = zipfile.ZipInfo("facts.csv.gz")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
        resp = self.client.post(reverse("knowledge_load"), {
            "version": "v1.0",
            "zip_file": uploaded_zip(buf.getvalue()),
        })
        self.assertContains(resp, 'data-testid="load-error"', status_code=400)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

        # Unpacked size budget is enforced
        with override_settings(KNOWLEDGE_MAX_UNPACKED_BYTES=50):
            resp = self.client.post(reverse("knowledge_load"), {
                "version": "v1.0",
                "zip_file": uploaded_zip(make_release_zip()),
            })
        self.assertContains(resp, "size limit", status_code=400)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_legacy_stage_and_discard_deletes_staged_zip(self):
        """Backwards-compatible stage_upload + load_discard endpoint still cleans up staged files."""
        self.client.force_login(self.loader)
        job = knowledge_load_web.stage_upload(
            uploaded_zip(make_release_zip(omit=("descriptions",))), "v1.0", self.loader
        )
        self.assertEqual(job.status, KnowledgeLoadJob.Status.CHECKED)
        self.assertFalse(job.summary["ok"])
        zip_file = Path(job.zip_path)
        self.assertTrue(zip_file.is_file())

        resp = self.client.post(reverse("knowledge_load_discard", args=[job.id]))
        self.assertRedirects(resp, reverse("taxonomy_data") + "#upload-bulk-facts", fetch_redirect_response=False)
        job.refresh_from_db()
        self.assertEqual(job.status, KnowledgeLoadJob.Status.DISCARDED)
        self.assertEqual(job.zip_path, "")
        self.assertFalse(zip_file.exists())

    def test_direct_zip_upload_queues_immediately_loads_and_status_hides_paths(self):
        self.client.force_login(self.loader)
        with mock.patch("beetlesgallery.beetles_app.tasks.load_knowledge_release_task.delay") as delay_mock:
            resp = self.client.post(
                reverse("knowledge_load"),
                {"version": "v1.0", "zip_file": uploaded_zip(make_release_zip())},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["success"])
        job = KnowledgeLoadJob.objects.get(pk=payload["job_id"])
        delay_mock.assert_called_once_with(str(job.id))
        zip_file = Path(job.zip_path)
        self.assertTrue(zip_file.is_file())
        self.assertEqual(job.status, KnowledgeLoadJob.Status.QUEUED)

        # Status endpoint never leaks server path
        status_resp = self.client.get(reverse("knowledge_load_status", args=[job.id]))
        self.assertEqual(status_resp.status_code, 200)
        status_payload = status_resp.json()
        self.assertEqual(status_payload["status"], KnowledgeLoadJob.Status.QUEUED)
        self.assertNotIn("zip_path", status_payload)
        self.assertNotIn(self.tmp.name, status_resp.content.decode())

        # Run worker task
        knowledge_load_web.run_load_job(job.id)
        job.refresh_from_db()
        self.assertEqual(job.status, KnowledgeLoadJob.Status.DONE)
        self.assertEqual(job.uploaded_by, self.loader)
        self.assertIsNotNone(job.started_at)
        self.assertIsNotNone(job.finished_at)
        self.assertGreater(job.facts_loaded, 0)
        self.assertEqual(job.zip_path, "")
        self.assertFalse(zip_file.exists())
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])
        self.assertTrue(KnowledgeRelease.objects.filter(version="v1.0").exists())
        self.assertTrue(KnowledgeFact.objects.filter(in_release=True).exists())

    def test_concurrency_guard_refuses_second_load_while_active(self):
        KnowledgeLoadJob.objects.create(
            version="v0.9", original_filename="running.zip",
            status=KnowledgeLoadJob.Status.LOADING, uploaded_by=self.loader,
        )
        self.client.force_login(self.loader)
        resp = self.client.post(
            reverse("knowledge_load"),
            {"version": "v1.0", "zip_file": uploaded_zip(make_release_zip())},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], knowledge_load_web.PUBLIC_ERROR_MESSAGES["busy"])
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

        job = knowledge_load_web.stage_upload(uploaded_zip(make_release_zip()), "v1.0", self.loader)
        with self.assertRaises(knowledge_load_web.CheckError):
            knowledge_load_web.start_load_job(job.id)
        job.refresh_from_db()
        self.assertEqual(job.status, KnowledgeLoadJob.Status.CHECKED)
