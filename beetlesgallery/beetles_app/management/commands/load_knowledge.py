from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from beetlesgallery.beetles_app import knowledge_load


class Command(BaseCommand):
    help = (
        "Loads a release of the knowledge graph (the facts on the species pages) from its data/ folder of .csv.gz files. "
        "Safe to repeat: facts are updated in place, and one that a new release dropped is hidden, not deleted. "
        "Until a release is loaded the pages show no facts. See docs/knowledge.md."
    )

    def add_arguments(self, parser):
        parser.add_argument("folder", type=Path, help="The release's data folder, with facts.csv.gz, evidence.csv.gz...")
        parser.add_argument("--release", required=True, help="The release's name, e.g. v2.29 (shown on the pages)")

    def handle(self, *args, **options):
        try:
            release, hidden = knowledge_load.load(options["folder"], options["release"], say=self.stdout.write)
        except knowledge_load.LoadError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(
            f"Loaded {release.version}: {release.facts} facts from {release.sources} sources"
            + (f"; {hidden} facts it no longer has are hidden." if hidden else ".")))
