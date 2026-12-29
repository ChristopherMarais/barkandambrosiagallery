"""
A rollback puts back everything that the deploy switched.

deploy.yml switches the site and its workers to the new version, then asks for the home page. When that fails it goes
back to the previous version. A service that is forgotten there goes on running the new version next to the old site.
"""
import re

from django.conf import settings
from django.test import SimpleTestCase


def services_with_the_sites_code():
    """The services of production that are built from this repository (read as text: the site has no YAML reader)."""
    found = set()
    for compose in ("docker-compose.yml", "docker-compose.prod.yml"):
        parts = re.split(r"^  ([\w-]+):.*\n", (settings.BASE_DIR / compose).read_text(), flags=re.M)
        found |= {name for name, block in zip(parts[1::2], parts[2::2]) if re.search(r"^    build:", block, re.M)}
    return found


def services_named(command, script):
    """The services after `docker compose ... <command>`: one set for each line of the script that runs it."""
    return [set(names.split()) for names in re.findall(rf"^ *docker compose .*\.yml {command} (.+)$", script, re.M)]


class RollbackTests(SimpleTestCase):
    def test_the_deploy_and_the_rollback_each_build_and_switch_every_service_with_the_sites_code(self):
        script = (settings.BASE_DIR / ".github" / "workflows" / "deploy.yml").read_text()
        deploy, rollback = script.split("Rolling back to")
        everything = services_with_the_sites_code()
        for name, part in (("deploy", deploy), ("rollback", rollback)):
            for command in ("build", "up -d --no-deps"):
                self.assertEqual(services_named(command, part), [everything], f"'{command}' in the {name}")
