"""
The metadata download has an original_filename column: the image's file name when it was first uploaded (no
folders), so a contributor can find his own images. It is read-only: an update made from a download still works.
"""
import csv
import io
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.management.commands.build_downloads import original_filename
from beetlesgallery.beetles_app.models import DownloadJob, UpdateBatch
from beetlesgallery.beetles_app.test_pipeline_update import fresh
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image


class OriginalFilenameTests(SimpleTestCase):
    def test_only_the_file_name_is_kept(self):
        for path, name in [("C:\\Users\\someone\\beetles\\IMG_001.JPG", "IMG_001.JPG"),
                           ("folder_1/sub/image_001.jpg", "image_001.jpg"),
                           ("plain.tif", "plain.tif"), ("", ""), (None, "")]:
            with self.subTest(path=path):
                self.assertEqual(original_filename(path), name)


class DownloadColumnTests(PageBehaviourCase):
    def build(self, *beetles):
        job = DownloadJob.objects.create(requested_by=self.staff, selection_mode="ids", include_images=False)
        job.set_ids([str(b.id) for b in beetles])
        job.save()
        call_command("build_downloads", job=str(job.id), stdout=io.StringIO(), stderr=io.StringIO())
        job.refresh_from_db()
        self.assertEqual(job.status, DownloadJob.Status.READY, job.error_message)
        with job.csv_file.open("rb") as fh:
            return fh.read()

    def test_download_has_the_file_name_without_folders(self):
        beetle = make_beetle(image=make_image(full_path_at_import="C:\\Users\\someone\\beetles\\IMG_001.JPG"))
        rows = list(csv.DictReader(io.StringIO(self.build(beetle).decode("utf-8"))))
        self.assertEqual(list(rows[0])[2:4], ["alias_id", "original_filename"])
        self.assertEqual(rows[0]["original_filename"], "IMG_001.JPG")
        self.assertNotIn("someone", rows[0]["original_filename"])

    def test_an_update_made_from_a_download_still_works(self):
        beetle = make_beetle(image=make_image(full_path_at_import="a/b/IMG_002.jpg"))
        rows = list(csv.DictReader(io.StringIO(self.build(beetle).decode("utf-8"))))
        rows[0]["alias_id"] = "MY-REF-1"
        rows[0]["original_filename"] = "renamed.jpg"   # read-only: ignored
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

        self.client.force_login(self.staff)
        upload = SimpleUploadedFile("update.csv", buffer.getvalue().encode(), content_type="text/csv")
        with mock.patch("beetlesgallery.beetles_app.views.process_update_task"):
            self.client.post(reverse("update_upload"), {"csv_file": upload})
        batch = UpdateBatch.objects.get()
        self.assertEqual(batch.status, UpdateBatch.Status.STAGING, batch.error_message)
        call_command("process_single_update", id=batch.id, stdout=io.StringIO(), stderr=io.StringIO())
        batch.refresh_from_db()
        self.assertEqual(fresh(beetle).alias_id, "MY-REF-1", batch.error_message)
        self.assertEqual(fresh(beetle).image_asset.full_path_at_import, "a/b/IMG_002.jpg")

    def test_field_definitions_explain_the_column(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse("data_management")).content.decode()
        self.assertIn('data-testid="original-filename-help"', page)
        self.assertIn("Ignored in updates", page)
