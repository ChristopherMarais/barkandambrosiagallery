"""Precompute and warm Taxonomy Browser caches (overview, tree, species images, group panels, search index)."""
from django.core.management.base import BaseCommand

from beetlesgallery.beetles_app import taxonomy_cache


class Command(BaseCommand):
    help = "Precompute and warm Taxonomy Browser server caches in Redis."

    def add_arguments(self, parser):
        parser.add_argument(
            "--async",
            dest="run_async",
            action="store_true",
            help="Queue the Taxonomy Browser cache warming task on Celery and return immediately.",
        )
        parser.add_argument(
            "--previews",
            action="store_true",
            help="Also pre-build missing Taxonomy Browser 320px card and 720px lead previews synchronously.",
        )
        parser.add_argument(
            "--no-panels",
            action="store_true",
            help="Skip precomputing subfamily, tribe, and genus panel data.",
        )
        parser.add_argument(
            "--no-images",
            action="store_true",
            help="Skip batch precomputation of per-species image lists.",
        )
        parser.add_argument(
            "--no-search",
            action="store_true",
            help="Skip building and caching the taxonomy search index.",
        )

    def handle(self, *args, **options):
        if options["run_async"]:
            from beetlesgallery.beetles_app.tasks import warm_taxonomy_browser_cache_task

            warm_taxonomy_browser_cache_task.delay()
            self.stdout.write(self.style.SUCCESS("Queued Taxonomy Browser cache warm task."))
            return

        summary = taxonomy_cache.warm_all(
            include_panels=not options["no_panels"],
            include_images=not options["no_images"],
            include_search=not options["no_search"],
        )
        self.stdout.write(
            self.style.SUCCESS(
                "Warmed taxonomy cache: "
                f"{summary['subfamilies']} subfamilies, "
                f"{summary['groups']} group panels, "
                f"{summary['species_with_images']} species image lists, "
                f"{summary['search_species']} indexed species "
                f"({summary['elapsed_ms']} ms)."
            )
        )
        if options["previews"]:
            preview_summary = taxonomy_cache.warm_taxonomy_previews()
            self.stdout.write(
                self.style.SUCCESS(
                    "Warmed taxonomy previews: "
                    f"{preview_summary['built']} built "
                    f"({preview_summary['built_card']} card, {preview_summary['built_lead']} lead), "
                    f"{preview_summary['skipped']} skipped, "
                    f"{preview_summary['failed']} failed "
                    f"({preview_summary['elapsed_ms']} ms)."
                )
            )
