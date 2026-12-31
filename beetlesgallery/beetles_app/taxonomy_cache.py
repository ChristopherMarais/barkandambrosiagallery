"""
Versioned server-side cache, precomputation, and fast search index for the Taxonomy Browser.

Maintains four lightweight version stamps in Django cache:
  - taxonomy:ver:media  (ImageAsset / Beetles changes, bulk validation)
  - taxonomy:ver:facts  (what a page shows: the facts, and what people said about them: flags, the answers of proven
                         readers in Fact Check, the settled parts of Morphology)
  - taxonomy:ver:texts  (the facts themselves, without what people said about them: the search and the home page)
  - taxonomy:ver:taxa   (Taxon / Synonym changes, draft publishes, taxonomy imports)

All cached payloads use 24-hour TTLs under versioned keys, so updates take effect immediately
without 10-minute cold rebuilds. Only user-agnostic data is ever cached; HTML templates are always
rendered per request so CSRF tokens, user permissions, and per-user vote markers stay strictly isolated.
"""
import copy
import hashlib
import logging
import pickle
import threading
import time
import uuid
import zlib
from collections import defaultdict
from functools import partial
from types import SimpleNamespace

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.db.models.signals import post_delete, post_save
from django.http import Http404
from django.urls import reverse
from django.utils.http import urlencode

logger = logging.getLogger(__name__)

VER_MEDIA_KEY = "taxonomy:ver:media"
VER_FACTS_KEY = "taxonomy:ver:facts"
VER_TEXTS_KEY = "taxonomy:ver:texts"
VER_TAXA_KEY = "taxonomy:ver:taxa"
VER_FACT_AVAIL_KEY = "fact_game:ver:avail"

LANDING_STATS_CACHE_KEY = "landing:stats:v3"

LEGACY_TREE_KEY = "taxonomy:browser_payload:v2"
LEGACY_OVERVIEW_KEY = "taxonomy:overview:v1"

WARM_WAITING_KEY = "taxonomy:warm:waiting"   # one job waits to make the pages again: for which versions, if it knows
WARM_WAITING_SECONDS = 15 * 60               # a job that got lost stands in the way no longer than this
WARM_COMMIT_SECONDS = 30                     # nor one that was asked for in a transaction that never ended
WARM_QUIET_SECONDS = 60                      # the long part starts when nothing changed for so long
WARM_PART_SECONDS = 20                       # and lets other jobs go first after so long
WARM_PREVIEWS_DEBOUNCE_KEY = "taxonomy:warm_previews:queued"
WARM_PREVIEWS_DEBOUNCE_SECONDS = 300

CACHE_TTL = 86400
SEARCH_QUERY_TTL = 300
MAX_SUBJECTS_PER_TERM = 40

_local_lock = threading.Lock()
_local_tree = None       # (ver_tag, (tree_json, species_map_json))
_local_overview = None   # (ver_tag, subfamilies_list)
_local_search = None     # (ver_tag, index_dict)

_signals_registered = False


class CachedFact:
    """Lightweight picklable projection of a KnowledgeFact or shared trait item for read-only panels."""

    __slots__ = (
        "pk",
        "fact_id",
        "subject",
        "section",
        "predicate",
        "target",
        "label",
        "group",
        "region",
        "aspect",
        "sex",
        "works",
        "against",
        "disputed",
        "by_people",
        "level",
        "in_release",
        "edited",
        "corrected_at",
        "name",
        "author",
        "agree",
        "question",
        "mine",
        "game_signal",
        "primary_source_url",
        "primary_source_label",
        "from_species",
        "n",
        "of",
        "link",
        "validated",
        "validated_at",
        "validated_by_name",
        "contentious",
    )

    def __init__(self, **kwargs):
        for slot in self.__slots__:
            setattr(self, slot, kwargs.get(slot))

    def __getstate__(self):
        return tuple(getattr(self, slot) for slot in self.__slots__)

    def __setstate__(self, state):
        for slot in self.__slots__:
            setattr(self, slot, None)
        for slot, val in zip(self.__slots__, state):
            setattr(self, slot, val)

    def clone(self):
        obj = CachedFact.__new__(CachedFact)
        for slot in self.__slots__:
            setattr(obj, slot, getattr(self, slot))
        return obj


# --- Version stamps & local cache management ---------------------------------------------------------

def _new_token():
    return uuid.uuid4().hex[:12]


def get_versions():
    """Fetch (media_ver, facts_ver, taxa_ver) in one cache round-trip, initializing missing stamps."""
    keys = (VER_MEDIA_KEY, VER_FACTS_KEY, VER_TAXA_KEY)
    try:
        found = cache.get_many(keys) or {}
    except Exception:
        found = {}

    out = []
    for key in keys:
        val = found.get(key)
        if val is None:
            fresh = _new_token()
            try:
                if cache.add(key, fresh, None):
                    val = fresh
                else:
                    val = cache.get(key) or fresh
            except Exception:
                val = fresh
        out.append(str(val))
    return out[0], out[1], out[2]


def get_media_version():
    return get_versions()[0]


def get_facts_version():
    return get_versions()[1]


def get_taxa_version():
    return get_versions()[2]


def _version_of(key):
    try:
        val = cache.get(key)
    except Exception:
        val = None
    if val is None:
        fresh = _new_token()
        try:
            if cache.add(key, fresh, None):
                val = fresh
            else:
                val = cache.get(key) or fresh
        except Exception:
            val = fresh
    return str(val)


def get_texts_version():
    """Version stamp of the facts themselves, without what people said about them (bump_facts_version)."""
    return _version_of(VER_TEXTS_KEY)


def get_fact_avail_version():
    """Version stamp bumped only when models affecting fact_game.available() change."""
    return _version_of(VER_FACT_AVAIL_KEY)


def bump_fact_avail_version():
    """Invalidate fact_game.available() version stamp without disturbing other taxonomy caches."""
    return _set_version(VER_FACT_AVAIL_KEY)


def clear_local_cache(*, tree=True, overview=True, search=True):
    """Drop per-worker process-local caches."""
    global _local_tree, _local_overview, _local_search
    with _local_lock:
        if tree:
            _local_tree = None
        if overview:
            _local_overview = None
        if search:
            _local_search = None


def _set_version(key):
    token = _new_token()
    try:
        cache.set(key, token, None)
    except Exception:
        pass
    return token


def _delete_legacy_keys():
    try:
        cache.delete_many([LEGACY_TREE_KEY, LEGACY_OVERVIEW_KEY])
    except Exception:
        pass


def bump_media_version(*, warm=True):
    """Invalidate cached species images, overview thumbnails, tree counts, and taxon panels."""
    token = _set_version(VER_MEDIA_KEY)
    _delete_legacy_keys()
    clear_local_cache(tree=True, overview=True, search=False)
    if warm:
        schedule_warm()
    return token


def bump_facts_version(*, warm=True, only_said=False):
    """
    Invalidate cached taxon fact panels, landing page literature counts, and the taxonomy search index.
    ``only_said``: people said something about facts (a flag, an answer), but the facts are the same. Then the counts
    and the index, which takes many seconds to build, stay.
    """
    token = _set_version(VER_FACTS_KEY)
    if not only_said:
        _set_version(VER_TEXTS_KEY)
        try:
            cache.delete(LANDING_STATS_CACHE_KEY)
        except Exception:
            pass
        clear_local_cache(tree=False, overview=False, search=True)
    if warm:
        schedule_warm()
    return token


def bump_taxa_version(*, warm=True):
    """Invalidate cached taxonomy tree, overview, synonyms, taxon panels, and search index."""
    token = _set_version(VER_TAXA_KEY)
    _delete_legacy_keys()
    clear_local_cache(tree=True, overview=True, search=True)
    if warm:
        schedule_warm()
    return token


def invalidate_taxonomy_browser(*, warm=True):
    """Combined invalidation for taxonomy and media changes (called by clear_taxonomy_browser_cache)."""
    _set_version(VER_MEDIA_KEY)
    _set_version(VER_TAXA_KEY)
    _delete_legacy_keys()
    clear_local_cache(tree=True, overview=True, search=True)
    if warm:
        schedule_warm()


def _warm_enabled():
    default_on = getattr(settings, "GAME_RECOMPUTE_IN_BACKGROUND", False)
    return bool(getattr(settings, "TAXONOMY_WARM_IN_BACKGROUND", default_on))


def schedule_warm():
    """
    Something changed, or a stored page was missing: after commit, ask the background worker to make the pages again
    (warm_in_background). However often this is called, only one job waits for its turn.
    """
    if not _warm_enabled():
        return False
    try:
        if not cache.add(WARM_WAITING_KEY, "", WARM_COMMIT_SECONDS):
            return False
    except Exception:
        return False

    try:
        transaction.on_commit(_queue_warm)
    except Exception:
        _queue_warm()
    return True


def _queue_warm(versions="", countdown=2):
    try:
        from .tasks import warm_taxonomy_browser_cache_task
        cache.set(WARM_WAITING_KEY, versions, WARM_WAITING_SECONDS)
        warm_taxonomy_browser_cache_task.apply_async(countdown=countdown, retry=False)
    except Exception:
        logger.warning("Could not queue warm_taxonomy_browser_cache_task", exc_info=True)
        try:
            cache.delete(WARM_WAITING_KEY)
        except Exception:
            pass


def warm_in_background(*, include_previews=True):
    """
    What the background worker does (tasks.warm_taxonomy_browser_cache_task). First the overview and the tree, which
    every visitor of the browser needs. The rest takes minutes, and the next change throws it away: it waits until
    nothing changed for a minute, and then lets the jobs that people wait for go first after every part.
    """
    if not _warm_enabled():
        summary = warm_all()
        if include_previews:
            schedule_preview_warm()
        return summary

    waited_for = cache.get(WARM_WAITING_KEY)   # None: nothing asked for this job but a deploy or a person
    cache.delete(WARM_WAITING_KEY)             # what changes from here on may ask for the next one
    get_overview(_trigger_warm=False)
    get_tree_payload(_trigger_warm=False)
    versions = get_versions()
    if waited_for is not None and waited_for != ":".join(versions):
        _warm_again(versions, WARM_QUIET_SECONDS)
        return {"finished": False, "waits": "until nothing changed for a minute"}

    n_sp_images, new_lists = _warm_image_lists()
    if include_previews and (new_lists or waited_for is None):
        schedule_preview_warm()
    until = time.monotonic() + WARM_PART_SECONDS
    summary = warm_all(include_images=False, go_on=lambda: time.monotonic() < until and get_versions() == versions)
    summary["species_with_images"] = n_sp_images
    if not summary["finished"]:
        now = get_versions()
        _warm_again(now, 0 if now == versions else WARM_QUIET_SECONDS)
    return summary


def _warm_again(versions, countdown):
    """This job once more, for these versions, unless a change has asked for one meanwhile."""
    versions = ":".join(versions)
    if cache.add(WARM_WAITING_KEY, versions, WARM_WAITING_SECONDS):
        _queue_warm(versions, countdown)


def schedule_preview_warm():
    """Queue a debounced Celery background task to pre-build missing Taxonomy Browser card/lead previews."""
    if not _warm_enabled():
        return False
    try:
        if not cache.add(WARM_PREVIEWS_DEBOUNCE_KEY, 1, WARM_PREVIEWS_DEBOUNCE_SECONDS):
            return False
    except Exception:
        return False

    def _dispatch():
        try:
            from .tasks import warm_taxonomy_previews_task
            warm_taxonomy_previews_task.apply_async(countdown=2, retry=False)
        except Exception:
            logger.warning("Could not queue warm_taxonomy_previews_task", exc_info=True)
            try:
                cache.delete(WARM_PREVIEWS_DEBOUNCE_KEY)
            except Exception:
                pass

    try:
        transaction.on_commit(_dispatch)
    except Exception:
        _dispatch()
    return True


# --- Tree & Overview (24h versioned cache + per-worker process-local RAM cache) ----------------------

def get_tree_payload(*, _trigger_warm=True):
    """Return cached (tree_json, species_map_json) strings with process-local and 24h versioned Redis cache."""
    global _local_tree
    media_ver, _, taxa_ver = get_versions()
    ver_tag = f"{taxa_ver}:{media_ver}"
    cache_key = f"taxonomy:tree_payload:{ver_tag}"

    with _local_lock:
        if _local_tree is not None and _local_tree[0] == ver_tag:
            try:
                if cache.get(LEGACY_TREE_KEY) is not None:
                    return _local_tree[1]
            except Exception:
                return _local_tree[1]

    payload = None
    try:
        payload = cache.get(cache_key)
    except Exception:
        payload = None

    if payload is None:
        from .views import _build_taxonomy_browser_payload
        payload = _build_taxonomy_browser_payload()
        try:
            cache.set(cache_key, payload, CACHE_TTL)
        except Exception:
            pass
        if _trigger_warm:
            schedule_warm()

    try:
        cache.set(LEGACY_TREE_KEY, ver_tag, CACHE_TTL)
    except Exception:
        pass

    with _local_lock:
        _local_tree = (ver_tag, payload)
    return payload


def get_overview(*, _trigger_warm=True):
    """Return cached subfamily overview cards list with process-local and 24h versioned Redis cache."""
    global _local_overview
    media_ver, _, taxa_ver = get_versions()
    ver_tag = f"{taxa_ver}:{media_ver}"
    cache_key = f"taxonomy:overview:{ver_tag}"

    with _local_lock:
        if _local_overview is not None and _local_overview[0] == ver_tag:
            try:
                if cache.get(LEGACY_OVERVIEW_KEY) is not None:
                    return _local_overview[1]
            except Exception:
                return _local_overview[1]

    subfamilies = None
    try:
        subfamilies = cache.get(cache_key)
    except Exception:
        subfamilies = None

    if subfamilies is None:
        from . import knowledge
        subfamilies = knowledge.subfamilies_overview()
        try:
            cache.set(cache_key, subfamilies, CACHE_TTL)
        except Exception:
            pass
        if _trigger_warm:
            schedule_warm()

    try:
        cache.set(LEGACY_OVERVIEW_KEY, ver_tag, CACHE_TTL)
    except Exception:
        pass

    with _local_lock:
        _local_overview = (ver_tag, subfamilies)
    return subfamilies


def get_flagged_subjects():
    """Return sorted list of subjects with active flagged facts, cached under facts_ver."""
    facts_ver = get_facts_version()
    cache_key = f"taxonomy:flagged_subjects:{facts_ver}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    from . import knowledge
    subjects = sorted(knowledge.flagged_subjects())
    try:
        cache.set(cache_key, subjects, CACHE_TTL)
    except Exception:
        pass
    return subjects


def get_contentious_data():
    """Return cached (contentious_fact_ids_frozenset, contentious_subjects_sorted_list) under facts_ver."""
    facts_ver = get_facts_version()
    cache_key = f"taxonomy:contentious_data:{facts_ver}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    from . import knowledge
    fact_ids, subjects = knowledge.contentious_facts_and_subjects()
    payload = (frozenset(fact_ids), sorted(subjects))
    try:
        cache.set(cache_key, payload, CACHE_TTL)
    except Exception:
        pass
    return payload


def get_contentious_fact_ids():
    """Return frozenset of active non-removed contentious fact_ids, cached under facts_ver."""
    return get_contentious_data()[0]


def get_contentious_subjects():
    """Return sorted list of subjects with active contentious conflicts or facts, cached under facts_ver."""
    return get_contentious_data()[1]


def has_taxa():
    """Return True if at least one Taxon exists, cached under taxa_ver (0 DB queries on hit)."""
    taxa_ver = get_taxa_version()
    cache_key = f"taxonomy:has_taxa:{taxa_ver}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return bool(cached)
    except Exception:
        pass

    from .models import Taxon

    exists = Taxon.objects.exists()
    try:
        cache.set(cache_key, exists, CACHE_TTL)
    except Exception:
        pass
    return exists


def has_facts_release():
    """Return True if a KnowledgeRelease is loaded, cached under facts_ver (0 DB queries on hit)."""
    facts_ver = get_facts_version()
    cache_key = f"taxonomy:has_facts_release:{facts_ver}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return bool(cached)
    except Exception:
        pass

    from . import knowledge

    loaded = knowledge.release() is not None
    try:
        cache.set(cache_key, loaded, CACHE_TTL)
    except Exception:
        pass
    return loaded


def get_browser_shell_flags():
    """Return (has_taxa, has_facts_release) with one cache round-trip and zero DB queries when warm."""
    _, facts_ver, taxa_ver = get_versions()
    taxa_key = f"taxonomy:has_taxa:{taxa_ver}"
    facts_key = f"taxonomy:has_facts_release:{facts_ver}"
    try:
        found = cache.get_many((taxa_key, facts_key)) or {}
    except Exception:
        found = {}

    taxa_flag = found.get(taxa_key)
    facts_flag = found.get(facts_key)
    to_set = {}
    if taxa_flag is None:
        from .models import Taxon

        taxa_flag = Taxon.objects.exists()
        to_set[taxa_key] = taxa_flag
    if facts_flag is None:
        from . import knowledge

        facts_flag = knowledge.release() is not None
        to_set[facts_key] = facts_flag
    if to_set:
        try:
            cache.set_many(to_set, CACHE_TTL)
        except Exception:
            pass
    return bool(taxa_flag), bool(facts_flag)


# --- Species images (per-species cached + single-query batch warmer) ---------------------------------

def _detail_url_template():
    sentinel = uuid.UUID(int=0)
    return reverse("beetle_detail", kwargs={"beetle_id": sentinel}).replace(str(sentinel), "{}")


def _thumb_storage_url(storage, name):
    return storage.url(name) if name else None


def _build_species_images_from_rows(rows):
    """Convert ordered photo_priority_qs value tuples into deduped image dicts grouped by species_id."""
    from . import image_previews
    from .models import ImageAsset

    storage = ImageAsset._meta.get_field("thumb_small").storage
    detail_tpl = _detail_url_template()
    by_species = defaultdict(list)
    seen_per_species = defaultdict(set)

    for sp_id, beetle_id, asset_id, thumb_name, image_file, sha256 in rows:
        if not asset_id or asset_id in seen_per_species[sp_id]:
            continue
        seen_per_species[sp_id].add(asset_id)
        thumb_url = _thumb_storage_url(storage, thumb_name)
        preview = image_previews.card_preview_url_for(asset_id, image_file, sha256) if image_file else ""
        full_url = preview or thumb_url
        by_species[sp_id].append({
            "beetle_id": str(beetle_id),
            "thumb_url": thumb_url,
            "full_url": full_url,
            "detail_url": detail_tpl.format(beetle_id),
        })
    return by_species


def _species_images_base_qs(species_id=None):
    from . import knowledge
    from .models import Beetles

    qs = Beetles.objects.filter(is_deleted=False, image_asset__isnull=False)
    if species_id is not None:
        qs = qs.filter(depicts_valid_name_id=species_id)
    else:
        qs = qs.exclude(depicts_valid_name_id__isnull=True).exclude(depicts_valid_name_id="")
    return knowledge.photo_priority_qs(qs).annotate(
        pref_no_thumb=Case(
            When(image_asset__thumb_small__gt="", then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    )


def get_species_images(species_id):
    """Return ordered, deduped specimen images for one species, cached for 24h under media_ver."""
    from . import knowledge

    media_ver = get_media_version()
    cache_key = f"taxonomy:sp_img:{media_ver}:{species_id}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    rows = (
        _species_images_base_qs(species_id=species_id)
        .order_by(*knowledge.PHOTO_THUMB_PRIORITY_ORDER)
        .values_list(
            "depicts_valid_name_id",
            "id",
            "image_asset_id",
            "image_asset__thumb_small",
            "image_asset__image_file",
            "image_asset__image_sha256",
        )
    )
    by_species = _build_species_images_from_rows(rows)
    images = by_species.get(species_id, [])
    try:
        cache.set(cache_key, images, CACHE_TTL)
    except Exception:
        pass
    return images


def _warm_image_lists():
    """
    The image lists of all species, once for each version of the photos: a change of the facts leaves them as they are.
    Returns (how many species, whether they were made now).
    """
    key = f"taxonomy:sp_img_made:{get_media_version()}"
    made = cache.get(key)
    if made is not None:
        return made, False
    made = warm_species_images()
    cache.set(key, made, CACHE_TTL // 2)   # made again in time, before the lists themselves end
    return made, True


def warm_species_images(chunk_size=500):
    """Precompute and bulk-cache image lists for all species with live images in one SQL query."""
    from . import knowledge

    media_ver = get_media_version()
    rows = (
        _species_images_base_qs(species_id=None)
        .order_by("depicts_valid_name_id", *knowledge.PHOTO_THUMB_PRIORITY_ORDER)
        .values_list(
            "depicts_valid_name_id",
            "id",
            "image_asset_id",
            "image_asset__thumb_small",
            "image_asset__image_file",
            "image_asset__image_sha256",
        )
    )
    by_species = _build_species_images_from_rows(rows)
    if not by_species:
        return 0

    batch = {}
    for sp_id, imgs in by_species.items():
        batch[f"taxonomy:sp_img:{media_ver}:{sp_id}"] = imgs
        if len(batch) >= chunk_size:
            try:
                cache.set_many(batch, CACHE_TTL)
            except Exception:
                pass
            batch = {}
    if batch:
        try:
            cache.set_many(batch, CACHE_TTL)
        except Exception:
            pass
    return len(by_species)


# --- Described names / synonyms (24h versioned cache) ------------------------------------------------

def get_described_names(species_id):
    """Return formatted synonym records for one species, cached for 24h under taxa_ver."""
    from .models import Synonym

    taxa_ver = get_taxa_version()
    cache_key = f"taxonomy:sp_syn:{taxa_ver}:{species_id}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    synonyms = Synonym.objects.filter(taxon__valid_species_id=species_id).values(
        "name_id",
        "described_scientific_name",
        "described_scientific_name_authority",
        "genus",
        "species",
        "subspecies",
        "authority",
        "year",
    )
    names = list(synonyms)
    for name in names:
        authority = name["described_scientific_name_authority"] or name["authority"] or ""
        year = name["year"] or ""
        name["authority_line"] = authority if year and year in authority else ", ".join(filter(None, [authority, year]))

    try:
        cache.set(cache_key, names, CACHE_TTL)
    except Exception:
        pass
    return names


# --- User-agnostic taxon panel data (species & group panels) -----------------------------------------

def _freeze_fact(fact, cache_map):
    """Convert a KnowledgeFact or shared-trait SimpleNamespace into a picklable CachedFact (mine=None)."""
    if isinstance(fact, CachedFact):
        return fact
    fid = getattr(fact, "fact_id", None) or getattr(fact, "pk", None)
    if fid is not None and fid in cache_map:
        return cache_map[fid]
    from .player_names import shown_name

    val = getattr(fact, "validated", None)
    val_by_name = getattr(fact, "validated_by_name", "") or ""
    if not val_by_name and val is not None:
        decided_by = getattr(val, "decided_by", None)
        if decided_by is not None and getattr(decided_by, "username", ""):
            val_by_name = shown_name(decided_by.username)
    val_at = getattr(fact, "validated_at", None)
    if val_at is None and val is not None:
        val_at = getattr(val, "decided_at", None)
    frozen_val = (
        SimpleNamespace(
            decided_by=SimpleNamespace(username=val_by_name) if val_by_name else None,
            decided_at=val_at,
        )
        if val is not None
        else None
    )
    frozen = CachedFact(
        pk=fid,
        fact_id=fid,
        subject=getattr(fact, "subject", ""),
        section=getattr(fact, "section", ""),
        predicate=getattr(fact, "predicate", ""),
        target=getattr(fact, "target", ""),
        label=getattr(fact, "label", ""),
        group=getattr(fact, "group", ""),
        region=getattr(fact, "region", ""),
        aspect=getattr(fact, "aspect", ""),
        sex=getattr(fact, "sex", ""),
        works=getattr(fact, "works", 0),
        against=getattr(fact, "against", 0),
        disputed=bool(getattr(fact, "disputed", False)),
        by_people=bool(getattr(fact, "by_people", False)),
        level=getattr(fact, "level", ""),
        in_release=bool(getattr(fact, "in_release", True)),
        edited=bool(getattr(fact, "edited", None)),
        corrected_at=getattr(fact, "corrected_at", None),
        name=getattr(fact, "name", ""),
        author=getattr(fact, "author", ""),
        agree=getattr(fact, "agree", 0),
        question=getattr(fact, "question", 0),
        mine=None,
        game_signal=getattr(fact, "game_signal", None),
        primary_source_url=getattr(fact, "primary_source_url", ""),
        primary_source_label=getattr(fact, "primary_source_label", ""),
        from_species=bool(getattr(fact, "from_species", False)),
        n=getattr(fact, "n", 0),
        of=getattr(fact, "of", 0),
        link=getattr(fact, "link", ""),
        validated=frozen_val,
        validated_at=val_at,
        validated_by_name=val_by_name,
        contentious=bool(getattr(fact, "contentious", False)),
    )
    if fid is not None:
        cache_map[fid] = frozen
    return frozen


def _freeze_sections(sec):
    """Convert knowledge.sections(..., user=None, editing=False) into a lightweight picklable dict."""
    if not sec:
        return {}
    fmap = {}

    def ff(fact):
        return _freeze_fact(fact, fmap) if fact is not None else None

    rel = sec.get("release")
    frozen_rel = (
        SimpleNamespace(
            pk=rel.pk,
            version=rel.version,
            facts=rel.facts,
            sources=rel.sources,
            loaded_at=rel.loaded_at,
        )
        if rel is not None
        else None
    )
    op = sec.get("opened")
    frozen_open = SimpleNamespace(pk=op.pk, subject=op.subject) if op is not None else None
    frozen_keys = [
        SimpleNamespace(
            url=k.url,
            title=k.title,
            citation=k.citation,
            year=k.year,
            complete=k.complete,
        )
        for k in sec.get("keys", ())
    ]
    frozen_lists = [
        {**item, "facts": [ff(f) for f in item["facts"]]}
        for item in sec.get("lists", ())
    ]
    frozen_places = [
        (
            continent,
            [
                {
                    **row,
                    "fact": ff(row["fact"]),
                    "parts": [ff(p) for p in row["parts"]],
                }
                for row in countries
            ],
        )
        for continent, countries in sec.get("places", ())
    ]
    frozen_size = [ff(f) for f in sec.get("size", ())]
    frozen_traits = [
        (part, [(aspect, [ff(f) for f in facts]) for aspect, facts in characters])
        for part, characters in sec.get("traits", ())
    ]
    frozen_dna = [ff(f) for f in sec.get("dna", ())]
    frozen_conflicts = [
        {
            **conflict,
            "sides": [
                {**side, "facts": [ff(f) for f in side.get("facts") or ()]}
                if "facts" in side
                else dict(side)
                for side in conflict["sides"]
            ],
        }
        for conflict in sec.get("conflicts", ())
    ]

    base_sec = {k: v for k, v in sec.items() if k != "works"}
    return {
        **base_sec,
        "release": frozen_rel,
        "opened": frozen_open,
        "keys": frozen_keys,
        "lists": frozen_lists,
        "places": frozen_places,
        "size": frozen_size,
        "traits": frozen_traits,
        "dna": frozen_dna,
        "conflicts": frozen_conflicts,
        "editing": False,
        "editable_sections": set(),
        "can_add_any": False,
    }


def _collect_voted_fact_ids(panel_data):
    """Return the set of fact PKs in ``panel_data`` that have at least one active vote."""
    ids = set()

    def consider(fact):
        if fact is None:
            return
        fid = getattr(fact, "pk", None)
        if fid and ((getattr(fact, "agree", 0) or 0) + (getattr(fact, "question", 0) or 0)) > 0:
            ids.add(fid)

    for item in panel_data.get("lists", ()):
        for f in item.get("facts", ()):
            consider(f)
    for _continent, countries in panel_data.get("places", ()):
        for row in countries:
            consider(row.get("fact"))
            for p in row.get("parts", ()):
                consider(p)
    for f in panel_data.get("size", ()):
        consider(f)
    for _part, characters in panel_data.get("traits", ()):
        for _aspect, facts in characters:
            for f in facts:
                consider(f)
    for f in panel_data.get("dna", ()):
        consider(f)
    for conflict in panel_data.get("conflicts", ()):
        for side in conflict.get("sides", ()):
            for f in side.get("facts") or ():
                consider(f)
    return ids


def overlay_user_votes(panel_data, user, subject):
    """
    Return a shallow copy of cached panel data with per-user ``fact.mine`` overlaid without mutating
    cached objects. Performs 0 DB queries when no votes exist on rendered facts or user is anonymous,
    and queries ``knowledge_vote`` directly by ``fact_id`` (no join to ``knowledge_fact``).
    """
    out = dict(panel_data)
    if not out.get("release"):
        return out
    if not user or not getattr(user, "is_authenticated", False):
        return out

    voted_fact_ids = _collect_voted_fact_ids(out)
    if not voted_fact_ids:
        return out

    from .knowledge_models import KnowledgeVote

    user_votes = list(
        KnowledgeVote.objects.filter(user=user, fact_id__in=voted_fact_ids).values_list(
            "fact_id", "agrees", "updated_at"
        )
    )
    if not user_votes:
        return out

    vote_by_fact = {fid: (agrees, updated_at) for fid, agrees, updated_at in user_votes}
    clones = {}

    def apply_mine(fact):
        if fact is None:
            return None
        fid = fact.pk
        if fid is None or fid not in vote_by_fact:
            return fact
        if fid not in clones:
            cloned = fact.clone() if isinstance(fact, CachedFact) else copy.copy(fact)
            agrees, updated_at = vote_by_fact[fid]
            reviewed_times = [
                t for t in (getattr(cloned, "corrected_at", None), getattr(cloned, "validated_at", None))
                if t is not None
            ]
            reviewed_at = max(reviewed_times) if reviewed_times else None
            if reviewed_at is None or (updated_at is not None and updated_at >= reviewed_at):
                cloned.mine = agrees
            else:
                cloned.mine = None
            clones[fid] = cloned
        return clones[fid]

    out["lists"] = [
        {**item, "facts": [apply_mine(f) for f in item["facts"]]}
        for item in out.get("lists", ())
    ]
    out["places"] = [
        (
            continent,
            [
                {
                    **row,
                    "fact": apply_mine(row["fact"]),
                    "parts": [apply_mine(p) for p in row["parts"]],
                }
                for row in countries
            ],
        )
        for continent, countries in out.get("places", ())
    ]
    out["size"] = [apply_mine(f) for f in out.get("size", ())]
    out["traits"] = [
        (part, [(aspect, [apply_mine(f) for f in facts]) for aspect, facts in characters])
        for part, characters in out.get("traits", ())
    ]
    out["dna"] = [apply_mine(f) for f in out.get("dna", ())]
    out["conflicts"] = [
        {
            **conflict,
            "sides": [
                {**side, "facts": [apply_mine(f) for f in side.get("facts") or ()]}
                if "facts" in side
                else dict(side)
                for side in conflict["sides"]
            ],
        }
        for conflict in out.get("conflicts", ())
    ]
    return out


def get_species_panel_data(species_id):
    """
    Compute or load user-agnostic read-only data for a species page / taxonomy browser panel.
    Keyed by (taxa_ver, media_ver, facts_ver, species_id) for 24h. Raises Http404 if unknown.
    """
    from . import knowledge, morph_game
    from .models import Taxon

    media_ver, facts_ver, taxa_ver = get_versions()
    cache_key = f"taxonomy:sp_panel:v3:{taxa_ver}:{media_ver}:{facts_ver}:{species_id}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    taxon = Taxon.objects.filter(valid_species_id=species_id).first()
    if taxon is None:
        raise Http404("No such species")

    sec = _freeze_sections(
        knowledge.sections(knowledge.species_subject(species_id), None, False, species=taxon)
    )
    images, n_images = knowledge.images(species_id)
    lead = images[0] if images else None
    lead_beetle_id = lead["beetle_id"] if lead else ""
    lead_bbox = lead.get("bbox") if lead else None
    morph_pins = morph_game.species_pins(species_id, lead_beetle_id) if lead_beetle_id and lead_bbox else []
    names_params = (("genus", taxon.genus), ("species", taxon.species), ("subspecies", taxon.subspecies))
    synonyms = [
        SimpleNamespace(
            described_scientific_name=d_name,
            described_scientific_name_authority=d_auth,
        )
        for d_name, d_auth in taxon.synonyms.order_by("year", "described_scientific_name").values_list(
            "described_scientific_name",
            "described_scientific_name_authority",
        )
    ]
    above = [(rank, getattr(taxon, rank)) for rank in ("subfamily", "tribe", "genus") if getattr(taxon, rank)]
    before, after = knowledge.beside("species", "", taxon)
    frozen_taxon = SimpleNamespace(
        pk=taxon.pk,
        valid_species_id=taxon.valid_species_id,
        scientific_name=taxon.scientific_name,
        scientific_name_authority=taxon.scientific_name_authority,
        subfamily=taxon.subfamily,
        tribe=taxon.tribe,
        genus=taxon.genus,
        species=taxon.species,
        subspecies=taxon.subspecies,
    )
    data = {
        "taxon": frozen_taxon,
        "title": taxon.scientific_name,
        "authority": taxon.scientific_name_authority,
        "csv_args": species_id,
        "editing": False,
        **sec,
        "images": images,
        "n_images": n_images,
        "lead_bbox": lead_bbox,
        "morph_pins": morph_pins,
        "all_images": urlencode([(rank, name) for rank, name in names_params if name]),
        "tree": urlencode({"species": species_id}),
        "names": synonyms,
        "above": above,
        "before": before,
        "after": after,
    }
    try:
        cache.set(cache_key, data, CACHE_TTL)
    except Exception:
        pass
    return data


def _group_panel_key(versions, rank, name):
    media_ver, facts_ver, taxa_ver = versions
    return f"taxonomy:grp_panel:v3:{taxa_ver}:{media_ver}:{facts_ver}:{rank}:{(name or '').strip().casefold()}"


def get_group_panel_data(rank, name):
    """
    Compute or load user-agnostic read-only data for a subfamily / tribe / subtribe / genus panel.
    Keyed by (taxa_ver, media_ver, facts_ver, rank, canonical_lower_name) for 24h. Raises Http404 if unknown.
    """
    from . import knowledge, knowledge_people as people
    from .models import Taxon

    if rank not in people.RANKS:
        raise Http404("No such group")

    cache_key = _group_panel_key(get_versions(), rank, name)
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    matched = Taxon.objects.filter(**{f"{rank}__iexact": name}).first()
    if matched is None:
        raise Http404("No such group")
    canonical_name = getattr(matched, rank)
    qs = Taxon.objects.filter(**{rank: canonical_name})
    first = qs.first()
    children = knowledge.children(rank, canonical_name)
    glance_species = qs.count()
    if rank == "subfamily":
        genera_count = qs.filter(genus__gt="").values("genus").distinct().count()
        glance_counts = [("Tribes", len(children)), ("Genera", genera_count), ("Species", glance_species)]
    elif rank in ("tribe", "subtribe"):
        glance_counts = [("Genera", len(children)), ("Species", glance_species)]
    else:
        glance_counts = [("Species", len(children))]

    sec = _freeze_sections(knowledge.sections(f"{rank}:{canonical_name}", None, False))
    above = [
        (r, getattr(first, r))
        for r in ("subfamily", "tribe", "genus")
        if first and people.RANKS.index(r) < people.RANKS.index(rank) and getattr(first, r)
    ]
    before, after = knowledge.beside(rank, canonical_name, first)
    data = {
        "rank": rank,
        "title": canonical_name,
        "children": children,
        "below": knowledge.BELOW[rank],
        "below_title": {"species": "Species", "genus": "Genera", "tribe": "Tribes"}[knowledge.BELOW[rank]],
        "glance_species": glance_species,
        "glance_counts": glance_counts,
        "editing": False,
        **sec,
        "images": [card for card in children if card["thumb"] or card["full"]][:4],
        "before": before,
        "after": after,
        "all_images": urlencode({rank: canonical_name}),
        "above": above,
        "tree": urlencode([*above, (rank, canonical_name)]),
    }
    try:
        cache.set(cache_key, data, CACHE_TTL)
    except Exception:
        pass
    return data


def get_taxon_publications(scope_kind, identifier):
    """
    Lazy-load and cache ALL deduplicated publications for a species or higher taxon under
    ``taxonomy:pubs:{facts_ver}:{scope_kind}:{hash}`` for 24h.
    Returns ``{"title": str, "subject": str, "items": list[dict]}``. Raises Http404 if unknown.
    """
    from . import knowledge, knowledge_people as people
    from .models import Taxon

    if scope_kind != "species" and scope_kind not in people.RANKS:
        raise Http404("No such taxon")

    raw_id = (identifier or "").strip()
    if not raw_id:
        raise Http404("No such taxon")

    norm_id = raw_id if scope_kind == "species" else raw_id.casefold()
    facts_ver = get_facts_version()
    digest = hashlib.sha256(norm_id.encode("utf-8")).hexdigest()[:16]
    cache_key = f"taxonomy:pubs:{facts_ver}:{scope_kind}:{digest}"

    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    if scope_kind == "species":
        taxon = Taxon.objects.filter(valid_species_id=raw_id).first()
        if taxon is None:
            raise Http404("No such species")
        title = taxon.scientific_name
        subject = knowledge.species_subject(taxon.valid_species_id)
    else:
        matched = Taxon.objects.filter(**{f"{scope_kind}__iexact": raw_id}).first()
        if matched is None:
            raise Http404("No such group")
        canonical_name = getattr(matched, scope_kind)
        title = canonical_name
        subject = f"{scope_kind}:{canonical_name}"

    payload = {
        "title": title,
        "subject": subject,
        "items": knowledge.all_works_about(subject),
    }
    try:
        cache.set(cache_key, payload, CACHE_TTL)
    except Exception:
        pass
    return payload


# --- Precomputed compact Taxonomy Search Index -------------------------------------------------------

def _build_search_index():
    """
    Build a compact in-memory search index across Taxon, Synonym, and active KG text tables in at most
    10 bulk SQL queries (3 when no KG release is loaded).
    """
    from . import knowledge
    from .knowledge_edits import LIVE
    from .knowledge_models import (
        KnowledgeConflict,
        KnowledgeDescription,
        KnowledgeEdit,
        KnowledgeEvidence,
        KnowledgeFact,
        KnowledgeKey,
        KnowledgeRelease,
        KnowledgeSource,
    )
    from .knowledge_words import PARTS, SENTENCES, sentence
    from .models import Synonym, Taxon

    subjects = []       # idx -> (rank, name, sid, sf, tr, gn)
    subj_to_idx = {}

    def register_subject(subj_key, rank, name, sid, sf, tr, gn):
        idx = subj_to_idx.get(subj_key)
        if idx is None:
            idx = len(subjects)
            subj_to_idx[subj_key] = idx
            subjects.append((rank, name, sid, sf, tr, gn))
        return idx

    # 1. Taxon rows (1 query)
    higher_seen = {}
    species_entries = []
    taxon_rows = Taxon.objects.values_list(
        "valid_species_id",
        "scientific_name",
        "subfamily",
        "tribe",
        "subtribe",
        "genus",
        "species",
        "subspecies",
        "original_genus",
        "scientific_name_authority",
        "authority",
        "authority_year",
    )
    for sid, sci, sf, tr, subtr, gn, sp_ep, subsp, orig, sci_auth, auth, auth_yr in taxon_rows:
        sf = sf or ""
        tr = tr or ""
        subtr = subtr or ""
        gn = gn or ""
        sp_ep = sp_ep or ""
        subsp = subsp or ""
        orig = orig or ""
        if sf and ("subfamily", sf) not in higher_seen:
            higher_seen[("subfamily", sf)] = (sf, "", "")
            register_subject(f"subfamily:{sf}", "subfamily", sf, "", sf, "", "")
        if tr and ("tribe", tr) not in higher_seen:
            higher_seen[("tribe", tr)] = (sf, tr, "")
            register_subject(f"tribe:{tr}", "tribe", tr, "", sf, tr, "")
        if subtr:
            register_subject(f"subtribe:{subtr}", "subtribe", subtr, "", sf, tr, "")
        if gn and ("genus", gn) not in higher_seen:
            higher_seen[("genus", gn)] = (sf, tr, gn)
            register_subject(f"genus:{gn}", "genus", gn, "", sf, tr, gn)
        if not sci:
            continue
        if sid:
            register_subject(f"species:{sid}", "species", sci, sid, sf, tr, gn)
        auth_line = knowledge._format_authority(sci_auth, auth, auth_yr)
        sci_low = sci.lower()
        name_hay = " ".join(p for p in (sci, sp_ep, subsp) if p).lower()
        subtr_low = subtr.lower()
        orig_low = orig.lower()
        auth_low = auth_line.lower()
        sid_low = (sid or "").lower()
        all_hay = " ".join(
            p for p in (sci, sp_ep, subsp, subtr, orig, auth_line, sid) if p
        ).lower()
        species_entries.append((
            sid or "",
            sci,
            sf,
            tr,
            subtr,
            gn,
            orig,
            auth_line,
            sci_low,
            name_hay,
            subtr_low,
            orig_low,
            auth_low,
            sid_low,
            all_hay,
        ))

    rank_order = {"subfamily": 0, "tribe": 1, "genus": 2}
    higher_entries = []
    for (rank, name), (sf, tr, gn) in higher_seen.items():
        crumbs = " › ".join(p for p in (sf, tr) if p and p != name)
        path_parts = (sf,) if rank == "subfamily" else ((sf, tr) if rank == "tribe" else (sf, tr, gn))
        higher_entries.append((
            rank_order[rank],
            rank,
            name,
            sf,
            tr,
            gn,
            crumbs or rank.capitalize(),
            name.lower(),
            " ".join(p for p in path_parts if p).lower(),
        ))

    # 2. Synonym rows (1 query)
    synonym_entries = []
    syn_rows = (
        Synonym.objects.filter(taxon__isnull=False)
        .order_by("described_scientific_name")
        .values_list(
            "described_scientific_name",
            "described_scientific_name_authority",
            "authority",
            "year",
            "genus",
            "species",
            "subspecies",
            "name_id",
            "taxon__valid_species_id",
            "taxon__scientific_name",
            "taxon__subfamily",
            "taxon__tribe",
            "taxon__genus",
        )
    )
    for syn_name, syn_sci_auth, syn_auth, syn_year, s_gn, s_sp, s_subsp, s_nid, sid, sci, sf, tr, gn in syn_rows:
        if not sci:
            continue
        syn_name = syn_name or ""
        auth_line = knowledge._format_authority(syn_sci_auth, syn_auth, syn_year)
        all_hay = " ".join(
            p for p in (syn_name, syn_sci_auth, syn_auth, syn_year, s_gn, s_sp, s_subsp, s_nid) if p
        ).lower()
        synonym_entries.append((
            syn_name,
            auth_line,
            sid or "",
            sci,
            sf or "",
            tr or "",
            gn or "",
            syn_name.lower(),
            auth_line.lower(),
            all_hay,
        ))

    fact_terms = []
    descriptions = []
    keys = []
    conflicts = []
    sources = []

    # 3. KG text tables (at most 8 queries when a release is loaded)
    has_release = KnowledgeRelease.objects.exists()
    if has_release:
        Kind = KnowledgeEdit.Kind
        Status = KnowledgeEdit.Status

        # 4. Live accepted edits (1 query)
        removed_fact_ids = set()
        edits_by_fact = defaultdict(list)
        for fact_id, kind, status, after, name, adds_source in (
            KnowledgeEdit.objects.filter(status__in=LIVE)
            .order_by("decided_at", "id")
            .values_list("fact_id", "kind", "status", "after", "name", "adds_source")
        ):
            if not fact_id:
                continue
            if kind == Kind.REMOVE and status == Status.ACCEPTED:
                removed_fact_ids.add(fact_id)
            else:
                edits_by_fact[fact_id].append((kind, status, after or {}, name or "", bool(adds_source)))

        # 5. Active facts grouped into distinct terms -> top subjects (1 query)
        term_map = {}
        fact_rows = KnowledgeFact.objects.filter(in_release=True).values_list(
            "fact_id",
            "subject",
            "section",
            "predicate",
            "target",
            "label",
            "group",
            "region",
            "aspect",
            "sex",
            "statement",
            "works",
            "by_people",
        )
        for fid, subj, section, predicate, target, label, group, region, aspect, sex, stmt, works, by_people in fact_rows:
            if fid in removed_fact_ids:
                continue
            s_idx = subj_to_idx.get(subj)
            if s_idx is None:
                continue
            if fid in edits_by_fact:
                parts = {
                    "target": target,
                    "label": label,
                    "group": group,
                    "region": region,
                    "aspect": aspect,
                    "sex": sex,
                }
                for kind, status, after, edit_name, adds_source in edits_by_fact[fid]:
                    accepted = status == Status.ACCEPTED
                    if kind == Kind.CORRECT and accepted:
                        for part, value in after.items():
                            if part in PARTS:
                                parts[part] = value
                        if predicate in SENTENCES:
                            stmt = sentence(edit_name, predicate, parts)
                    if adds_source and not (kind == Kind.ADD and by_people):
                        works += 1
                target = parts["target"]
                label = parts["label"]
                group = parts["group"]
                region = parts["region"]
                aspect = parts["aspect"]
                sex = parts["sex"]

            # Keep compact deduplicated extra words from statement (excluding subject name) so custom phrasing matches
            subj_name_low = subjects[s_idx][1].lower()
            base_hay = " ".join(p for p in (label, group, aspect, region, sex, target) if p).lower()
            stmt_low = (stmt or "").lower()
            extra = ""
            if stmt_low:
                if subj_name_low and stmt_low.startswith(subj_name_low):
                    stmt_tail = stmt_low[len(subj_name_low):].strip()
                else:
                    stmt_tail = stmt_low
                if stmt_tail and stmt_tail not in base_hay:
                    extra = stmt_tail

            term_key = (section, label, group, aspect, region, sex, target, extra)
            entry = term_map.get(term_key)
            if entry is None:
                reason = knowledge._FACT_REASON.get(section, "Fact")
                snippet = knowledge._fact_snippet(section, label, group, aspect, region, stmt)
                hay_low = f"{base_hay} {extra}".strip() if extra else base_hay
                term_map[term_key] = [works, label, reason, snippet, hay_low, {s_idx: works}]
            else:
                if works > entry[0]:
                    entry[0] = works
                prev_w = entry[5].get(s_idx)
                if prev_w is None or works > prev_w:
                    entry[5][s_idx] = works

        for max_w, label, reason, snippet, hay_low, subj_weights in sorted(
            term_map.values(), key=lambda e: (-e[0], e[1])
        ):
            top_subjs = tuple(
                s_idx for s_idx, _ in sorted(subj_weights.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_SUBJECTS_PER_TERM]
            )
            fact_terms.append((reason, snippet, hay_low, top_subjs))

        # 6. Descriptions grouped by (citation, year) (1 query)
        desc_groups = {}
        for subj, citation, year in (
            KnowledgeDescription.objects.order_by("-original", "-year")
            .values_list("subject", "citation", "year")
        ):
            s_idx = subj_to_idx.get(subj)
            if s_idx is None:
                continue
            key = (citation or "", year)
            bucket = desc_groups.get(key)
            if bucket is None:
                desc_groups[key] = [s_idx]
            elif len(bucket) < MAX_SUBJECTS_PER_TERM and s_idx not in bucket:
                bucket.append(s_idx)
        for (citation, year), s_list in desc_groups.items():
            snip = knowledge._clip(citation or str(year or ""))
            descriptions.append((
                f"Described in: {snip}",
                citation.lower(),
                str(year) if year is not None else "",
                tuple(s_list),
            ))

        # 7. Identification keys grouped by (title, citation, year) (1 query)
        key_groups = {}
        for subj, title, citation, year in (
            KnowledgeKey.objects.order_by("-complete", "-year", "title")
            .values_list("subject", "title", "citation", "year")
        ):
            s_idx = subj_to_idx.get(subj)
            if s_idx is None:
                continue
            k = (title or "", citation or "", year)
            bucket = key_groups.get(k)
            if bucket is None:
                key_groups[k] = [s_idx]
            elif len(bucket) < MAX_SUBJECTS_PER_TERM and s_idx not in bucket:
                bucket.append(s_idx)
        for (title, citation, year), s_list in key_groups.items():
            text_low = " ".join(p for p in (title, citation) if p).lower()
            keys.append((
                title,
                citation,
                year,
                title.lower(),
                text_low,
                str(year) if year is not None else "",
                tuple(s_list),
            ))

        # 8. Conflicts grouped by (topic, side_a, side_b) (1 query)
        conflict_groups = {}
        for subj, topic, side_a, side_b in KnowledgeConflict.objects.values_list("subject", "topic", "side_a", "side_b"):
            s_idx = subj_to_idx.get(subj)
            if s_idx is None:
                continue
            k = (topic or "", side_a or "", side_b or "")
            bucket = conflict_groups.get(k)
            if bucket is None:
                conflict_groups[k] = [s_idx]
            elif len(bucket) < MAX_SUBJECTS_PER_TERM and s_idx not in bucket:
                bucket.append(s_idx)
        for (topic, side_a, side_b), s_list in conflict_groups.items():
            sides = " vs ".join(p for p in (side_a, side_b) if p)
            text = f"{topic}: {sides}" if (topic and sides) else (topic or sides)
            hay_low = " ".join(p for p in (topic, side_a, side_b) if p).lower()
            conflicts.append((knowledge._clip(text), hay_low, tuple(s_list)))

        # 9 & 10. Publications (KnowledgeSource + active KnowledgeEvidence) (2 queries)
        src_meta = {
            src_id: (cit or "", doi or "", yr)
            for src_id, cit, doi, yr in KnowledgeSource.objects.values_list("source_id", "citation", "doi", "year")
        }
        src_subjs = defaultdict(list)
        if src_meta:
            for fid, subj, src_id in KnowledgeEvidence.objects.filter(fact__in_release=True).values_list(
                "fact_id", "fact__subject", "source_id"
            ):
                if fid in removed_fact_ids or src_id not in src_meta:
                    continue
                s_idx = subj_to_idx.get(subj)
                if s_idx is None:
                    continue
                bucket = src_subjs[src_id]
                if len(bucket) < MAX_SUBJECTS_PER_TERM and s_idx not in bucket:
                    bucket.append(s_idx)
            for src_id, s_list in src_subjs.items():
                cit, doi, yr = src_meta[src_id]
                text_low = " ".join(p for p in (cit, doi) if p).lower()
                sources.append((
                    cit,
                    doi,
                    yr,
                    doi.lower(),
                    text_low,
                    str(yr) if yr is not None else "",
                    tuple(s_list),
                ))

    return {
        "subjects": tuple(subjects),
        "higher": tuple(higher_entries),
        "species": tuple(species_entries),
        "synonyms": tuple(synonym_entries),
        "has_release": has_release,
        "fact_terms": tuple(fact_terms),
        "descriptions": tuple(descriptions),
        "keys": tuple(keys),
        "conflicts": tuple(conflicts),
        "sources": tuple(sources),
    }


def get_search_index(*, _trigger_warm=True):
    """Return the precomputed search index from process-local RAM or compressed 24h Redis cache."""
    global _local_search
    ver_tag = f"{get_taxa_version()}:{get_texts_version()}"
    cache_key = f"taxonomy:search_idx:{ver_tag}"

    with _local_lock:
        if _local_search is not None and _local_search[0] == ver_tag:
            return _local_search[1]

    index = None
    try:
        blob = cache.get(cache_key)
        if blob is not None:
            index = pickle.loads(zlib.decompress(blob))
    except Exception:
        index = None

    if index is None:
        index = _build_search_index()
        try:
            blob = zlib.compress(pickle.dumps(index, protocol=pickle.HIGHEST_PROTOCOL), level=1)
            cache.set(cache_key, blob, CACHE_TTL)
        except Exception:
            pass
        if _trigger_warm:
            schedule_warm()

    with _local_lock:
        _local_search = (ver_tag, index)
    return index


def _tokens_match_text_and_year(tokens_low, text_low, year_str):
    for tok in tokens_low:
        if tok in text_low:
            continue
        if year_str and len(tok) == 4 and tok == year_str:
            continue
        return False
    return True


def _query_search_index(index, query, limit=40):
    """Execute a fast in-memory full-text query over the precomputed index."""
    from . import knowledge

    q_low = query.lower()
    tokens = knowledge._search_tokens(query)
    tokens_low = [t.lower() for t in tokens]
    results = []
    seen = set()

    def make_item(rank, name, species_id, subfamily, tribe, genus, match_reason, snippet):
        if not name:
            return None
        return {
            "rank": rank,
            "name": name,
            "species_id": species_id or "",
            "subfamily": subfamily or "",
            "tribe": tribe or "",
            "genus": genus or "",
            "match_reason": match_reason,
            "snippet": snippet,
        }

    def add_item(item):
        if not item:
            return False
        key = (item["rank"], item["species_id"] if item["rank"] == "species" else item["name"])
        if key in seen:
            return False
        seen.add(key)
        results.append(item)
        return True

    # 1. Higher taxa
    higher_matches = []
    for r_ord, rank, name, sf, tr, gn, crumbs, name_low, path_low in index["higher"]:
        if all(t in path_low for t in tokens_low) and any(t in name_low for t in tokens_low):
            higher_matches.append((name_low != q_low, not name_low.startswith(q_low), r_ord, name, rank, sf, tr, gn, crumbs))
    higher_matches.sort(key=lambda row: row[:4])
    for _, _, _, name, rank, sf, tr, gn, crumbs in higher_matches:
        add_item(make_item(rank, name, "", sf, tr, gn, rank.capitalize(), crumbs))
        if len(results) >= limit:
            return results[:limit]

    # 2. Species
    matched_species = []
    for row in index["species"]:
        if all(t in row[14] for t in tokens_low):
            matched_species.append(row)

    matched_species.sort(
        key=lambda r: (
            not all(t in r[8] for t in tokens_low),
            not r[8].startswith(q_low),
            f" {q_low}" not in r[8],
            r[8],
        )
    )
    direct_species = []
    authority_bucket = []
    for sid, sci, sf, tr, subtr, gn, orig, auth_line, _sci_low, name_hay, subtr_low, orig_low, auth_low, sid_low, _all_hay in matched_species[:120]:
        if all(t in name_hay for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Species", " › ".join(p for p in (sf, tr, gn) if p)))
        elif sid_low and sid_low == q_low:
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Accepted ID", f"ID: {sid}"))
        elif subtr_low and all(t in subtr_low for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Subtribe", f"Subtribe: {subtr}"))
        elif orig_low and all(t in orig_low for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Original genus", f"Original genus: {orig}"))
        elif auth_low and all(t in auth_low for t in tokens_low):
            authority_bucket.append(make_item("species", sci, sid, sf, tr, gn, "Authority", f"Authority: {auth_line}"))
        elif auth_low and any(t in auth_low for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Authority", f"Authority: {auth_line}"))
        elif orig_low and any(t in orig_low for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Original genus", f"Original genus: {orig}"))
        elif subtr_low and any(t in subtr_low for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Subtribe", f"Subtribe: {subtr}"))
        else:
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Species", " › ".join(p for p in (sf, tr, gn) if p)))

    for item in direct_species:
        add_item(item)
        if len(results) >= limit:
            return results[:limit]

    # 3. Synonyms
    syn_bucket = []
    for syn_name, auth_line, sid, sci, sf, tr, gn, syn_name_low, auth_low, all_hay in index["synonyms"]:
        if not all(t in all_hay for t in tokens_low):
            continue
        only_auth = bool(auth_low) and not any(t in syn_name_low for t in tokens_low) and all(t in auth_low for t in tokens_low)
        reason = "Synonym authority" if only_auth else "Synonym"
        snippet = f"Described as {syn_name}" + (f" ({auth_line})" if auth_line else "")
        syn_bucket.append(make_item("species", sci, sid, sf, tr, gn, reason, knowledge._clip(snippet, 110)))
        if len(syn_bucket) >= 60:
            break

    # 4. Knowledge graph buckets
    fact_bucket = []
    desc_bucket = []
    key_bucket = []
    conflict_bucket = []
    pub_bucket = []

    if index["has_release"]:
        subjects = index["subjects"]

        def resolve_idx(s_idx, reason, snippet):
            r_rank, r_name, r_sid, r_sf, r_tr, r_gn = subjects[s_idx]
            return make_item(r_rank, r_name, r_sid, r_sf, r_tr, r_gn, reason, snippet)

        for reason, snippet, hay_low, subj_indices in index["fact_terms"]:
            if all(t in hay_low for t in tokens_low):
                for s_idx in subj_indices:
                    item = resolve_idx(s_idx, reason, snippet)
                    if item:
                        fact_bucket.append(item)
                    if len(fact_bucket) >= 80:
                        break
            elif len(tokens_low) > 1:
                missing = [t for t in tokens_low if t not in hay_low]
                if len(missing) < len(tokens_low):
                    for s_idx in subj_indices:
                        subj_low = subjects[s_idx][1].lower()
                        if all(t in subj_low for t in missing):
                            item = resolve_idx(s_idx, reason, snippet)
                            if item:
                                fact_bucket.append(item)
                            if len(fact_bucket) >= 80:
                                break
            if len(fact_bucket) >= 80:
                break

        for snippet, cit_low, year_str, subj_indices in index["descriptions"]:
            if not _tokens_match_text_and_year(tokens_low, cit_low, year_str):
                continue
            for s_idx in subj_indices:
                item = resolve_idx(s_idx, "Description", snippet)
                if item:
                    desc_bucket.append(item)
                if len(desc_bucket) >= 40:
                    break
            if len(desc_bucket) >= 40:
                break

        for title, citation, year, title_low, text_low, year_str, subj_indices in index["keys"]:
            if not _tokens_match_text_and_year(tokens_low, text_low, year_str):
                continue
            if title and citation and not all(t in title_low for t in tokens_low):
                text = f"{title} ({citation})"
            else:
                text = title or citation or str(year or "")
            snip = f"Key: {knowledge._clip(text)}"
            for s_idx in subj_indices:
                item = resolve_idx(s_idx, "Key", snip)
                if item:
                    key_bucket.append(item)
                if len(key_bucket) >= 40:
                    break
            if len(key_bucket) >= 40:
                break

        for snippet, hay_low, subj_indices in index["conflicts"]:
            if not all(t in hay_low for t in tokens_low):
                continue
            for s_idx in subj_indices:
                item = resolve_idx(s_idx, "Sources differ", snippet)
                if item:
                    conflict_bucket.append(item)
                if len(conflict_bucket) >= 30:
                    break
            if len(conflict_bucket) >= 30:
                break

        for cit, doi, yr, doi_low, text_low, year_str, subj_indices in index["sources"]:
            if not _tokens_match_text_and_year(tokens_low, text_low, year_str):
                continue
            if doi and any(t in doi_low for t in tokens_low) and doi not in cit:
                text = f"{cit} ({doi})" if cit else doi
            else:
                text = cit or doi or str(yr or "")
            snip = f"Publication: {knowledge._clip(text)}"
            for s_idx in subj_indices:
                item = resolve_idx(s_idx, "Publication", snip)
                if item:
                    pub_bucket.append(item)
                if len(pub_bucket) >= 80:
                    break
            if len(pub_bucket) >= 80:
                break

    # Balanced merge across secondary buckets (matches knowledge.search_all)
    active_buckets = [
        b for b in (authority_bucket, syn_bucket, fact_bucket, desc_bucket, key_bucket, conflict_bucket, pub_bucket) if b
    ]
    if active_buckets and len(results) < limit:
        remaining = limit - len(results)
        share = max(4, remaining // len(active_buckets))
        leftovers = []
        for bucket in active_buckets:
            added = 0
            for idx, item in enumerate(bucket):
                if added >= share or len(results) >= limit:
                    leftovers.extend(bucket[idx:])
                    break
                if add_item(item):
                    added += 1
        for item in leftovers:
            if len(results) >= limit:
                break
            add_item(item)

    return results[:limit]


def search_all_fast(query, limit=40, flagged_only=False, contentious_only=False):
    """
    Search across taxa, synonyms, and active KG tables using the precomputed search index.
    Falls back to the live DB search when ``flagged_only=True``, ``contentious_only=True``
    (or query asks for flagged taxa), or if the index cannot be built.
    """
    from . import knowledge

    cleaned = " ".join((query or "").split())
    if flagged_only or contentious_only or cleaned.lower() == "flagged":
        return knowledge._search_all_db(
            query,
            limit=limit,
            flagged_only=flagged_only,
            contentious_only=contentious_only,
        )
    if cleaned:
        raw_tokens = knowledge._search_tokens(cleaned)
        if len(raw_tokens) > 1 and any(t.lower() == "flagged" for t in raw_tokens):
            return knowledge._search_all_db(
                query,
                limit=limit,
                flagged_only=flagged_only,
                contentious_only=contentious_only,
            )
    if len(cleaned) < 2:
        return []

    digest = hashlib.sha256(f"{cleaned.lower()}|{limit}".encode("utf-8")).hexdigest()[:16]
    q_cache_key = f"taxonomy:search_q:{get_taxa_version()}:{get_texts_version()}:{digest}"
    try:
        cached = cache.get(q_cache_key)
        if cached is not None:
            return cached
    except Exception:
        pass

    try:
        index = get_search_index()
        results = _query_search_index(index, cleaned, limit=limit)
    except Exception:
        logger.warning("Precomputed taxonomy search index failed; falling back to DB search", exc_info=True)
        return knowledge._search_all_db(
            query,
            limit=limit,
            flagged_only=flagged_only,
            contentious_only=contentious_only,
        )

    try:
        cache.set(q_cache_key, results, SEARCH_QUERY_TTL)
    except Exception:
        pass
    return results


def taxonomy_search_fast(field, query):
    """Serve /taxonomy/search/?field=(original_genus|described_name)&query=... from the precomputed index."""
    index = get_search_index()
    q_low = (query or "").strip().lower()
    species_ids = set()
    matches = []

    if field == "original_genus":
        for row in index["species"]:
            orig_low = row[11]
            if orig_low and q_low in orig_low:
                if row[0]:
                    species_ids.add(row[0])
                if row[6]:
                    matches.append(row[6].capitalize())
    elif field == "described_name":
        for syn_name, _auth, sid, _sci, _sf, _tr, _gn, syn_name_low, _auth_low, _all_hay in index["synonyms"]:
            if syn_name_low and q_low in syn_name_low:
                if sid:
                    species_ids.add(sid)
                matches.append(syn_name)
    else:
        raise ValueError(f"Unsupported taxonomy search field: {field}")

    return {
        "species_ids": sorted(species_ids),
        "matches": sorted(set(matches))[:20],
    }


# --- Background & CLI warmer -------------------------------------------------------------------------

def warm_all(*, include_panels=True, include_images=True, include_search=True, go_on=None):
    """
    Precompute and cache the finite Taxonomy Browser payloads in Redis:
    overview cards, tree JSON, batch species images, all Subfamily/Tribe/Genus panels, and search index.
    ``go_on``: asked before each panel that is missing, and before the index, once something was made. When it says no,
    the rest is left for the next time, and ``finished`` is False.
    """
    from .models import Taxon

    t0 = time.monotonic()
    subfamilies = get_overview(_trigger_warm=False)
    get_tree_payload(_trigger_warm=False)

    n_sp_images = _warm_image_lists()[0] if include_images else 0

    n_groups = made = 0
    finished = True
    if include_panels:
        versions = get_versions()
        ranks = ("subfamily", "tribe", "genus")   # the largest first: a visitor would wait for them the longest
        group_keys = set()
        for names in Taxon.objects.values_list(*ranks).distinct():
            group_keys.update((place, name.strip()) for place, name in enumerate(names) if name and name.strip())
        for place, name in sorted(group_keys):
            if go_on is not None:
                if cache.has_key(_group_panel_key(versions, ranks[place], name)):   # made by the part before
                    n_groups += 1
                    continue
                if made and not go_on():
                    finished = False
                    break
            try:
                get_group_panel_data(ranks[place], name)
                n_groups += 1
                made += 1
            except Http404:
                continue

    n_search_species = 0
    if include_search and finished:
        if go_on is None or not made or go_on():
            idx = get_search_index(_trigger_warm=False)
            n_search_species = len(idx.get("species", ()))
        else:
            finished = False

    elapsed_ms = round((time.monotonic() - t0) * 1000)
    return {
        "subfamilies": len(subfamilies),
        "groups": n_groups,
        "species_with_images": n_sp_images,
        "search_species": n_search_species,
        "finished": finished,
        "elapsed_ms": elapsed_ms,
    }


def _collect_taxonomy_preview_targets(max_species_thumbs=12):
    """
    Collect deduplicated (asset_id, image_file, sha256, need_card, need_lead) tuples in visual
    priority order across the Taxonomy Browser:
      1. Subfamily overview cards (320px card)
      2. Tribe, subtribe, and genus daughter cards (320px card)
      3. Top-1 photo per species (720px lead + 320px card)
      4. Remaining initially visible species grid thumbnails up to ``max_species_thumbs`` (320px card)
    """
    from django.db.models import Q
    from . import knowledge
    from .models import Beetles

    max_thumbs = max(0, int(max_species_thumbs or 0))
    targets = {}  # asset_id -> [image_file, sha256, need_card, need_lead]

    def register(asset_id, image_file, sha256, *, need_card=True, need_lead=False):
        if not asset_id or not image_file:
            return
        entry = targets.get(asset_id)
        if entry is None:
            targets[asset_id] = [image_file, sha256 or "", bool(need_card), bool(need_lead)]
        else:
            if need_card:
                entry[2] = True
            if need_lead:
                entry[3] = True

    base_group_qs = knowledge.photo_priority_qs(
        Beetles.objects.filter(
            Q(image_asset__thumb_small__gt="") | Q(image_asset__image_file__gt=""),
            is_deleted=False,
        )
    ).annotate(
        pref_no_thumb=Case(
            When(image_asset__thumb_small__gt="", then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    )

    for rank_field in ("taxon__subfamily", "taxon__tribe", "taxon__subtribe", "taxon__genus"):
        rows = (
            base_group_qs.filter(**{f"{rank_field}__gt": ""})
            .order_by(rank_field, *knowledge.PHOTO_THUMB_PRIORITY_ORDER)
            .distinct(rank_field)
            .values_list("image_asset_id", "image_asset__image_file", "image_asset__image_sha256")
        )
        for asset_id, image_file, sha256 in rows:
            register(asset_id, image_file, sha256, need_card=True, need_lead=False)

    species_rows = (
        _species_images_base_qs(species_id=None)
        .order_by("depicts_valid_name_id", *knowledge.PHOTO_THUMB_PRIORITY_ORDER)
        .values_list(
            "depicts_valid_name_id",
            "image_asset_id",
            "image_asset__image_file",
            "image_asset__image_sha256",
        )
    )
    seen_per_species = defaultdict(set)
    secondary_species_cards = []
    cap_per_species = max(1, max_thumbs)
    for sp_id, asset_id, image_file, sha256 in species_rows:
        if not asset_id or asset_id in seen_per_species[sp_id]:
            continue
        sp_seen = seen_per_species[sp_id]
        idx = len(sp_seen)
        if idx >= cap_per_species:
            continue
        sp_seen.add(asset_id)
        if not image_file:
            continue
        if idx == 0:
            register(asset_id, image_file, sha256, need_card=True, need_lead=True)
        elif idx < max_thumbs:
            secondary_species_cards.append((asset_id, image_file, sha256))

    for asset_id, image_file, sha256 in secondary_species_cards:
        register(asset_id, image_file, sha256, need_card=True, need_lead=False)

    return [
        (asset_id, data[0], data[1], data[2], data[3])
        for asset_id, data in targets.items()
    ]


def warm_taxonomy_previews(max_species_thumbs=12, limit=0):
    """
    Pre-build missing 320px card previews (and 720px lead previews for each species's top photo)
    for images shown in the Taxonomy Browser.

    Assets whose previews already exist on disk are skipped via a pure ``os.path.isfile`` check.
    When any new preview files are written, bumps ``media_ver`` and refreshes cached overview,
    tree, species images, and group panels so cached URLs immediately upgrade to direct
    ``/media/previews/...`` paths.
    """
    from . import image_previews
    from .models import ImageAsset

    t0 = time.monotonic()
    cache.delete(WARM_PREVIEWS_DEBOUNCE_KEY)   # photos that come from here on may ask for the next one
    candidates = _collect_taxonomy_preview_targets(max_species_thumbs=max_species_thumbs)
    cap = max(0, int(limit or 0))

    checked = 0
    skipped = 0
    pending = []
    for asset_id, image_file, sha256, need_card, need_lead in candidates:
        checked += 1
        has_card = (
            not need_card
            or bool(
                image_previews.direct_preview_url_if_exists(
                    asset_id, image_file, sha256, max_side=image_previews.CARD_PREVIEW_MAX_SIDE
                )
            )
        )
        has_lead = (
            not need_lead
            or bool(
                image_previews.direct_preview_url_if_exists(
                    asset_id, image_file, sha256, max_side=image_previews.PREVIEW_MAX_SIDE
                )
            )
        )
        if has_card and has_lead:
            skipped += 1
            continue
        pending.append((asset_id, not has_lead, not has_card))
        if cap and len(pending) >= cap:
            break

    built_card = 0
    built_lead = 0
    failed = 0

    chunk_size = 200
    for start in range(0, len(pending), chunk_size):
        chunk = pending[start : start + chunk_size]
        chunk_ids = [item[0] for item in chunk]
        assets_by_id = {
            a.id: a
            for a in ImageAsset.objects.filter(pk__in=chunk_ids, is_deleted=False).only(
                "id", "image_file", "image_sha256", "thumb_small"
            )
        }
        for asset_id, build_lead, build_card in chunk:
            asset = assets_by_id.get(asset_id)
            if asset is None or not asset.image_file:
                failed += int(build_lead) + int(build_card)
                continue
            if build_lead:
                try:
                    lead_path, _ = image_previews.ensure_preview(asset, max_side=image_previews.PREVIEW_MAX_SIDE)
                    if lead_path is not None:
                        built_lead += 1
                    else:
                        failed += 1
                except Exception:
                    failed += 1
                    logger.warning("Failed warming 720px lead preview for image %s", asset_id, exc_info=True)
            if build_card:
                try:
                    card_path, _ = image_previews.ensure_preview(asset, max_side=image_previews.CARD_PREVIEW_MAX_SIDE)
                    if card_path is not None:
                        built_card += 1
                    else:
                        failed += 1
                except Exception:
                    failed += 1
                    logger.warning("Failed warming 320px card preview for image %s", asset_id, exc_info=True)

    built = built_card + built_lead
    if built > 0:
        bump_media_version(warm=False)
        in_background = _warm_enabled()
        warm_all(include_panels=not in_background, include_images=True, include_search=False)
        if in_background:
            schedule_warm()   # the panels, in parts (warm_in_background)

    elapsed_ms = round((time.monotonic() - t0) * 1000)
    return {
        "checked": checked,
        "built": built,
        "built_card": built_card,
        "built_lead": built_lead,
        "skipped": skipped,
        "failed": failed,
        "elapsed_ms": elapsed_ms,
    }


# --- Event-driven invalidation signals ---------------------------------------------------------------

def _on_featured_image_changed(sender, **kwargs):
    bump_media_version(warm=False)
    try:
        transaction.on_commit(bump_media_version)
    except Exception:
        pass


def _on_synonym_changed(sender, **kwargs):
    bump_taxa_version(warm=False)
    try:
        transaction.on_commit(bump_taxa_version)
    except Exception:
        pass


def _on_facts_changed(sender, **kwargs):
    bump_facts_version(warm=False)
    try:
        transaction.on_commit(bump_facts_version)
    except Exception:
        pass


def people_said_something():
    """
    A flag, an answer in Fact Check or a pin in Morphology: the pages show it, the facts are the same. Throws the
    stored pages away now, and again when it is saved.
    """
    bump_facts_version(warm=False, only_said=True)
    try:
        transaction.on_commit(partial(bump_facts_version, only_said=True))
    except Exception:
        pass


def _on_people_said_something(sender, **kwargs):
    people_said_something()


def _on_fact_avail_source_changed(sender, **kwargs):
    bump_fact_avail_version()
    bump_facts_version(warm=False)
    try:
        transaction.on_commit(bump_fact_avail_version)
        transaction.on_commit(bump_facts_version)
    except Exception:
        pass


def _on_fact_game_answer_changed(sender, instance=None, **kwargs):
    # Most answers stand on no page (knowledge.game_signals): then every stored page is still right.
    from . import knowledge

    if instance is None or knowledge.counts_on_a_page(instance):
        people_said_something()


def _on_part_agreed(sender, instance=None, **kwargs):
    # A species page shows only the parts that are settled (morph_game.species_pins).
    if instance is None or instance.settled:
        people_said_something()


def register_signals():
    """Register post_save/post_delete invalidation hooks once during BeetlesAppConfig.ready()."""
    global _signals_registered
    if _signals_registered:
        return
    _signals_registered = True

    from .fact_game_models import FactGameAnswer, FactGameReader
    from .knowledge_models import (
        KnowledgeConflict,
        KnowledgeDescription,
        KnowledgeEdit,
        KnowledgeEvidence,
        KnowledgeFact,
        KnowledgeKey,
        KnowledgeOpenGroup,
        KnowledgeRelease,
        KnowledgeSource,
        KnowledgeTaxon,
        KnowledgeVote,
    )
    from .models import SpeciesFeaturedImage, Synonym
    from .morph_game_models import MorphPartConsensus

    post_save.connect(_on_featured_image_changed, sender=SpeciesFeaturedImage, dispatch_uid="taxonomy_cache_featured_save")
    post_delete.connect(_on_featured_image_changed, sender=SpeciesFeaturedImage, dispatch_uid="taxonomy_cache_featured_delete")

    post_save.connect(_on_synonym_changed, sender=Synonym, dispatch_uid="taxonomy_cache_synonym_save")
    post_delete.connect(_on_synonym_changed, sender=Synonym, dispatch_uid="taxonomy_cache_synonym_delete")

    fact_avail_models = (
        KnowledgeRelease,
        KnowledgeFact,
        KnowledgeOpenGroup,
        KnowledgeSource,
        KnowledgeEvidence,
    )
    for model in fact_avail_models:
        label = model.__name__.lower()
        post_save.connect(_on_fact_avail_source_changed, sender=model, dispatch_uid=f"taxonomy_cache_{label}_save")
        post_delete.connect(_on_fact_avail_source_changed, sender=model, dispatch_uid=f"taxonomy_cache_{label}_delete")

    fact_only_models = (
        KnowledgeTaxon,
        KnowledgeEdit,
        KnowledgeDescription,
        KnowledgeKey,
        KnowledgeConflict,
    )
    for model in fact_only_models:
        label = model.__name__.lower()
        post_save.connect(_on_facts_changed, sender=model, dispatch_uid=f"taxonomy_cache_{label}_save")
        post_delete.connect(_on_facts_changed, sender=model, dispatch_uid=f"taxonomy_cache_{label}_delete")

    said_models = (
        (KnowledgeVote, _on_people_said_something),
        (FactGameReader, _on_people_said_something),
        (MorphPartConsensus, _on_part_agreed),
    )
    for model, handler in said_models:
        label = model.__name__.lower()
        post_save.connect(handler, sender=model, dispatch_uid=f"taxonomy_cache_{label}_save")
        post_delete.connect(handler, sender=model, dispatch_uid=f"taxonomy_cache_{label}_delete")

    post_save.connect(
        _on_fact_game_answer_changed,
        sender=FactGameAnswer,
        dispatch_uid="taxonomy_cache_factgameanswer_save",
    )
    post_delete.connect(
        _on_fact_game_answer_changed,
        sender=FactGameAnswer,
        dispatch_uid="taxonomy_cache_factgameanswer_delete",
    )
