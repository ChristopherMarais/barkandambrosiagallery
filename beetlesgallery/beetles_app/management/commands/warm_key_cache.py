"""Precompute and warm Identification Key caches (scopes, matrices, root couplets)."""
from django.core.management.base import BaseCommand

from beetlesgallery.beetles_app import knowledge_key_builder


class Command(BaseCommand):
    help = "Precompute and warm Identification Key server caches in Redis."

    def add_arguments(self, parser):
        parser.add_argument(
            "--async",
            action="store_true",
            dest="run_async",
            help="Queue the warming task on the heavy Celery worker and return immediately.",
        )
        parser.add_argument(
            "--no-subfamilies",
            action="store_true",
            help="Skip precomputing per-subfamily matrices and root couplets.",
        )
        parser.add_argument(
            "--no-keys-only",
            action="store_true",
            help="Skip precomputing the global published-keys-only mode.",
        )

    def handle(self, *args, **options):
        if options["run_async"]:
            from beetlesgallery.beetles_app.tasks import warm_taxonomy_key_cache_task

            warm_taxonomy_key_cache_task.delay()
            self.stdout.write(
                self.style.SUCCESS("Queued warm_taxonomy_key_cache_task on the heavy worker.")
            )
            return

        summary = knowledge_key_builder.warm_key_cache(
            include_subfamilies=not options["no_subfamilies"],
            include_keys_only=not options["no_keys_only"],
        )
        self.stdout.write(
            self.style.SUCCESS(
                "Warmed identification key cache: "
                f"{summary['global_species']} species, "
                f"{summary['subfamilies_warmed']} subfamilies, "
                f"{summary['modes_warmed']} global modes "
                f"({summary['elapsed_ms']} ms)."
            )
        )
