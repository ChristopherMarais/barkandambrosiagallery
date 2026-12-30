"""Postgres gets more shared memory than Docker's 64 MB wherever the site runs in Docker (docker-compose.prod.yml says why)."""
import re

from django.conf import settings
from django.test import SimpleTestCase


class PostgresSharedMemoryTests(SimpleTestCase):
    def test_every_compose_file_with_a_database_gives_it_enough(self):
        with_a_database = {}
        for path in sorted(settings.BASE_DIR.glob("docker-compose*.yml")):
            for service in re.split(r"(?m)^(?=  \w[\w-]*:$)", path.read_text(encoding="utf-8")):
                if re.search(r"(?m)^    image: postgres:", service):
                    with_a_database[path.name] = re.findall(r"(?m)^    shm_size: (\w+)", service)
        enough = ["1g"]
        self.assertEqual(with_a_database, {
            "docker-compose.prod.yml": enough, "docker-compose.staging.yml": enough, "docker-compose.yml": enough})
