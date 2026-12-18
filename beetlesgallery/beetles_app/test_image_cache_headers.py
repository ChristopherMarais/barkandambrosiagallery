"""Cache-Control for static files (WhiteNoise) and uploaded media: long for content-addressed files, short for the rest."""
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, TestCase
from whitenoise import WhiteNoise

from beetlesgallery import urls
from beetlesgallery.beetles_app import access_switches, areas
from beetlesgallery.cache_policy import ONE_YEAR, media_cache_control, whitenoise_add_headers

YEAR = f"public, max-age={ONE_YEAR}, immutable"
PRIVATE_YEAR = f"private, max-age={ONE_YEAR}, immutable"


class MediaCachePolicyTests(SimpleTestCase):
    def test_public_content_addressed_derivatives_cache_for_a_year(self):
        for path in (
            "thumbnails/ab/cd/" + "e" * 64 + "_96.webp",
            "previews/ab/cd/" + "e" * 64 + "_720_v1.webp",
            "crops/ab/cd/12_34.webp",
        ):
            self.assertEqual(media_cache_control(path), YEAR, path)
            self.assertEqual(media_cache_control("/" + path), YEAR, path)

    def test_gated_originals_and_display_images_are_private(self):
        for path in (
            "originals/ab/cd/" + "e" * 64 + ".jpg",
            "display/ab/cd/" + "e" * 64 + ".jpg",
            "thumbnails/../originals/ab/cd/" + "e" * 64 + ".jpg",
        ):
            self.assertEqual(media_cache_control(path), PRIVATE_YEAR, path)
            self.assertEqual(media_cache_control("/" + path), PRIVATE_YEAR, path)

    def test_private_download_upload_and_log_media_are_never_cached(self):
        for path in (
            "downloads/results/2026/12/export.zip",
            "downloads/export.zip",
            "upload_error_logs/import_errors_1.txt",
            "uploads/staging/batch.csv",
            "updates/staging/update.csv",
            "prediction_uploads/preds.csv",
            "tmp_uploads/part.bin",
        ):
            self.assertEqual(media_cache_control(path), "private, no-store", path)
            self.assertEqual(media_cache_control("/" + path), "private, no-store", path)

    def test_other_media_keeps_the_thirty_day_cache(self):
        for path in ("reference/valid_species.csv", "thumbs/beetle.jpg"):
            self.assertEqual(media_cache_control(path), "public, max-age=2592000, immutable", path)

    def test_hashed_static_files_cache_for_a_year_and_others_for_five_minutes(self):
        headers = {}
        whitenoise_add_headers(headers, "/x", "/static/css/style.3f2a9c1b8d7e.css")
        self.assertEqual(headers["Cache-Control"], YEAR)
        headers = {}
        whitenoise_add_headers(headers, "/x", "/static/js/digit_groups.js")
        self.assertEqual(headers["Cache-Control"], "public, max-age=300")

    def test_settings_wire_the_policy_in(self):
        self.assertIs(settings.WHITENOISE_ADD_HEADERS_FUNCTION, whitenoise_add_headers)
        self.assertEqual(settings.WHITENOISE_MAX_AGE, 300)


class MediaResponseHeaderTests(TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "thumbnails" / "ab" / "cd").mkdir(parents=True)
        (self.root / "thumbnails" / "ab" / "cd" / "x_96.webp").write_bytes(b"RIFF")
        (self.root / "previews" / "ab" / "cd").mkdir(parents=True)
        (self.root / "previews" / "ab" / "cd" / "x_720_v1.webp").write_bytes(b"RIFF")
        (self.root / "crops").mkdir()
        (self.root / "crops" / "1_2.png").write_bytes(b"png")
        (self.root / "originals" / "ab" / "cd").mkdir(parents=True)
        (self.root / "originals" / "ab" / "cd" / "x.jpg").write_bytes(b"jpg")
        (self.root / "display" / "ab" / "cd").mkdir(parents=True)
        (self.root / "display" / "ab" / "cd" / "x.jpg").write_bytes(b"jpg")
        User = get_user_model()
        self.member = User.objects.create_user("cache-member", password="pw")
        self.superuser = User.objects.create_superuser("cache-super", password="pw")

    def get(self, path, user=None):
        req = RequestFactory().get(f"/media/{path}")
        req.user = user if user is not None else AnonymousUser()
        return urls.media_serve_with_cache(req, path, document_root=self.root)

    def test_thumbnail_and_preview_are_served_with_a_year_public_cache(self):
        for path in ("thumbnails/ab/cd/x_96.webp", "previews/ab/cd/x_720_v1.webp", "crops/1_2.png"):
            res = self.get(path)
            self.assertEqual(res.status_code, 200, path)
            self.assertEqual(res["Cache-Control"], YEAR, path)

    def test_originals_and_display_are_forbidden_for_visitors_and_unpermitted_accounts(self):
        for path in ("originals/ab/cd/x.jpg", "display/ab/cd/x.jpg", "/originals/ab/cd/x.jpg", "Originals/ab/cd/x.jpg"):
            res = self.get(path)
            self.assertEqual(res.status_code, 403, path)
            self.assertEqual(res["Cache-Control"], "no-store", path)
            self.assertIn("Cookie", res.get("Vary", ""), path)

        # Dot-segment traversal is rejected outright as 404 by PRIVATE_MEDIA
        with self.assertRaises(Http404):
            self.get("thumbnails/../originals/ab/cd/x.jpg")

        access_switches.set_person(self.member, {areas.DOWNLOAD: access_switches.TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.member = get_user_model().objects.get(pk=self.member.pk)
        for path in ("originals/ab/cd/x.jpg", "display/ab/cd/x.jpg"):
            res = self.get(path, user=self.member)
            self.assertEqual(res.status_code, 403, path)
            self.assertEqual(res["Cache-Control"], "no-store", path)

    def test_originals_and_display_are_served_privately_to_permitted_accounts(self):
        for path in ("originals/ab/cd/x.jpg", "display/ab/cd/x.jpg"):
            res = self.get(path, user=self.member)
            self.assertEqual(res.status_code, 200, path)
            self.assertEqual(res["Cache-Control"], PRIVATE_YEAR, path)
            self.assertIn("Cookie", res.get("Vary", ""), path)


class WhiteNoiseHeaderTests(SimpleTestCase):
    """Runs the real WhiteNoise with the project's header function over a small static folder."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "css").mkdir()
        (self.root / "css" / "style.3f2a9c1b8d7e.css").write_text("a{}")
        (self.root / "js").mkdir()
        (self.root / "js" / "digit_groups.js").write_text("//")
        self.app = WhiteNoise(
            lambda environ, start_response: start_response("404 Not Found", []) or [b""],
            root=str(self.root),
            prefix="static/",
            max_age=settings.WHITENOISE_MAX_AGE,
            add_headers_function=settings.WHITENOISE_ADD_HEADERS_FUNCTION,
        )

    def cache_control(self, path):
        environ = RequestFactory().get(f"/static/{path}").environ
        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = dict(headers)

        self.app(environ, start_response)
        self.assertTrue(captured["status"].startswith("200"), captured["status"])
        return captured["headers"]["Cache-Control"]

    def test_hashed_file_is_immutable_for_a_year(self):
        self.assertEqual(self.cache_control("css/style.3f2a9c1b8d7e.css"), YEAR)

    def test_plain_file_has_the_short_cache(self):
        self.assertEqual(self.cache_control("js/digit_groups.js"), "public, max-age=300")
