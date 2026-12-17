"""Precompute and warm Taxonomy Browser caches (overview, tree, species images, group panels, search index)."""
from django.core.management.base import BaseCommand

from beetlesgallery.beetles_app import taxonomy_cache


class Command(BaseCommand):
    help = "Precompute and warm Taxonomy Browser server caches in Redis."

    def add_arguments(self, parser):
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
