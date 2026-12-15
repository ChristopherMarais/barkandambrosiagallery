"""
Loading a knowledge-graph release ZIP from the website (S5): access control, private storage outside MEDIA_ROOT,
strict ZIP validation, check-first summary without DB writes, background load with cleanup, and concurrency lock.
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
from django.test import override_settings
from django.urls import reverse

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

        self.client.force_login(self.loader)
        self.assertEqual(self.client.get(url).status_code, 200)

        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_private_upload_dir_is_outside_media_root(self):
        with override_settings(KNOWLEDGE_UPLOAD_DIR=None):
            private_dir = knowledge_load_web.private_upload_dir().resolve()
        media_root = Path(settings.MEDIA_ROOT).resolve()
        self.assertFalse(private_dir.is_relative_to(media_root))

    def test_security_rejections_and_cleanup(self):
        self.client.force_login(self.loader)
        bad_cases = [
            ("not-a-zip", b"hello world"),
            ("nested-folder", make_release_zip(extra_members={"data/facts.csv.gz": b"x"})),
            ("traversal", make_release_zip(extra_members={"../facts.csv.gz": b"x"})),
            ("unexpected-file", make_release_zip(extra_members={"extra.txt": b"nope"})),
        ]
        for label, payload in bad_cases:
            with self.subTest(case=label):
                resp = self.client.post(reverse("knowledge_load"), {
                    "version": "v1.0",
                    "zip_file": uploaded_zip(payload),
                })
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, 'data-testid="load-error"')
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
        self.assertContains(resp, 'data-testid="load-error"')
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

        # Unpacked size budget is enforced
        with override_settings(KNOWLEDGE_MAX_UNPACKED_BYTES=50):
            resp = self.client.post(reverse("knowledge_load"), {
                "version": "v1.0",
                "zip_file": uploaded_zip(make_release_zip()),
            })
        self.assertContains(resp, "size limit")
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_check_first_shows_summary_without_touching_database_and_discard_deletes_zip(self):
        self.client.force_login(self.loader)
        resp = self.client.post(reverse("knowledge_load"), {
            "version": "v1.0",
            "zip_file": uploaded_zip(make_release_zip(omit=("descriptions",))),
        })
        self.assertRedirects(resp, reverse("knowledge_load"))
        self.assertFalse(KnowledgeRelease.objects.exists())
        self.assertFalse(KnowledgeFact.objects.exists())

        job = KnowledgeLoadJob.objects.get()
        self.assertEqual(job.status, KnowledgeLoadJob.Status.CHECKED)
        self.assertTrue(Path(job.zip_path).is_file())

        page = self.client.get(reverse("knowledge_load")).content.decode()
        self.assertIn('data-testid="checked-release"', page)
        self.assertIn('data-testid="missing-tables-warning"', page)
        self.assertIn("descriptions", page)
        self.assertNotIn('data-testid="start-load-btn"', page)

        # Discard deletes the private ZIP file
        zip_file = Path(job.zip_path)
        resp = self.client.post(reverse("knowledge_load_discard", args=[job.id]))
        self.assertRedirects(resp, reverse("knowledge_load"))
        job.refresh_from_db()
        self.assertEqual(job.status, KnowledgeLoadJob.Status.DISCARDED)
        self.assertEqual(job.zip_path, "")
        self.assertFalse(zip_file.exists())

    def test_full_check_start_and_load_flow_and_status_hides_paths(self):
        self.client.force_login(self.loader)
        resp = self.client.post(reverse("knowledge_load"), {
            "version": "v1.0",
            "zip_file": uploaded_zip(make_release_zip()),
        })
        self.assertRedirects(resp, reverse("knowledge_load"))
        job = KnowledgeLoadJob.objects.get()
        zip_file = Path(job.zip_path)
        self.assertTrue(zip_file.is_file())

        page = self.client.get(reverse("knowledge_load")).content.decode()
        self.assertIn('data-testid="start-load-btn"', page)

        with mock.patch("beetlesgallery.beetles_app.tasks.load_knowledge_release_task.delay") as delay_mock:
            resp = self.client.post(reverse("knowledge_load_start", args=[job.id]))
        self.assertRedirects(resp, reverse("knowledge_load"))
        delay_mock.assert_called_once_with(str(job.id))

        # Status endpoint never leaks server path
        status_resp = self.client.get(reverse("knowledge_load_status", args=[job.id]))
        self.assertEqual(status_resp.status_code, 200)
        payload = status_resp.json()
        self.assertEqual(payload["status"], KnowledgeLoadJob.Status.QUEUED)
        self.assertNotIn("zip_path", payload)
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

        # Re-checking the same version warns that it was already loaded
        self.client.post(reverse("knowledge_load"), {
            "version": "v1.0",
            "zip_file": uploaded_zip(make_release_zip()),
        })
        page = self.client.get(reverse("knowledge_load")).content.decode()
        self.assertIn('data-testid="already-loaded-warning"', page)

    def test_concurrency_guard_refuses_second_load_while_active(self):
        KnowledgeLoadJob.objects.create(
            version="v0.9", original_filename="running.zip",
            status=KnowledgeLoadJob.Status.LOADING, uploaded_by=self.loader,
        )
        job = knowledge_load_web.stage_upload(uploaded_zip(make_release_zip()), "v1.0", self.loader)
        with self.assertRaises(knowledge_load_web.CheckError):
            knowledge_load_web.start_load_job(job.id)
        job.refresh_from_db()
        self.assertEqual(job.status, KnowledgeLoadJob.Status.CHECKED)

