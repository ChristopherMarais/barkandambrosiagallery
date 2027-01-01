"""
Cloudflare is a long way from the server, 0.13 s there and back from Florida (docs/production_setup.md): a connection
stays open while a player looks at the photos, and pages leave the server compressed.
"""
import gzip
import http.client
import re
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, HttpResponse, JsonResponse, StreamingHttpResponse
from django.test import SimpleTestCase, override_settings
from django.urls import path, reverse

from .test_pages import PageTestCase

TINY_SITE = """
def application(environ, start_response):
    start_response("200 OK", [("Content-Length", "2")])
    return [b"ok"]
"""
PAGE = "<p>Ips typographus</p>\n" * 400

urlpatterns = [
    path("page/", lambda request: HttpResponse(PAGE)),
    path("json/", lambda request: JsonResponse({"names": ["Ips typographus"] * 400})),
    path("table/", lambda request: HttpResponse(PAGE, content_type="text/csv; charset=utf-8")),
    path("short/", lambda request: HttpResponse("ok")),
    path("photo/", lambda request: HttpResponse(PAGE.encode(), content_type="image/webp")),
    path("file/", lambda request: FileResponse(BytesIO(PAGE.encode()), content_type="text/csv")),
    path("pieces/", lambda request: StreamingHttpResponse(iter([PAGE, PAGE]), content_type="text/csv")),
]


def options_of(compose_file):
    return re.search(r'"pixi run gunicorn (.*)"', (settings.BASE_DIR / compose_file).read_text(encoding="utf-8")).group(1).split()


class KeptConnectionTests(SimpleTestCase):
    def start(self, *options):
        """gunicorn with a tiny site, started like the real one (pixi.toml) and with these options. Returns its port."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        (Path(folder.name) / "tiny_site.py").write_text(TINY_SITE, encoding="utf-8")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        task = tomllib.loads((settings.BASE_DIR / "pixi.toml").read_text(encoding="utf-8"))["tasks"]["gunicorn"].split()[2:]
        task[task.index("--bind") + 1] = f"127.0.0.1:{port}"
        server = subprocess.Popen(
            [sys.executable, "-m", "gunicorn", "tiny_site:application", "--pythonpath", folder.name, *task, *options,
             "--workers", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        return port

    def test_the_live_site_keeps_a_connection_while_a_player_looks_at_the_photos(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.start(*options_of("docker-compose.prod.yml")), timeout=20)
        self.addCleanup(connection.close)
        connection.request("GET", "/")
        self.assertEqual(connection.getresponse().read(), b"ok")
        same = connection.sock
        time.sleep(3.5)   # gunicorn's own setting closes it after 2 to 3 s
        connection.request("GET", "/")
        self.assertEqual(connection.getresponse().read(), b"ok")
        self.assertIs(connection.sock, same)

    def test_staging_does_the_same(self):
        for name in ("docker-compose.prod.yml", "docker-compose.staging.yml"):
            options = options_of(name)
            self.assertEqual(options[options.index("--keep-alive") + 1], "20", name)


@override_settings(ROOT_URLCONF=__name__, MIDDLEWARE=["beetlesgallery.beetles_app.middleware.CompressPagesMiddleware"])
class CompressedTests(SimpleTestCase):
    def ask(self, address):
        return self.client.get(address, headers={"Accept-Encoding": "gzip, br"})

    def test_pages_json_and_tables_leave_the_server_compressed(self):
        for address in ("/page/", "/json/", "/table/"):
            with self.subTest(address):
                plain, small = self.client.get(address), self.ask(address)
                self.assertNotIn("Content-Encoding", plain)
                self.assertEqual(small["Content-Encoding"], "gzip")
                self.assertEqual(small["Content-Length"], str(len(small.content)))
                self.assertLess(len(small.content), len(plain.content) / 10)
                self.assertEqual(gzip.decompress(small.content), plain.content)

    def test_photos_and_files_pass_as_they_are(self):
        for address in ("/photo/", "/file/", "/pieces/", "/short/"):
            with self.subTest(address):
                plain, asked = self.client.get(address), self.ask(address)
                self.assertNotIn("Content-Encoding", asked)
                self.assertEqual(asked.getvalue(), plain.getvalue())
                self.assertEqual(asked.get("Content-Length"), plain.get("Content-Length"))
        self.assertEqual(self.ask("/file/")["Content-Length"], str(len(PAGE)))


class OnTheSiteTests(PageTestCase):
    def test_a_page_of_the_site_arrives_whole(self):
        page = self.client.get(reverse("privacy"), headers={"Accept-Encoding": "gzip"})
        self.assertEqual(page["Content-Encoding"], "gzip")
        self.assertEqual(page["Content-Length"], str(len(page.content)))
        self.assertIn("</html>", gzip.decompress(page.content).decode())
        self.assertLess(len(page.content), 14_000)   # what fits into the first trip
