"""
The numbers on the home page: images, genera, species, cited records and scientific sources.

Counting them takes a second, and far longer when the server is busy. They used to be counted while a visitor waited:
every ten minutes, and after every change of the facts, which each answer in Fact Check is too. Now only the very first
visitor waits. Everybody after that gets the last numbers at once, and the background worker counts again.
"""
import logging

from django.core.cache import cache
from django.db.models import Exists, OuterRef

from . import knowledge, taxonomy_cache
from .models import Beetles, ImageAsset, KnowledgeEdit, KnowledgeEvidence, KnowledgeFact

logger = logging.getLogger(__name__)

FRESH = taxonomy_cache.LANDING_STATS_CACHE_KEY    # taken away by every change of the facts (bump_facts_version)
LAST = "landing:stats:last:v1"                    # stays, to be shown while a worker counts again
ASKED = "landing:stats:asked:v1"
FRESH_SECONDS = 10 * 60
LAST_SECONDS = 7 * 24 * 60 * 60
ASKED_SECONDS = 60                                # the worker counts once a minute at most


def numbers():
    """The numbers to show now."""
    fresh = cache.get(FRESH)
    if fresh is not None:
        return fresh
    last = cache.get(LAST)
    if last is not None and count_later():
        return last
    return count_again()


def count_later():
    """Let the worker count again. False where there is no worker, as when developing, or it can't be reached."""
    from .tasks import count_home_numbers_task

    if not taxonomy_cache._warm_enabled():
        return False
    if not cache.add(ASKED, 1, ASKED_SECONDS):
        return True
    try:
        count_home_numbers_task.apply_async(retry=False)
    except Exception:
        logger.warning("Could not queue count_home_numbers_task", exc_info=True)
        cache.delete(ASKED)
        return False
    return True


def count_again():
    """Count, and keep what was found."""
    found = count()
    cache.set(FRESH, found, FRESH_SECONDS)
    cache.set(LAST, found, LAST_SECONDS)
    return found


def count():
    species, genera = _count_names()
    records, publications = _count_literature()
    return {
        "total_images": ImageAsset.objects.filter(is_deleted=False).count(),
        "total_species": species,
        "total_genera": genera,
        "cited_records_count": records,
        "scientific_publications_count": publications,
    }


def _count_names():
    """
    The species and the genera with an image, counted as Images -> Coverage does (review_coverage.groups_in_use): a
    subspecies counts for its species, "Ips sp. undetermined" is no species, and what was deleted does not count.
    """
    from django.db.models import Subquery

    from . import review_order
    from .game import LABEL_PHOTO
    from .models import Taxon

    beetles = Beetles.objects.filter(taxon=OuterRef("pk"), is_deleted=False, image_asset__is_deleted=False).exclude(LABEL_PHOTO)
    # One beetle of each is enough. Exists() takes twice as long: the database then reads them all
    taxa = Taxon.objects.annotate(beetle=Subquery(beetles.values("pk")[:1])).filter(beetle__isnull=False)
    names = [review_order.name_of(*row) for row in taxa.values_list(*review_order.RANKS)]
    return len({name.species for name in names if name.species}), len({name.genus for name in names if name.genus})


def _count_literature():
    """
    Active literature records, and the scientific publications behind them, counted as the Taxonomy Browser does
    (papers and abstracts, merged by canonical DOI and normalized citation; in_release=True covers the active release
    and facts people added, without accepted removals).
    """
    def removed(fact):
        return Exists(KnowledgeEdit.objects.filter(
            fact_id=OuterRef(fact), kind=KnowledgeEdit.Kind.REMOVE, status=KnowledgeEdit.Status.ACCEPTED))

    records = KnowledgeFact.objects.filter(~removed("pk"), in_release=True).count()
    if not records:
        return 0, 0
    sources = (
        KnowledgeEvidence.objects.filter(
            ~removed("fact_id"), fact__in_release=True, source__kind__in=knowledge.PUBLICATION_SOURCE_KINDS)
        .values("source_id")
        .distinct()
    )
    return records, knowledge.count_unique_publications(sources)
