"""
gunicorn replaces each web process after about every 2,000 requests (docker-compose.prod.yml). Nobody may notice it: the new
process loads the code of every page before it takes a visitor (wsgi.py), and the old one answers all who still come to it.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[2]
LOOK = """
import sys
from beetlesgallery.wsgi import application
print("loaded:", "beetlesgallery.urls" in sys.modules, "beetlesgallery.beetles_app.game_views" in sys.modules)
"""


class FirstVisitor(SimpleTestCase):
    def test_a_new_process_has_loaded_the_pages_before_its_first_visitor(self):
        said = subprocess.run([sys.executable, "-c", LOOK], cwd=settings.BASE_DIR, capture_output=True, text=True,
                              timeout=120, env=os.environ | {"DJANGO_SETTINGS_MODULE": "beetlesgallery.settings"})
        self.assertIn("loaded: True True", said.stdout, said.stderr[-2000:])

    def test_gunicorn_answers_all_who_come_to_a_process_that_stops(self):
        """Until 27.0.1 about one visit got no answer each time a process was replaced."""
        lock = (ROOT / "pixi.lock").read_text(encoding="utf-8")
        for platform in ("linux-64", "linux-aarch64"):
            found = re.findall(rf"/{platform}/gunicorn-(\d+)\.(\d+)\.(\d+)-", lock)
            self.assertTrue(found, platform)
            for version in found:
                self.assertGreaterEqual(tuple(map(int, version)), (27, 0, 1), platform)
