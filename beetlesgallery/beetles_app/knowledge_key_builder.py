"""
Bifurcating identification key engine (Issue #696, Phase 1).

Builds interactive step-by-step dichotomous keys and full numbered bracketed trees
from existing structured morphology, size, and published-key couplet facts in the
knowledge graph (KnowledgeFact, KnowledgeEvidence, KnowledgeKey, KnowledgeTaxon,
Taxon), overlaid with live accepted KnowledgeEdit changes.

Design invariants:
  * Species-level facts only: genus or higher-taxon facts are NEVER inherited
    downward onto species.
  * Clean facts take precedence: disputed=True and level="doubted" facts are
    ignored whenever clean non-doubted alternatives exist.
  * Polymorphic / overlapping taxa stay in both branches rather than being
    falsely discarded.
  * Fast compact scope matrices, available scopes, initial step payloads, and
    bracketed trees are cached in a small process-local LRU slot and Django's
    cache under a selective key-only version token (taxonomy_key:ver), so
    unrelated fact edits (hosts, places, fungi, enemies, DNA, votes, comments)
    never invalidate the identification key.
"""
from bisect import bisect_right
from collections import Counter, OrderedDict, defaultdict
import copy
from dataclasses import dataclass, field
import hashlib
import logging
import math
import re
import threading
import time
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.urls import reverse
from django.utils.http import urlencode

from . import knowledge, knowledge_edits, morph_game_rules, morph_glossary
from .knowledge_load import link as safe_link
from .knowledge_models import (
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeRelease,
    KnowledgeTaxon,
)
from .knowledge_shared import is_placeholder_name
from .models import Taxon

logger = logging.getLogger(__name__)

INCLUDED_SECTIONS = (KnowledgeFact.Section.TRAITS, KnowledgeFact.Section.SIZE)
INCLUDED_PREDICATES = (
    "has_character_state",
    "has_character_value",
    "has_comparison",
    "has_measurement",
)
VALID_SEXES = ("", "female", "male")
VALID_SOURCE_MODES = ("all", "keys_only")
VALID_SCOPE_RANKS = ("subfamily", "tribe", "subtribe", "genus")

MAX_TREE_SPECIES = 250
MAX_TREE_DEPTH = 14
MAX_TREE_COUPLETS = 500
MAX_CANDIDATES_SHOWN = 200
MAX_TERMINAL_DETAILS = 20
MAX_PUBLISHED_KEYS = 15

KEY_VERSION_KEY = "taxonomy_key:ver"
WARM_DEBOUNCE_KEY = "taxonomy_key:warm:queued"
WARM_DEBOUNCE_SECONDS = 30

CACHE_TTL_SECONDS = 86400
LOCAL_CACHE_MAXSIZE = 32
CHUNK_SIZE = 1000

_LOCAL_LOCK = threading.Lock()
_LOCAL_CACHE: OrderedDict = OrderedDict()
_WARM_STATE = threading.local()
_signals_registered = False

_DASH_NORM_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212]")
_COMMA_DEC_RE = re.compile(r"(\d),(\d)")
_APPROX_PREFIX_RE = re.compile(r"^(?:~|ca\.?|about|approx\.?|around)\s*", re.IGNORECASE)
_NUM_INTERVAL_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*(?:(?:-|to)\s*(\d+(?:\.\d+)?))?\s*"
    r"(mm|cm|um|µm|×|x|times|%|segments?|sutures?|rows?|teeth|denticles?|spines?|tubercles?)?$",
    re.IGNORECASE,
)
_COMPARISON_RE = re.compile(r"^(.+?)\s*(<=|>=|<|>|=)\s*(.+)$")
_IGNORED_STATES = frozenset({"", "-", "n/a", "na", "none recorded", "unknown", "uncertain", "unspecified"})


@dataclass
class SpeciesRecord:
    species_id: str
    subject: str
    scientific_name: str
    authority: str = ""
    subfamily: str = ""
    tribe: str = ""
    subtribe: str = ""
    genus: str = ""
    key_count: int = 0


@dataclass
class CharacterData:
    char_id: str
    label: str
    group: str
    region: str
    aspect: str
    kind: str  # "categorical" or "numeric"
    unit: str = ""
    is_visible: bool = True
    # Primary (clean) postings
    states: dict = field(default_factory=dict)  # state_str -> frozenset[int]
    intervals: dict = field(default_factory=dict)  # sp_idx -> (lo, hi)
    known_species: frozenset = field(default_factory=frozenset)
    # Fallback (disputed / doubted) postings used only when no clean split exists
    doubted_states: dict = field(default_factory=dict)
    doubted_intervals: dict = field(default_factory=dict)
    doubted_species: frozenset = field(default_factory=frozenset)
    # Metadata & scoring weights
    key_species: frozenset = field(default_factory=frozenset)
    high_count: int = 0
    medium_count: int = 0
    low_count: int = 0
    conf_weight: float = 1.0
    visibility_weight: float = 1.25


@dataclass
class ScopeMatrix:
    scope: str
    scope_label: str
    sex: str
    source_mode: str
    total_scope_species: int
    species: list  # list[SpeciesRecord]
    characters: list  # list[CharacterData]
    char_by_id: dict  # char_id -> CharacterData
    species_chars: list  # sp_idx -> tuple[int, ...] of char indices
    published_keys: list  # list[dict]
    total_published_keys: int = 0
    release_version: str = ""

    @property
    def n_species(self):
        return len(self.species)


# --- Pure normalization & parsing helpers ----------------------------------------------------------------


def norm_text(value):
    """Collapse internal whitespace and strip outer spaces."""
    return " ".join(str(value or "").replace("\x00", "").split()).strip()


def title_first(text):
    """Capitalize only the first character, preserving internal casing and terms."""
    cleaned = norm_text(text)
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def norm_state(value):
    """Canonical lowercase state string for categorical characters."""
    cleaned = norm_text(value).rstrip(".,;:")
    low = cleaned.lower()
    if low in _IGNORED_STATES:
        return ""
    return low


def format_number(val):
    """Compact human-readable decimal formatting without trailing zeroes."""
    rounded = round(float(val), 4)
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:.4f}".rstrip("0").rstrip(".")


def parse_numeric_interval(text, default_unit=""):
    """
    Parse a numeric measurement or count/ratio string into ``(lo, hi, unit)``, or ``None``.

    Accepts single numbers ("3", "2.4 mm"), ranges ("1.5-2.0", "2–4", "1.8 to 2.5 mm"),
    decimal commas ("2,5 mm"), and approximate prefixes ("~2.5 mm", "ca. 3 mm").
    """
    raw = norm_text(text)
    if not raw:
        return None
    cleaned = _DASH_NORM_RE.sub("-", raw)
    cleaned = _COMMA_DEC_RE.sub(r"\1.\2", cleaned)
    cleaned = _APPROX_PREFIX_RE.sub("", cleaned)
    match = _NUM_INTERVAL_RE.match(cleaned)
    if not match:
        return None
    try:
        lo = float(match.group(1))
        hi = float(match.group(2)) if match.group(2) is not None else lo
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lo) and math.isfinite(hi)) or lo < 0 or hi < 0:
        return None
    if lo > hi:
        lo, hi = hi, lo
    raw_unit = (match.group(3) or "").lower()
    if raw_unit == "cm":
        lo, hi, unit = lo * 10.0, hi * 10.0, "mm"
    elif raw_unit in ("um", "µm"):
        lo, hi, unit = lo / 1000.0, hi / 1000.0, "mm"
    elif raw_unit == "mm":
        unit = "mm"
    elif raw_unit in ("×", "x", "times"):
        unit = "x"
    elif raw_unit == "%":
        unit = "%"
    else:
        unit = default_unit
    return round(lo, 6), round(hi, 6), unit


def parse_comparison(label, group="", target=""):
    """
    Normalize a ``has_comparison`` label into ``(char_id, char_label, state_label)``.

    Canonicalizes opposing directions so ``"pronotum length > pronotum width"`` and
    ``"pronotum width > pronotum length"`` share one character with opposite states.
    """
    cleaned = norm_text(label)
    if not cleaned:
        return None
    normalized = (
        cleaned.replace(" is greater than or equal to ", " >= ")
        .replace(" is less than or equal to ", " <= ")
        .replace(" is greater than ", " > ")
        .replace(" is less than ", " < ")
        .replace(" is equal to ", " = ")
        .replace(" equals ", " = ")
    )
    match = _COMPARISON_RE.match(normalized)
    if match:
        lhs = norm_text(match.group(1)).lower().rstrip(".,;:")
        op = match.group(2)
        rhs = norm_text(match.group(3)).lower().rstrip(".,;:")
        if lhs and rhs and lhs != rhs:
            flip = {"<": ">", ">": "<", "<=": ">=", ">=": "<=", "=": "="}
            if lhs > rhs:
                lhs, rhs, op = rhs, lhs, flip[op]
            char_id = f"cmp:{lhs}|{rhs}"
            char_label = f"{title_first(lhs)} vs {rhs}"
            state_label = f"{lhs} {op} {rhs}"
            return char_id, char_label, state_label
    fallback_group = norm_text(group).lower() or norm_text(target).lower() or "body"
    state = norm_state(cleaned)
    if not state:
        return None
    return f"cmp:{fallback_group}", f"{title_first(fallback_group)} · comparison", state


def classify_fact_character(section, predicate, target, label, group, region, aspect):
    """
    Map one raw fact row to a normalized character specification, or ``None`` if unusable.

    Returns dict with keys:
      ``char_id``, ``char_label``, ``group``, ``region``, ``aspect``, ``kind``,
      ``state`` (categorical) or ``interval`` (numeric), ``unit``, ``is_visible``.
    """
    grp = norm_text(group)
    reg = norm_text(region)
    asp = norm_text(aspect)
    tgt = norm_text(target)

    if section == KnowledgeFact.Section.SIZE and predicate == "has_measurement":
        parsed = parse_numeric_interval(label, default_unit="mm")
        if parsed is None:
            return None
        lo, hi, unit = parsed
        raw_dim = asp.lower()
        dim = "body length" if raw_dim in ("", "length") else ("body width" if raw_dim == "width" else raw_dim)
        return {
            "char_id": f"size:{dim}",
            "char_label": title_first(dim),
            "group": "body",
            "region": "body",
            "aspect": dim,
            "kind": "numeric",
            "interval": (lo, hi),
            "unit": unit or "mm",
            "is_visible": True,
        }

    if section != KnowledgeFact.Section.TRAITS:
        return None

    is_visible = morph_game_rules.is_visible_trait(reg, grp, asp, tgt)

    if predicate == "has_character_state":
        state = norm_state(label)
        if not state:
            return None
        if grp and asp:
            char_id = f"state:{grp.lower()}|{asp.lower()}"
            char_label = f"{title_first(grp)} · {asp}"
        elif tgt:
            char_id = f"state:{tgt.lower()}"
            char_label = title_first(tgt.replace(".", " · ").replace("_", " "))
        else:
            return None
        return {
            "char_id": char_id,
            "char_label": char_label,
            "group": grp or tgt.split(".", 1)[0],
            "region": reg,
            "aspect": asp,
            "kind": "categorical",
            "state": state,
            "unit": "",
            "is_visible": is_visible,
        }

    if predicate == "has_character_value":
        parsed = parse_numeric_interval(label)
        if parsed is None:
            return None
        lo, hi, unit = parsed
        if grp and asp:
            char_id = f"val:{grp.lower()}|{asp.lower()}"
            char_label = f"{title_first(grp)} · {asp}"
        elif tgt:
            char_id = f"val:{tgt.lower()}"
            char_label = title_first(tgt.replace(".", " · ").replace("_", " "))
        else:
            return None
        return {
            "char_id": char_id,
            "char_label": char_label,
            "group": grp or tgt.split(".", 1)[0],
            "region": reg,
            "aspect": asp,
            "kind": "numeric",
            "interval": (lo, hi),
            "unit": unit,
            "is_visible": is_visible,
        }

    if predicate == "has_comparison":
        parsed = parse_comparison(label, grp, tgt)
        if parsed is None:
            return None
        char_id, char_label, state_label = parsed
        return {
            "char_id": char_id,
            "char_label": char_label,
            "group": grp or "body",
            "region": reg,
            "aspect": asp or "comparison",
            "kind": "categorical",
            "state": state_label,
            "unit": "",
            "is_visible": is_visible,
        }

    return None


def confidence_weight(high_count, medium_count, low_count):
    """Weight characters slightly higher when majority high-confidence, lower when majority low."""
    total = high_count + medium_count + low_count
    if total == 0:
        return 1.0
    if high_count > total / 2:
        return 1.15
    if low_count > total / 2:
        return 0.85
    return 1.0


def format_state_list(states, max_explicit=4):
    """Format a set of categorical states cleanly without unreadably long walls of text."""
    ordered = list(states)
    if not ordered:
        return ""
    if len(ordered) == 1:
        return ordered[0]
    if len(ordered) == 2:
        return f"{ordered[0]} or {ordered[1]}"
    if len(ordered) <= max_explicit:
        return ", ".join(ordered[:-1]) + f", or {ordered[-1]}"
    shown = ordered[: max_explicit - 1]
    remaining = len(ordered) - len(shown)
    noun = "other state" if remaining == 1 else "other states"
    return ", ".join(shown) + f", or {remaining} {noun}"


def format_numeric_lead(op, threshold, unit=""):
    """Format a numeric threshold lead such as '<= 2.5 mm' or '> 4'."""
    num = format_number(threshold)
    suffix = f" {unit}" if unit and unit != "%" else (unit or "")
    symbol = "<=" if op == "le" else ">"
    return f"{symbol} {num}{suffix}"


def nice_threshold(left, right, all_int=False):
    """Pick a clean rounded threshold T in [left, right) for splitting numeric intervals."""
    if all_int:
        return float(math.floor(left + 1e-9))
    mid = 0.5 * (left + right)
    span = right - left
    # Prefer an integer strictly inside the central portion of the gap
    int_cand = round(mid)
    if left + 0.15 * span <= int_cand <= right - 0.15 * span and left < int_cand < right:
        return float(int_cand)
    # Try 1, 2, then 3 decimal places strictly inside (left, right)
    for digits in (1, 2, 3):
        cand = round(mid, digits)
        if left < cand < right:
            return cand
    return round(mid, 4)


# --- Scope parsing & cache management --------------------------------------------------------------------


def normalize_scope(scope):
    """Validate and normalize a scope string ('', 'subfamily:X', 'tribe:X', 'subtribe:X', 'genus:X')."""
    raw = norm_text(scope)
    if not raw or raw.lower() == "global":
        return "", "", ""
    rank, sep, name = raw.partition(":")
    rank = rank.strip().lower()
    name = norm_text(name)
    if not sep or rank not in VALID_SCOPE_RANKS or not name:
        return "", "", ""
    return f"{rank}:{name}", rank, name


def normalize_sex(sex):
    val = norm_text(sex).lower()
    return val if val in VALID_SEXES else ""


def normalize_source_mode(source_mode):
    val = norm_text(source_mode).lower()
    return val if val in VALID_SOURCE_MODES else "all"


def normalize_candidate_subjects(candidate_subjects):
    """Normalize an optional iterable of species subjects ('species:<id>' or raw '<id>') into a frozenset."""
    if candidate_subjects is None:
        return None
    normalized = set()
    for raw in candidate_subjects:
        item = norm_text(raw)
        if not item:
            continue
        if item.startswith("species:"):
            normalized.add(item)
        elif ":" not in item:
            normalized.add(f"species:{item}")
    return frozenset(normalized)


def _new_token():
    return uuid.uuid4().hex[:12]


def _cache_get(cache_key):
    try:
        return cache.get(cache_key)
    except Exception:
        return None


def _cache_set(cache_key, value, ttl=CACHE_TTL_SECONDS):
    try:
        cache.set(cache_key, value, ttl)
    except Exception:
        pass


def get_key_version():
    """Return the selective key-only cache version stamp with 0 DB queries on warm cache hits."""
    try:
        val = cache.get(KEY_VERSION_KEY)
    except Exception:
        val = None
    if val is None:
        fresh = _new_token()
        try:
            if cache.add(KEY_VERSION_KEY, fresh, None):
                val = fresh
            else:
                val = cache.get(KEY_VERSION_KEY) or fresh
        except Exception:
            val = fresh
    return str(val)


def clear_local_cache():
    """Drop per-worker process-local RAM cache only (leaving shared Django cache intact)."""
    with _LOCAL_LOCK:
        _LOCAL_CACHE.clear()


def _is_warming():
    return bool(getattr(_WARM_STATE, "active", False))


def _warm_enabled():
    default_on = getattr(settings, "GAME_RECOMPUTE_IN_BACKGROUND", False)
    return bool(getattr(settings, "TAXONOMY_WARM_IN_BACKGROUND", default_on))


def schedule_key_warm():
    """Queue a debounced Celery background warming task after commit when background tasks are enabled."""
    if _is_warming() or not _warm_enabled():
        return False
    try:
        if not cache.add(WARM_DEBOUNCE_KEY, 1, WARM_DEBOUNCE_SECONDS):
            return False
    except Exception:
        return False

    def _dispatch():
        try:
            from .tasks import warm_taxonomy_key_cache_task
            warm_taxonomy_key_cache_task.apply_async(countdown=2, retry=False)
        except Exception:
            logger.warning("Could not queue warm_taxonomy_key_cache_task", exc_info=True)
            try:
                cache.delete(WARM_DEBOUNCE_KEY)
            except Exception:
                pass

    try:
        transaction.on_commit(_dispatch)
    except Exception:
        _dispatch()
    return True


def bump_key_version(*, warm=True):
    """Advance the key-only cache version stamp, drop local RAM cache, and optionally queue warming."""
    token = _new_token()
    _cache_set(KEY_VERSION_KEY, token, None)
    clear_local_cache()
    if warm:
        schedule_key_warm()
    return token


def clear_key_cache():
    """Invalidate both process-local and versioned Django caches for the identification key."""
    return bump_key_version(warm=False)


def is_key_relevant_fact(instance):
    """Return True when a KnowledgeFact affects the identification key (traits or size only)."""
    if instance is None:
        return False
    return (
        getattr(instance, "section", None) in INCLUDED_SECTIONS
        or getattr(instance, "predicate", None) in INCLUDED_PREDICATES
    )


def is_key_relevant_edit(instance, *, created=False, deleted=False):
    """Return True when a KnowledgeEdit affects live key traits, measurements, or comparisons."""
    if instance is None:
        return False
    pred = getattr(instance, "predicate", "") or ""
    relevant = pred in INCLUDED_PREDICATES
    if not relevant:
        fact_id = getattr(instance, "fact_id", None)
        if fact_id:
            cached_fact = instance._state.fields_cache.get("fact") if hasattr(instance, "_state") else None
            if cached_fact is not None:
                relevant = is_key_relevant_fact(cached_fact)
            else:
                row = KnowledgeFact.objects.filter(pk=fact_id).values_list("section", "predicate").first()
                if row is not None:
                    relevant = row[0] in INCLUDED_SECTIONS or row[1] in INCLUDED_PREDICATES
    if not relevant:
        return False
    status = getattr(instance, "status", "")
    if deleted or created:
        return status in knowledge_edits.LIVE
    return status in knowledge_edits.LIVE or status == KnowledgeEdit.Status.UNDONE


def is_key_relevant_evidence(instance):
    """Return True when a KnowledgeEvidence row marks published key couplet provenance."""
    if instance is None:
        return False
    return "couplet" in (getattr(instance, "where", "") or "").lower()


def _schedule_bump():
    bump_key_version(warm=False)
    try:
        transaction.on_commit(bump_key_version)
    except Exception:
        pass


def _on_key_model_changed(sender, **kwargs):
    _schedule_bump()


def _on_fact_changed(sender, instance=None, **kwargs):
    if is_key_relevant_fact(instance):
        _schedule_bump()


def _on_edit_saved(sender, instance=None, created=False, **kwargs):
    if is_key_relevant_edit(instance, created=created, deleted=False):
        _schedule_bump()


def _on_edit_deleted(sender, instance=None, **kwargs):
    if is_key_relevant_edit(instance, created=False, deleted=True):
        _schedule_bump()


def _on_evidence_changed(sender, instance=None, **kwargs):
    if is_key_relevant_evidence(instance):
        _schedule_bump()


def register_signals():
    """Register selective key-only invalidation signals once during BeetlesAppConfig.ready()."""
    global _signals_registered
    if _signals_registered:
        return
    _signals_registered = True

    for model in (KnowledgeRelease, Taxon, KnowledgeKey):
        label = model.__name__.lower()
        post_save.connect(_on_key_model_changed, sender=model, dispatch_uid=f"taxonomy_key_{label}_save")
        post_delete.connect(_on_key_model_changed, sender=model, dispatch_uid=f"taxonomy_key_{label}_delete")

    post_save.connect(_on_fact_changed, sender=KnowledgeFact, dispatch_uid="taxonomy_key_knowledgefact_save")
    post_delete.connect(_on_fact_changed, sender=KnowledgeFact, dispatch_uid="taxonomy_key_knowledgefact_delete")

    post_save.connect(_on_edit_saved, sender=KnowledgeEdit, dispatch_uid="taxonomy_key_knowledgeedit_save")
    post_delete.connect(_on_edit_deleted, sender=KnowledgeEdit, dispatch_uid="taxonomy_key_knowledgeedit_delete")

    post_save.connect(_on_evidence_changed, sender=KnowledgeEvidence, dispatch_uid="taxonomy_key_knowledgeevidence_save")
    post_delete.connect(_on_evidence_changed, sender=KnowledgeEvidence, dispatch_uid="taxonomy_key_knowledgeevidence_delete")


def _matrix_cache_key(ver, norm_scope, sex, source_mode):
    raw_tag = f"v2|{norm_scope.lower()}|{sex}|{source_mode}"
    digest = hashlib.sha256(raw_tag.encode("utf-8")).hexdigest()[:24]
    return f"taxonomy_key:matrix:{ver}:{digest}"


def _init_step_cache_key(ver, norm_scope, sex, source_mode, include_unrecorded):
    raw_tag = f"v2|{norm_scope.lower()}|{sex}|{source_mode}|{int(bool(include_unrecorded))}"
    digest = hashlib.sha256(raw_tag.encode("utf-8")).hexdigest()[:24]
    return f"taxonomy_key:init_step:{ver}:{digest}"


def _tree_cache_key(ver, norm_scope, sex, source_mode, include_unrecorded, max_species, max_depth):
    raw_tag = (
        f"v2|{norm_scope.lower()}|{sex}|{source_mode}|"
        f"{int(bool(include_unrecorded))}|{int(max_species)}|{int(max_depth)}"
    )
    digest = hashlib.sha256(raw_tag.encode("utf-8")).hexdigest()[:24]
    return f"taxonomy_key:tree:{ver}:{digest}"


def _local_get(cache_key):
    with _LOCAL_LOCK:
        val = _LOCAL_CACHE.get(cache_key)
        if val is not None:
            _LOCAL_CACHE.move_to_end(cache_key)
        return val


def _local_set(cache_key, value):
    with _LOCAL_LOCK:
        _LOCAL_CACHE[cache_key] = value
        _LOCAL_CACHE.move_to_end(cache_key)
        while len(_LOCAL_CACHE) > LOCAL_CACHE_MAXSIZE:
            _LOCAL_CACHE.popitem(last=False)


def _scope_species_rows(scope):
    """
    Resolve valid non-placeholder species rows for ``scope``.
    Returns ``(normalized_scope, scope_label, rows)`` where each row is
    ``(valid_species_id, scientific_name, authority, subfamily, tribe, subtribe, genus)``.
    """
    norm_scope, rank, name = normalize_scope(scope)
    qs = Taxon.objects.all()
    if rank and name:
        qs = qs.filter(**{f"{rank}__iexact": name})
    rows = []
    canonical_name = name
    for sp_id, sci_name, auth, subf, tribe, subtribe, genus in qs.order_by("scientific_name", "valid_species_id").values_list(
        "valid_species_id",
        "scientific_name",
        "scientific_name_authority",
        "subfamily",
        "tribe",
        "subtribe",
        "genus",
    ):
        if not sp_id or is_placeholder_name(sci_name):
            continue
        if rank and not canonical_name:
            canonical_name = {"subfamily": subf, "tribe": tribe, "subtribe": subtribe, "genus": genus}[rank] or name
        elif rank:
            matched_val = {"subfamily": subf, "tribe": tribe, "subtribe": subtribe, "genus": genus}[rank]
            if matched_val:
                canonical_name = matched_val
        rows.append((sp_id, sci_name or sp_id, auth or "", subf or "", tribe or "", subtribe or "", genus or ""))

    if rank and canonical_name:
        norm_scope = f"{rank}:{canonical_name}"
        scope_label = f"{rank.capitalize()}: {canonical_name}"
    elif rank:
        scope_label = f"{rank.capitalize()}: {name}"
    else:
        scope_label = "All taxa (Global)"
    return norm_scope, scope_label, rows


def _iter_live_facts(subjects, sex, is_global=False, fact_ids=None):
    """
    Yield live fact tuples with accepted KnowledgeEdit changes overlaid, never
    hydrating unedited rows into full ORM objects.

    When ``fact_ids`` is given (used by ``source_mode="keys_only"``), queries
    only those primary keys directly rather than scanning every trait row.

    Each yielded tuple is:
      ``(fact_id, subject, section, predicate, target, label, group, region, aspect, sex, level, works, disputed, by_people)``
    """
    fields = (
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
        "level",
        "works",
        "disputed",
        "by_people",
    )
    sex_filter = ["", sex] if sex else None

    if fact_ids is not None:
        id_list = list(fact_ids)
        if not id_list:
            return
        for start in range(0, len(id_list), CHUNK_SIZE):
            chunk = id_list[start : start + CHUNK_SIZE]
            edited_ids = set(
                KnowledgeEdit.objects.filter(
                    status__in=knowledge_edits.LIVE,
                    fact_id__in=chunk,
                ).values_list("fact_id", flat=True)
            )
            base_qs = KnowledgeFact.objects.filter(
                pk__in=chunk,
                subject__startswith="species:",
                section__in=INCLUDED_SECTIONS,
                predicate__in=INCLUDED_PREDICATES,
                in_release=True,
            )
            if sex_filter is not None:
                base_qs = base_qs.filter(sex__in=sex_filter)
            unedited_qs = base_qs.exclude(pk__in=edited_ids) if edited_ids else base_qs
            yield from unedited_qs.values_list(*fields).iterator(chunk_size=2000)

            if edited_ids:
                edited_qs = KnowledgeFact.objects.filter(
                    pk__in=edited_ids,
                    subject__startswith="species:",
                    section__in=INCLUDED_SECTIONS,
                    predicate__in=INCLUDED_PREDICATES,
                    in_release=True,
                )
                for fact in knowledge_edits.put_on(edited_qs, fact_id__in=edited_ids):
                    if sex_filter is not None and (fact.sex or "") not in sex_filter:
                        continue
                    yield (
                        fact.fact_id,
                        fact.subject,
                        fact.section,
                        fact.predicate,
                        fact.target,
                        fact.label,
                        fact.group,
                        fact.region,
                        fact.aspect,
                        fact.sex,
                        fact.level,
                        fact.works,
                        fact.disputed,
                        fact.by_people or bool(fact.edited),
                    )
        return

    if is_global:
        edited_ids = set(
            KnowledgeEdit.objects.filter(
                status__in=knowledge_edits.LIVE,
                predicate__in=INCLUDED_PREDICATES,
                subject__startswith="species:",
            ).values_list("fact_id", flat=True)
        )
        base_qs = KnowledgeFact.objects.filter(
            subject__startswith="species:",
            section__in=INCLUDED_SECTIONS,
            predicate__in=INCLUDED_PREDICATES,
            in_release=True,
        )
        if sex_filter is not None:
            base_qs = base_qs.filter(sex__in=sex_filter)
        unedited_qs = base_qs.exclude(pk__in=edited_ids) if edited_ids else base_qs
        yield from unedited_qs.values_list(*fields).iterator(chunk_size=2000)

        if edited_ids:
            edited_qs = KnowledgeFact.objects.filter(
                pk__in=edited_ids,
                subject__startswith="species:",
                section__in=INCLUDED_SECTIONS,
                predicate__in=INCLUDED_PREDICATES,
                in_release=True,
            )
            for fact in knowledge_edits.put_on(edited_qs, fact_id__in=edited_ids):
                if sex_filter is not None and (fact.sex or "") not in sex_filter:
                    continue
                yield (
                    fact.fact_id,
                    fact.subject,
                    fact.section,
                    fact.predicate,
                    fact.target,
                    fact.label,
                    fact.group,
                    fact.region,
                    fact.aspect,
                    fact.sex,
                    fact.level,
                    fact.works,
                    fact.disputed,
                    fact.by_people or bool(fact.edited),
                )
        return

    subject_list = list(subjects)
    for start in range(0, len(subject_list), CHUNK_SIZE):
        chunk = subject_list[start : start + CHUNK_SIZE]
        edited_ids = set(
            KnowledgeEdit.objects.filter(
                status__in=knowledge_edits.LIVE,
                predicate__in=INCLUDED_PREDICATES,
                subject__in=chunk,
            ).values_list("fact_id", flat=True)
        )
        base_qs = KnowledgeFact.objects.filter(
            subject__in=chunk,
            section__in=INCLUDED_SECTIONS,
            predicate__in=INCLUDED_PREDICATES,
            in_release=True,
        )
        if sex_filter is not None:
            base_qs = base_qs.filter(sex__in=sex_filter)
        unedited_qs = base_qs.exclude(pk__in=edited_ids) if edited_ids else base_qs
        yield from unedited_qs.values_list(*fields).iterator(chunk_size=2000)

        if edited_ids:
            edited_qs = KnowledgeFact.objects.filter(
                pk__in=edited_ids,
                subject__in=chunk,
                section__in=INCLUDED_SECTIONS,
                predicate__in=INCLUDED_PREDICATES,
                in_release=True,
            )
            for fact in knowledge_edits.put_on(edited_qs, subject__in=chunk):
                if sex_filter is not None and (fact.sex or "") not in sex_filter:
                    continue
                yield (
                    fact.fact_id,
                    fact.subject,
                    fact.section,
                    fact.predicate,
                    fact.target,
                    fact.label,
                    fact.group,
                    fact.region,
                    fact.aspect,
                    fact.sex,
                    fact.level,
                    fact.works,
                    fact.disputed,
                    fact.by_people or bool(fact.edited),
                )


def _global_key_couplet_fact_ids(ver=None):
    """Cached global set of species trait/size fact_ids backed by published key couplets."""
    ver = ver or get_key_version()
    cache_key = f"taxonomy_key:couplet_facts:{ver}"
    local_hit = _local_get(cache_key)
    if local_hit is not None:
        return local_hit
    remote_hit = _cache_get(cache_key)
    if remote_hit is not None:
        _local_set(cache_key, remote_hit)
        return remote_hit
    fact_ids = frozenset(
        KnowledgeEvidence.objects.filter(
            supports=True,
            fact__subject__startswith="species:",
            fact__section__in=INCLUDED_SECTIONS,
            fact__predicate__in=INCLUDED_PREDICATES,
            fact__in_release=True,
        )
        .exclude(where="")
        .filter(where__icontains="couplet")
        .values_list("fact_id", flat=True)
        .distinct()
    )
    _cache_set(cache_key, fact_ids, CACHE_TTL_SECONDS)
    _local_set(cache_key, fact_ids)
    return fact_ids


def _key_couplet_fact_ids(subjects, is_global=False, ver=None):
    """Set of fact_ids supported by at least one published identification key couplet."""
    ver = ver or get_key_version()
    cache_key = f"taxonomy_key:couplet_facts:{ver}"
    cached = _local_get(cache_key)
    if cached is not None:
        return cached
    remote = _cache_get(cache_key)
    if remote is not None:
        _local_set(cache_key, remote)
        return remote
    if is_global or len(subjects) > 200:
        return _global_key_couplet_fact_ids(ver=ver)
    return frozenset(
        KnowledgeEvidence.objects.filter(
            supports=True,
            fact__subject__in=list(subjects),
            fact__section__in=INCLUDED_SECTIONS,
            fact__predicate__in=INCLUDED_PREDICATES,
            fact__in_release=True,
        )
        .exclude(where="")
        .filter(where__icontains="couplet")
        .values_list("fact_id", flat=True)
        .distinct()
    )


def _scope_published_keys(subjects, is_global=False):
    """
    Aggregate published KnowledgeKey records across ``subjects``.
    Returns ``(per_subject_count, top_keys_list, total_distinct_keys)``.
    """
    per_subject = Counter()
    by_key = {}

    def _consume_rows(rows):
        for subj, title, year, citation, url, complete in rows:
            if subj not in subjects:
                continue
            per_subject[subj] += 1
            clean_title = norm_text(title) or norm_text(citation)[:120] or "Published key"
            clean_url = safe_link((url or "").strip())
            dedup = (clean_title.casefold(), year or 0, clean_url)
            entry = by_key.get(dedup)
            if entry is None:
                entry = {
                    "title": clean_title,
                    "year": year,
                    "citation": norm_text(citation),
                    "url": clean_url,
                    "complete": bool(complete),
                    "species_subjects": set(),
                }
                by_key[dedup] = entry
            entry["complete"] = entry["complete"] or bool(complete)
            entry["species_subjects"].add(subj)

    if is_global:
        _consume_rows(
            KnowledgeKey.objects.filter(subject__startswith="species:").values_list(
                "subject", "title", "year", "citation", "url", "complete"
            )
        )
    else:
        subject_list = list(subjects)
        for start in range(0, len(subject_list), CHUNK_SIZE):
            chunk = subject_list[start : start + CHUNK_SIZE]
            _consume_rows(
                KnowledgeKey.objects.filter(subject__in=chunk).values_list(
                    "subject", "title", "year", "citation", "url", "complete"
                )
            )

    ranked = sorted(
        by_key.values(),
        key=lambda item: (-len(item["species_subjects"]), -(item["year"] or 0), item["title"].casefold()),
    )
    top_keys = [
        {
            "title": item["title"],
            "year": item["year"],
            "citation": item["citation"],
            "url": item["url"],
            "complete": item["complete"],
            "species_count": len(item["species_subjects"]),
        }
        for item in ranked[:MAX_PUBLISHED_KEYS]
    ]
    return per_subject, top_keys, len(by_key)


def build_scope_matrix(scope="", sex="", source_mode="all"):
    """
    Build (or load from cache) a compact ``ScopeMatrix`` for ``(scope, sex, source_mode)``.
    """
    norm_scope, rank, _ = normalize_scope(scope)
    sex = normalize_sex(sex)
    source_mode = normalize_source_mode(source_mode)
    is_global = not bool(rank)

    ver = get_key_version()
    cache_key = _matrix_cache_key(ver, norm_scope, sex, source_mode)

    local_hit = _local_get(cache_key)
    if local_hit is not None:
        return local_hit

    remote_hit = _cache_get(cache_key)
    if remote_hit is not None:
        _local_set(cache_key, remote_hit)
        return remote_hit

    norm_scope, scope_label, taxon_rows = _scope_species_rows(norm_scope)
    total_scope_species = len(taxon_rows)
    subject_to_taxon = {f"species:{row[0]}": row for row in taxon_rows}

    # If Taxon table is empty in a minimal unit test, fall back to KnowledgeTaxon for Global scope
    if is_global and not subject_to_taxon:
        for subj, name in KnowledgeTaxon.objects.filter(subject__startswith="species:").values_list("subject", "name"):
            if not is_placeholder_name(name):
                sp_id = subj.partition(":")[2]
                subject_to_taxon[subj] = (sp_id, name or sp_id, "", "", "", "", "")
        total_scope_species = len(subject_to_taxon)

    release_obj = KnowledgeRelease.objects.values_list("version", flat=True).first() or ""

    if not subject_to_taxon:
        empty = ScopeMatrix(
            scope=norm_scope,
            scope_label=scope_label,
            sex=sex,
            source_mode=source_mode,
            total_scope_species=0,
            species=[],
            characters=[],
            char_by_id={},
            species_chars=[],
            published_keys=[],
            total_published_keys=0,
            release_version=release_obj,
        )
        _cache_set(cache_key, empty, CACHE_TTL_SECONDS)
        _local_set(cache_key, empty)
        schedule_key_warm()
        return empty

    allowed_subjects = set(subject_to_taxon.keys())
    key_fact_ids = _key_couplet_fact_ids(allowed_subjects, is_global=is_global, ver=ver)

    # First pass: collect raw character entries per species subject
    species_subjects_seen = set()
    char_meta = {}
    clean_cat = defaultdict(lambda: defaultdict(set))  # char_id -> state -> set[subject]
    clean_num = defaultdict(lambda: defaultdict(list))  # char_id -> subject -> list[(lo, hi)]
    doubted_cat = defaultdict(lambda: defaultdict(set))
    doubted_num = defaultdict(lambda: defaultdict(list))
    char_units = defaultdict(Counter)
    char_key_subjects = defaultdict(set)
    char_conf = defaultdict(lambda: [0, 0, 0])  # [high, med, low]

    fact_id_filter = key_fact_ids if source_mode == "keys_only" else None
    for row in _iter_live_facts(allowed_subjects, sex=sex, is_global=is_global, fact_ids=fact_id_filter):
        (
            fact_id,
            subject,
            section,
            predicate,
            target,
            label,
            group,
            region,
            aspect,
            _fact_sex,
            level,
            _works,
            disputed,
            curated,
        ) = row
        if subject not in allowed_subjects:
            continue
        is_key_fact = fact_id in key_fact_ids
        if source_mode == "keys_only" and not is_key_fact:
            continue
        spec = classify_fact_character(section, predicate, target, label, group, region, aspect)
        if spec is None:
            continue

        cid = spec["char_id"]
        if cid not in char_meta:
            char_meta[cid] = {
                "label": spec["char_label"],
                "group": spec["group"],
                "region": spec["region"],
                "aspect": spec["aspect"],
                "kind": spec["kind"],
                "is_visible": spec["is_visible"],
            }
        elif spec["is_visible"] and not char_meta[cid]["is_visible"]:
            char_meta[cid]["is_visible"] = True

        if spec["unit"]:
            char_units[cid][spec["unit"]] += 1

        species_subjects_seen.add(subject)
        if is_key_fact:
            char_key_subjects[cid].add(subject)

        level_low = (level or "").strip().lower()
        is_clean = (not disputed) and (level_low != "doubted")
        if is_clean:
            eff_level = "high" if curated else (level_low or "medium")
            if eff_level == "high":
                char_conf[cid][0] += 1
            elif eff_level == "low":
                char_conf[cid][2] += 1
            else:
                char_conf[cid][1] += 1

            if spec["kind"] == "categorical":
                clean_cat[cid][spec["state"]].add(subject)
            else:
                clean_num[cid][subject].append(spec["interval"])
        else:
            if spec["kind"] == "categorical":
                doubted_cat[cid][spec["state"]].add(subject)
            else:
                doubted_num[cid][subject].append(spec["interval"])

    # Assign compact integer indices to species that have at least one eligible fact
    sorted_subjects = sorted(
        species_subjects_seen,
        key=lambda subj: ((subject_to_taxon[subj][1] or "").casefold(), subject_to_taxon[subj][0]),
    )
    subj_to_idx = {subj: idx for idx, subj in enumerate(sorted_subjects)}

    per_subject_keys, top_keys, total_keys = _scope_published_keys(allowed_subjects, is_global=is_global)

    species_list = [
        SpeciesRecord(
            species_id=subject_to_taxon[subj][0],
            subject=subj,
            scientific_name=subject_to_taxon[subj][1],
            authority=subject_to_taxon[subj][2],
            subfamily=subject_to_taxon[subj][3],
            tribe=subject_to_taxon[subj][4],
            subtribe=subject_to_taxon[subj][5],
            genus=subject_to_taxon[subj][6],
            key_count=per_subject_keys.get(subj, 0),
        )
        for subj in sorted_subjects
    ]

    characters = []
    char_by_id = {}
    sp_char_lists = [[] for _ in range(len(species_list))]

    for cid in sorted(char_meta.keys()):
        meta = char_meta[cid]
        kind = meta["kind"]
        unit = char_units[cid].most_common(1)[0][0] if char_units[cid] else ("mm" if cid.startswith("size:") else "")
        hi_c, med_c, lo_c = char_conf[cid]
        c_weight = confidence_weight(hi_c, med_c, lo_c)
        vis_weight = 1.25 if meta["is_visible"] else 0.45
        key_sp = frozenset(subj_to_idx[s] for s in char_key_subjects.get(cid, ()) if s in subj_to_idx)

        if kind == "categorical":
            c_states = {
                st: frozenset(subj_to_idx[s] for s in subjs if s in subj_to_idx)
                for st, subjs in clean_cat.get(cid, {}).items()
            }
            c_states = {st: idxs for st, idxs in c_states.items() if idxs}
            known_sp = frozenset().union(*c_states.values()) if c_states else frozenset()

            # Doubted fallback only for species lacking a clean fact on this character
            d_states = {}
            for st, subjs in doubted_cat.get(cid, {}).items():
                idxs = frozenset(subj_to_idx[s] for s in subjs if s in subj_to_idx and subj_to_idx[s] not in known_sp)
                if idxs:
                    d_states[st] = idxs
            d_sp = frozenset().union(*d_states.values()) if d_states else frozenset()

            if len(known_sp) + len(d_sp) < 2:
                continue
            char_obj = CharacterData(
                char_id=cid,
                label=meta["label"],
                group=meta["group"],
                region=meta["region"],
                aspect=meta["aspect"],
                kind="categorical",
                unit=unit,
                is_visible=meta["is_visible"],
                states=c_states,
                known_species=known_sp,
                doubted_states=d_states,
                doubted_species=d_sp,
                key_species=key_sp,
                high_count=hi_c,
                medium_count=med_c,
                low_count=lo_c,
                conf_weight=c_weight,
                visibility_weight=vis_weight,
            )
        else:
            c_intervals = {}
            for subj, ivs in clean_num.get(cid, {}).items():
                idx = subj_to_idx[subj]
                c_intervals[idx] = (min(x[0] for x in ivs), max(x[1] for x in ivs))
            known_sp = frozenset(c_intervals.keys())

            d_intervals = {}
            for subj, ivs in doubted_num.get(cid, {}).items():
                idx = subj_to_idx[subj]
                if idx not in c_intervals:
                    d_intervals[idx] = (min(x[0] for x in ivs), max(x[1] for x in ivs))
            d_sp = frozenset(d_intervals.keys())

            if len(known_sp) + len(d_sp) < 2:
                continue
            char_obj = CharacterData(
                char_id=cid,
                label=meta["label"],
                group=meta["group"],
                region=meta["region"],
                aspect=meta["aspect"],
                kind="numeric",
                unit=unit,
                is_visible=meta["is_visible"],
                intervals=c_intervals,
                known_species=known_sp,
                doubted_intervals=d_intervals,
                doubted_species=d_sp,
                key_species=key_sp,
                high_count=hi_c,
                medium_count=med_c,
                low_count=lo_c,
                conf_weight=c_weight,
                visibility_weight=vis_weight,
            )

        c_idx = len(characters)
        characters.append(char_obj)
        char_by_id[cid] = char_obj
        for sp_idx in char_obj.known_species | char_obj.doubted_species:
            sp_char_lists[sp_idx].append(c_idx)

    matrix = ScopeMatrix(
        scope=norm_scope,
        scope_label=scope_label,
        sex=sex,
        source_mode=source_mode,
        total_scope_species=total_scope_species,
        species=species_list,
        characters=characters,
        char_by_id=char_by_id,
        species_chars=[tuple(lst) for lst in sp_char_lists],
        published_keys=top_keys,
        total_published_keys=total_keys,
        release_version=release_obj,
    )
    _cache_set(cache_key, matrix, CACHE_TTL_SECONDS)
    _local_set(cache_key, matrix)
    schedule_key_warm()
    return matrix


def available_scopes():
    """
    Return grouped scope options (subfamilies, tribes, genera) that have trait/size data,
    plus global trait-covered species count. Cached under ``taxonomy_key:scopes:{key_ver}``.
    """
    ver = get_key_version()
    cache_key = f"taxonomy_key:scopes:{ver}"
    cached = _local_get(cache_key)
    if cached is not None:
        return cached
    remote = _cache_get(cache_key)
    if remote is not None:
        _local_set(cache_key, remote)
        return remote

    trait_subjects = set(
        KnowledgeFact.objects.filter(
            subject__startswith="species:",
            section__in=INCLUDED_SECTIONS,
            predicate__in=INCLUDED_PREDICATES,
            in_release=True,
        ).values_list("subject", flat=True).distinct()
    )

    subfamilies = Counter()
    tribes = Counter()
    genera = Counter()
    global_count = 0

    for sp_id, sci_name, subf, tribe, genus in Taxon.objects.values_list(
        "valid_species_id", "scientific_name", "subfamily", "tribe", "genus"
    ):
        if not sp_id or is_placeholder_name(sci_name):
            continue
        if f"species:{sp_id}" not in trait_subjects:
            continue
        global_count += 1
        if subf:
            subfamilies[subf] += 1
        if tribe:
            tribes[tribe] += 1
        if genus:
            genera[genus] += 1

    payload = {
        "global_count": global_count,
        "subfamilies": [{"value": f"subfamily:{k}", "label": k, "count": v} for k, v in sorted(subfamilies.items())],
        "tribes": [{"value": f"tribe:{k}", "label": k, "count": v} for k, v in sorted(tribes.items())],
        "genera": [{"value": f"genus:{k}", "label": k, "count": v} for k, v in sorted(genera.items())],
    }
    _cache_set(cache_key, payload, CACHE_TTL_SECONDS)
    _local_set(cache_key, payload)
    return payload


# --- Optimal binary split algorithm ----------------------------------------------------------------------


def _score_partition(only_a_n, only_b_n, both_n, total_candidates, vis_w, key_w, conf_w):
    """Compute the binary split score using coverage * Shannon entropy * overlap penalty * weights."""
    if only_a_n < 1 or only_b_n < 1:
        return 0.0
    known_exclusive = only_a_n + only_b_n
    coverage = known_exclusive / max(1, total_candidates)
    p = only_a_n / known_exclusive
    balance = -(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p))
    overlap_penalty = 1.0 / (1.0 + both_n / max(1, known_exclusive))
    return coverage * balance * overlap_penalty * vis_w * key_w * conf_w


def _categorical_split(
    char_obj,
    candidates,
    use_doubted=False,
    allowed_states=None,
    strict_shrink=False,
    include_unrecorded=False,
    is_full_pool=False,
):
    """Evaluate the best binary partition for a categorical character over ``candidates``."""
    state_map = char_obj.states
    if use_doubted and char_obj.doubted_states:
        merged = {st: set(idxs) for st, idxs in char_obj.states.items()}
        for st, idxs in char_obj.doubted_states.items():
            merged.setdefault(st, set()).update(idxs)
        state_map = merged

    active = {}
    if is_full_pool and allowed_states is None:
        for st, idxs in state_map.items():
            if idxs:
                active[st] = idxs
    else:
        for st, idxs in state_map.items():
            if allowed_states is not None and st not in allowed_states:
                continue
            hit = idxs if is_full_pool else (idxs & candidates)
            if hit:
                active[st] = hit
    if len(active) < 2:
        return None

    ordered_states = sorted(active.keys(), key=lambda s: (-len(active[s]), s))
    n_states = len(ordered_states)
    n_cand = len(candidates)

    if is_full_pool:
        key_w = 1.30 if char_obj.key_species else 1.0
        known_n = len(char_obj.known_species) + (len(char_obj.doubted_species) if use_doubted else 0)
    else:
        key_w = 1.30 if (char_obj.key_species and not char_obj.key_species.isdisjoint(candidates)) else 1.0
        known_pool = (char_obj.known_species | char_obj.doubted_species) if use_doubted else char_obj.known_species
        known_n = len(known_pool & candidates)
    conf_w = 0.55 if use_doubted else char_obj.conf_weight
    vis_w = char_obj.visibility_weight
    unknown_n = n_cand - known_n

    best = None
    seen_parts = set()

    def _consider(a_states, b_states, set_a, set_b, only_a, only_b, both):
        nonlocal best
        key_pair = (frozenset(a_states), frozenset(b_states))
        if key_pair in seen_parts or (key_pair[1], key_pair[0]) in seen_parts:
            return
        seen_parts.add(key_pair)

        if not only_a or not only_b:
            return
        if strict_shrink:
            next_a_n = len(set_a) + (unknown_n if include_unrecorded else 0)
            next_b_n = len(set_b) + (unknown_n if include_unrecorded else 0)
            if next_a_n >= n_cand or next_b_n >= n_cand:
                return

        score = _score_partition(len(only_a), len(only_b), len(both), n_cand, vis_w, key_w, conf_w)
        # Mild readability tie-breaker favoring partitions with concise state lists
        if len(a_states) > 4 and len(b_states) > 4:
            score *= 0.96
        if best is None or (score, len(only_a) + len(only_b), -len(both)) > (
            best["score"],
            best["known_exclusive"],
            -best["both_count"],
        ):
            # Put the more concise side first as Lead A
            if len(b_states) < len(a_states) or (len(b_states) == len(a_states) and a_states > b_states):
                a_states, b_states = b_states, a_states
                set_a, set_b = set_b, set_a
                only_a, only_b = only_b, only_a

            best = {
                "char_id": char_obj.char_id,
                "char_label": char_obj.label,
                "group": char_obj.group,
                "region": char_obj.region,
                "aspect": char_obj.aspect,
                "kind": "categorical",
                "unit": char_obj.unit,
                "score": score,
                "known_exclusive": len(only_a) + len(only_b),
                "only_a": only_a,
                "only_b": only_b,
                "both": both,
                "both_count": len(both),
                "in_a": set_a,
                "in_b": set_b,
                "unrecorded_count": unknown_n,
                "key_backed": key_w > 1.0,
                "is_visible": char_obj.is_visible,
                "uses_doubted": use_doubted,
                "lead_a": {
                    "kind": "categorical",
                    "states": list(a_states),
                    "label": format_state_list(a_states),
                    "count": len(set_a) + (unknown_n if include_unrecorded else 0),
                    "known_count": len(set_a),
                    "only_count": len(only_a),
                },
                "lead_b": {
                    "kind": "categorical",
                    "states": list(b_states),
                    "label": format_state_list(b_states),
                    "count": len(set_b) + (unknown_n if include_unrecorded else 0),
                    "known_count": len(set_b),
                    "only_count": len(only_b),
                },
            }

    if n_states == 2:
        st_a = (ordered_states[0],)
        st_b = (ordered_states[1],)
        set_a = set(active[st_a[0]])
        set_b = set(active[st_b[0]])
        both = set_a & set_b
        _consider(st_a, st_b, set_a, set_b, set_a - both, set_b - both, both)
    elif n_states <= 6:
        # Exhaustive exact search over all 2^(k-1) - 1 bipartitions (at most 31)
        for mask in range(1, 1 << (n_states - 1)):
            a_st = [ordered_states[0]]
            b_st = []
            for bit in range(n_states - 1):
                if (mask >> bit) & 1:
                    a_st.append(ordered_states[bit + 1])
                else:
                    b_st.append(ordered_states[bit + 1])
            if not b_st:
                continue
            set_a = set().union(*(active[s] for s in a_st))
            set_b = set().union(*(active[s] for s in b_st))
            both = set_a & set_b
            _consider(tuple(a_st), tuple(b_st), set_a, set_b, set_a - both, set_b - both, both)
    else:
        # Precompute species appearing in >= 2 states once so 1-vs-rest splits are O(|state|)
        seen_once = set()
        in_multi = set()
        for sp_set in active.values():
            in_multi.update(seen_once & sp_set)
            seen_once.update(sp_set)

        for i in range(min(n_states, 12)):
            st_i = ordered_states[i]
            rest = tuple(s for s in ordered_states if s != st_i)
            set_a = set(active[st_i])
            both = set_a & in_multi
            only_a = set_a - in_multi
            only_b = seen_once - set_a
            set_b = only_b | both
            _consider((st_i,), rest, set_a, set_b, only_a, only_b, both)

        # Greedy balanced, overlap-minimizing 2-way partition using O(|sp|) incremental counts
        grp_a = [ordered_states[0]]
        set_a = set(active[ordered_states[0]])
        grp_b = [ordered_states[1]]
        set_b = set(active[ordered_states[1]])
        cur_both = len(set_a & set_b)
        cur_oa = len(set_a) - cur_both
        cur_ob = len(set_b) - cur_both
        for st in ordered_states[2:]:
            sp = active[st]
            n_new = 0
            n_in_a_only = 0
            n_in_b_only = 0
            for x in sp:
                in_a = x in set_a
                in_b = x in set_b
                if in_a:
                    if not in_b:
                        n_in_a_only += 1
                elif in_b:
                    n_in_b_only += 1
                else:
                    n_new += 1

            oa_1 = cur_oa + n_new
            ob_1 = cur_ob - n_in_b_only
            both_1 = cur_both + n_in_b_only
            sc_1 = _score_partition(oa_1, ob_1, both_1, n_cand, 1.0, 1.0, 1.0)

            oa_2 = cur_oa - n_in_a_only
            ob_2 = cur_ob + n_new
            both_2 = cur_both + n_in_a_only
            sc_2 = _score_partition(oa_2, ob_2, both_2, n_cand, 1.0, 1.0, 1.0)

            new_a_len = len(set_a) + n_new + n_in_b_only
            new_b_len = len(set_b) + n_new + n_in_a_only
            if sc_1 > sc_2 or (sc_1 == sc_2 and new_a_len <= new_b_len):
                grp_a.append(st)
                set_a.update(sp)
                cur_oa, cur_ob, cur_both = oa_1, ob_1, both_1
            else:
                grp_b.append(st)
                set_b.update(sp)
                cur_oa, cur_ob, cur_both = oa_2, ob_2, both_2

        both = set_a & set_b
        _consider(tuple(grp_a), tuple(grp_b), set_a, set_b, set_a - both, set_b - both, both)

    return best


def _numeric_split(
    char_obj,
    candidates,
    use_doubted=False,
    bounds=None,
    strict_shrink=False,
    include_unrecorded=False,
    is_full_pool=False,
):
    """Evaluate the best binary threshold split for a numeric character over ``candidates``."""
    iv_map = char_obj.intervals
    if use_doubted and char_obj.doubted_intervals:
        iv_map = {**char_obj.doubted_intervals, **char_obj.intervals}

    if is_full_pool:
        records = [(sp, lo, hi) for sp, (lo, hi) in iv_map.items()]
    elif len(iv_map) < len(candidates):
        records = [(sp, lo, hi) for sp, (lo, hi) in iv_map.items() if sp in candidates]
    else:
        records = [(sp, iv_map[sp][0], iv_map[sp][1]) for sp in candidates if sp in iv_map]
    n_known = len(records)
    if n_known < 2:
        return None

    n_cand = len(candidates)
    unknown_n = n_cand - n_known
    if is_full_pool:
        key_w = 1.30 if char_obj.key_species else 1.0
    else:
        key_w = 1.30 if (char_obj.key_species and not char_obj.key_species.isdisjoint(candidates)) else 1.0
    conf_w = 0.55 if use_doubted else char_obj.conf_weight
    vis_w = char_obj.visibility_weight

    sorted_los = sorted(r[1] for r in records)
    sorted_his = sorted(r[2] for r in records)
    pts = sorted(set(sorted_los) | set(sorted_his))
    if len(pts) < 2:
        return None

    all_int = all(abs(v - round(v)) < 1e-9 for v in pts)

    # Generate up to ~40 candidate thresholds cleanly
    if len(pts) <= 41:
        pairs = list(zip(pts, pts[1:]))
    else:
        step = (len(pts) - 1) / 40.0
        idxs = sorted({int(round(i * step)) for i in range(41)})
        sample = [pts[i] for i in idxs]
        pairs = list(zip(sample, sample[1:]))

    bound_lo, bound_hi = bounds if bounds else (None, None)
    thresholds = []
    seen_t = set()
    for left, right in pairs:
        if right <= left:
            continue
        t = nice_threshold(left, right, all_int=all_int)
        if bound_lo is not None and t <= bound_lo + 1e-9:
            continue
        if bound_hi is not None and t >= bound_hi - 1e-9:
            continue
        if t not in seen_t:
            seen_t.add(t)
            thresholds.append(t)

    best_meta = None
    for t in thresholds:
        only_a_n = bisect_right(sorted_his, t)
        only_b_n = n_known - bisect_right(sorted_los, t)
        if only_a_n < 1 or only_b_n < 1:
            continue
        both_n = n_known - only_a_n - only_b_n
        if strict_shrink:
            next_a_n = only_a_n + both_n + (unknown_n if include_unrecorded else 0)
            next_b_n = only_b_n + both_n + (unknown_n if include_unrecorded else 0)
            if next_a_n >= n_cand or next_b_n >= n_cand:
                continue
        score = _score_partition(only_a_n, only_b_n, both_n, n_cand, vis_w, key_w, conf_w)
        if best_meta is None or (score, only_a_n + only_b_n, -both_n) > (
            best_meta[0],
            best_meta[1],
            -best_meta[2],
        ):
            best_meta = (score, only_a_n + only_b_n, both_n, t)

    if best_meta is None:
        return None

    score, known_exc, both_n, best_t = best_meta
    only_a, only_b, both = set(), set(), set()
    for sp, lo, hi in records:
        if hi <= best_t:
            only_a.add(sp)
        elif lo > best_t:
            only_b.add(sp)
        else:
            both.add(sp)

    in_a = only_a | both
    in_b = only_b | both

    return {
        "char_id": char_obj.char_id,
        "char_label": char_obj.label,
        "group": char_obj.group,
        "region": char_obj.region,
        "aspect": char_obj.aspect,
        "kind": "numeric",
        "unit": char_obj.unit,
        "score": score,
        "known_exclusive": known_exc,
        "only_a": only_a,
        "only_b": only_b,
        "both": both,
        "both_count": len(both),
        "in_a": in_a,
        "in_b": in_b,
        "unrecorded_count": unknown_n,
        "key_backed": key_w > 1.0,
        "is_visible": char_obj.is_visible,
        "uses_doubted": use_doubted,
        "threshold": best_t,
        "lead_a": {
            "kind": "numeric",
            "op": "le",
            "threshold": best_t,
            "label": format_numeric_lead("le", best_t, char_obj.unit),
            "count": len(in_a) + (unknown_n if include_unrecorded else 0),
            "known_count": len(in_a),
            "only_count": len(only_a),
        },
        "lead_b": {
            "kind": "numeric",
            "op": "gt",
            "threshold": best_t,
            "label": format_numeric_lead("gt", best_t, char_obj.unit),
            "count": len(in_b) + (unknown_n if include_unrecorded else 0),
            "known_count": len(in_b),
            "only_count": len(only_b),
        },
    }


def _relevant_char_indices(matrix, candidates):
    """Return indices of characters touching at least 2 species in ``candidates``."""
    if len(candidates) >= max(1, matrix.n_species // 4):
        return range(len(matrix.characters))
    counts = Counter()
    for sp_idx in candidates:
        for c_idx in matrix.species_chars[sp_idx]:
            counts[c_idx] += 1
    return [c_idx for c_idx, n in counts.items() if n >= 2]


def rank_splits(
    matrix,
    candidate_indices,
    skipped_chars=None,
    include_unrecorded=False,
    allowed_states_by_char=None,
    bounds_by_char=None,
    strict_shrink=False,
    limit=4,
):
    """
    Score candidate characters and return the top ``limit`` binary splits in deterministic order.
    Prefers clean non-doubted splits; falls back to doubted/disputed facts only if no clean
    character can separate ``candidate_indices``.
    """
    candidates = set(candidate_indices)
    if len(candidates) < 2 or limit <= 0:
        return []
    skipped = set(skipped_chars or ())
    allowed_states_by_char = allowed_states_by_char or {}
    bounds_by_char = bounds_by_char or {}

    char_indices = list(_relevant_char_indices(matrix, candidates))
    n_cand = len(candidates)
    is_full_pool = n_cand == matrix.n_species

    def sort_key(r):
        return (-round(r["score"], 9), -r["known_exclusive"], r["both_count"], r["char_id"])

    def collect(use_doubted):
        scored = []
        if len(char_indices) > limit:
            if use_doubted:
                ordered_indices = sorted(
                    char_indices,
                    key=lambda idx: -(len(matrix.characters[idx].known_species) + len(matrix.characters[idx].doubted_species)),
                )
            else:
                ordered_indices = sorted(
                    char_indices,
                    key=lambda idx: -len(matrix.characters[idx].known_species),
                )
        else:
            ordered_indices = char_indices

        cutoff = 0.0
        for c_idx in ordered_indices:
            char_obj = matrix.characters[c_idx]
            if char_obj.char_id in skipped:
                continue
            if use_doubted and not char_obj.doubted_species:
                continue
            if cutoff > 0.0:
                known_bound = (
                    len(char_obj.known_species) + len(char_obj.doubted_species)
                    if use_doubted
                    else len(char_obj.known_species)
                )
                if known_bound > n_cand:
                    known_bound = n_cand
                max_key_w = 1.30 if char_obj.key_species else 1.0
                max_conf_w = 0.55 if use_doubted else char_obj.conf_weight
                max_score = (known_bound / max(1, n_cand)) * char_obj.visibility_weight * max_key_w * max_conf_w
                if max_score + 1e-8 < cutoff:
                    continue
            if char_obj.kind == "categorical":
                res = _categorical_split(
                    char_obj,
                    candidates,
                    use_doubted=use_doubted,
                    allowed_states=allowed_states_by_char.get(char_obj.char_id),
                    strict_shrink=strict_shrink,
                    include_unrecorded=include_unrecorded,
                    is_full_pool=is_full_pool,
                )
            else:
                res = _numeric_split(
                    char_obj,
                    candidates,
                    use_doubted=use_doubted,
                    bounds=bounds_by_char.get(char_obj.char_id),
                    strict_shrink=strict_shrink,
                    include_unrecorded=include_unrecorded,
                    is_full_pool=is_full_pool,
                )
            if res is not None:
                scored.append(res)
                if len(scored) >= limit:
                    scored.sort(key=sort_key)
                    if len(scored) > limit:
                        del scored[limit:]
                    cutoff = scored[limit - 1]["score"]
        scored.sort(key=sort_key)
        return scored[:limit]

    clean_top = collect(use_doubted=False)
    if clean_top:
        return clean_top
    return collect(use_doubted=True)


def best_split(
    matrix,
    candidate_indices,
    skipped_chars=None,
    include_unrecorded=False,
    allowed_states_by_char=None,
    bounds_by_char=None,
    strict_shrink=False,
):
    """Return the single highest-scoring binary split, or ``None``."""
    ranked = rank_splits(
        matrix,
        candidate_indices,
        skipped_chars=skipped_chars,
        include_unrecorded=include_unrecorded,
        allowed_states_by_char=allowed_states_by_char,
        bounds_by_char=bounds_by_char,
        strict_shrink=strict_shrink,
        limit=1,
    )
    return ranked[0] if ranked else None


# --- Glossary & provenance enrichment --------------------------------------------------------------------


def glossary_for_couplet(group, aspect, lead_a_states=(), lead_b_states=()):
    """Pull matched entomological glossary definitions for a couplet's anatomy & states."""
    facts = [{"label": st} for st in (*lead_a_states, *lead_b_states) if st]
    data = morph_glossary.build_morph_glossary([(group or "", [(aspect or "", facts)])])
    return [{"term": term, "definition": defn} for term, defn in data.get("shown", ())]


def serialize_couplet(split):
    """Convert an internal split dict into a clean JSON-serializable couplet payload."""
    lead_a_states = split["lead_a"].get("states", ()) if split["kind"] == "categorical" else ()
    lead_b_states = split["lead_b"].get("states", ()) if split["kind"] == "categorical" else ()
    return {
        "char_id": split["char_id"],
        "char_label": split["char_label"],
        "group": split["group"],
        "region": split["region"],
        "aspect": split["aspect"],
        "kind": split["kind"],
        "unit": split["unit"],
        "score": round(split["score"], 4),
        "key_backed": split["key_backed"],
        "is_visible": split["is_visible"],
        "uses_doubted": split["uses_doubted"],
        "unrecorded_count": split["unrecorded_count"],
        "both_count": split["both_count"],
        "glossary": glossary_for_couplet(split["group"], split["aspect"], lead_a_states, lead_b_states),
        "lead_a": dict(split["lead_a"]),
        "lead_b": dict(split["lead_b"]),
    }


def _species_summary(rec):
    return {
        "species_id": rec.species_id,
        "subject": rec.subject,
        "scientific_name": rec.scientific_name,
        "authority": rec.authority,
        "genus": rec.genus,
        "tribe": rec.tribe,
        "subfamily": rec.subfamily,
        "key_count": rec.key_count,
        "species_url": reverse("species_page", args=[rec.species_id]),
        "browser_url": f"{reverse('taxonomy_browser')}?{urlencode({'species': rec.species_id})}",
    }


def _terminal_provenance(matrix, candidate_indices, applied_path):
    """
    Enrich narrowed / terminal candidate species (up to MAX_TERMINAL_DETAILS) with
    matched trait citations (KnowledgeEvidence) and published identification keys (KnowledgeKey).
    """
    chosen = sorted(candidate_indices, key=lambda i: matrix.species[i].scientific_name.casefold())[:MAX_TERMINAL_DETAILS]
    subjects = [matrix.species[i].subject for i in chosen]
    if not subjects:
        return []

    path_char_ids = {step["char_id"] for step in applied_path}

    # Fetch live facts for these few species to map path steps -> exact fact citations
    facts_by_sp_char = defaultdict(list)
    fact_ids = []
    if path_char_ids:
        for row in _iter_live_facts(subjects, sex=matrix.sex, is_global=False):
            fact_id, subject, section, predicate, target, label, group, region, aspect, _sex, level, works, disputed, _cur = row
            spec = classify_fact_character(section, predicate, target, label, group, region, aspect)
            if spec is None or spec["char_id"] not in path_char_ids:
                continue
            facts_by_sp_char[(subject, spec["char_id"])].append({
                "fact_id": fact_id,
                "label": label,
                "works": works,
                "disputed": disputed,
                "doubted": (level or "").lower() == "doubted",
            })
            fact_ids.append(fact_id)

    sources_map = knowledge.primary_sources(fact_ids) if fact_ids else {}

    # Published identification keys per species
    keys_by_subject = defaultdict(list)
    for subj, title, year, citation, url, complete in KnowledgeKey.objects.filter(subject__in=subjects).order_by(
        "-complete", "-year", "title"
    ).values_list("subject", "title", "year", "citation", "url", "complete"):
        keys_by_subject[subj].append({
            "title": norm_text(title) or norm_text(citation)[:120] or "Published key",
            "year": year,
            "citation": norm_text(citation),
            "url": safe_link((url or "").strip()),
            "complete": bool(complete),
        })

    out = []
    for sp_idx in chosen:
        rec = matrix.species[sp_idx]
        matched_traits = []
        for step in applied_path:
            raw_matches = facts_by_sp_char.get((rec.subject, step["char_id"]), [])
            clean_matches = [m for m in raw_matches if not m["disputed"] and not m["doubted"]]
            use_matches = clean_matches or raw_matches
            use_matches = sorted(use_matches, key=lambda m: (-m["works"], m["fact_id"]))
            citations = []
            seen_urls = set()
            recorded_values = []
            for m in use_matches:
                if m["label"] not in recorded_values:
                    recorded_values.append(m["label"])
                src = sources_map.get(m["fact_id"])
                if src and src[0] not in seen_urls:
                    seen_urls.add(src[0])
                    citations.append({"url": src[0], "label": src[1]})
            matched_traits.append({
                "char_id": step["char_id"],
                "char_label": step["char_label"],
                "chosen_label": step["lead_label"],
                "recorded_values": recorded_values[:4],
                "unrecorded": len(use_matches) == 0,
                "sources": citations[:3],
            })

        out.append({
            **_species_summary(rec),
            "matched_traits": matched_traits,
            "published_keys": keys_by_subject.get(rec.subject, [])[:10],
        })
    return out


# --- Step-by-step interactive evaluation -----------------------------------------------------------------


def _apply_step(matrix, candidates, step, include_unrecorded, exhausted_chars, allowed_states, numeric_bounds):
    """Apply one decision step from ``path`` to ``candidates`` and update refinement constraints."""
    char_id = str(step.get("char_id") or "")
    char_obj = matrix.char_by_id.get(char_id)
    if char_obj is None:
        return None

    lead = step.get("lead") or {}
    kind = lead.get("kind") or char_obj.kind
    before_count = len(candidates)

    if kind == "categorical" and char_obj.kind == "categorical":
        raw_states = lead.get("states") or ()
        states = [norm_state(s) for s in raw_states if norm_state(s)]
        if not states:
            return None
        state_map = dict(char_obj.states)
        if char_obj.doubted_states:
            for st, idxs in char_obj.doubted_states.items():
                state_map[st] = state_map.get(st, frozenset()) | idxs
        all_known = (char_obj.known_species | char_obj.doubted_species) & candidates
        matched = set()
        for st in states:
            if st in state_map:
                matched.update(state_map[st] & candidates)
        unknown = candidates - all_known
        next_cands = matched | unknown if include_unrecorded else matched
        if len(states) <= 1:
            exhausted_chars.add(char_id)
        else:
            prev = allowed_states.get(char_id)
            allowed_states[char_id] = set(states) if prev is None else (prev & set(states))
        lead_label = norm_text(step.get("label")) or format_state_list(states)
        return {
            "char_id": char_id,
            "char_label": char_obj.label,
            "branch": "b" if step.get("branch") == "b" else "a",
            "lead": {"kind": "categorical", "states": states},
            "lead_label": lead_label,
            "before_count": before_count,
            "after_count": len(next_cands),
            "unrecorded_included": len(unknown) if include_unrecorded else 0,
            "next_candidates": next_cands,
        }

    if kind == "numeric" and char_obj.kind == "numeric":
        op = lead.get("op")
        try:
            threshold = float(lead.get("threshold"))
        except (TypeError, ValueError):
            return None
        if op not in ("le", "gt") or not math.isfinite(threshold):
            return None

        iv_map = {**char_obj.doubted_intervals, **char_obj.intervals} if char_obj.doubted_intervals else char_obj.intervals
        matched = set()
        unknown = set()
        for sp in candidates:
            iv = iv_map.get(sp)
            if iv is None:
                unknown.add(sp)
            else:
                lo, hi = iv
                if (op == "le" and lo <= threshold) or (op == "gt" and hi > threshold):
                    matched.add(sp)
        next_cands = matched | unknown if include_unrecorded else matched
        prev_lo, prev_hi = numeric_bounds.get(char_id, (None, None))
        if op == "le":
            new_hi = threshold if prev_hi is None else min(prev_hi, threshold)
            numeric_bounds[char_id] = (prev_lo, new_hi)
        else:
            new_lo = threshold if prev_lo is None else max(prev_lo, threshold)
            numeric_bounds[char_id] = (new_lo, prev_hi)
        lead_label = norm_text(step.get("label")) or format_numeric_lead(op, threshold, char_obj.unit)
        return {
            "char_id": char_id,
            "char_label": char_obj.label,
            "branch": "b" if step.get("branch") == "b" else "a",
            "lead": {"kind": "numeric", "op": op, "threshold": threshold},
            "lead_label": lead_label,
            "before_count": before_count,
            "after_count": len(next_cands),
            "unrecorded_included": len(unknown) if include_unrecorded else 0,
            "next_candidates": next_cands,
        }

    return None


def peek_cached_initial_step(scope="", sex="", source_mode="all", include_unrecorded=False):
    """
    Non-blocking cache peek for a root ``evaluate_step()`` payload.
    Returns a cached payload dict (0 DB queries) when warm, or ``None`` when cold.
    """
    norm_scope, _, _ = normalize_scope(scope)
    sex = normalize_sex(sex)
    source_mode = normalize_source_mode(source_mode)
    ver = get_key_version()
    cache_key = _init_step_cache_key(ver, norm_scope, sex, source_mode, bool(include_unrecorded))
    local_hit = _local_get(cache_key)
    if local_hit is not None:
        return copy.deepcopy(local_hit)
    remote_hit = _cache_get(cache_key)
    if remote_hit is not None:
        _local_set(cache_key, remote_hit)
        return copy.deepcopy(remote_hit)
    return None


def evaluate_step(
    scope="",
    sex="",
    source_mode="all",
    include_unrecorded=False,
    path=None,
    skipped=None,
    preferred_char="",
    candidate_subjects=None,
):
    """
    Evaluate the current identification key state after replaying ``path``, and compute the
    next optimal bifurcating couplet plus runner-up alternative characters and remaining species.

    ``candidate_subjects`` (optional iterable of ``species:<id>`` or ``<id>``) restricts the
    initial candidate pool cleanly, enabling hybrid AI-to-Key handoff in Phase 4.
    """
    norm_scope, _, _ = normalize_scope(scope)
    sex = normalize_sex(sex)
    source_mode = normalize_source_mode(source_mode)
    include_unrec = bool(include_unrecorded)
    pref = str(preferred_char or "")
    is_root_cacheable = not path and not skipped and not pref and candidate_subjects is None

    init_cache_key = None
    if is_root_cacheable:
        ver = get_key_version()
        init_cache_key = _init_step_cache_key(ver, norm_scope, sex, source_mode, include_unrec)
        local_hit = _local_get(init_cache_key)
        if local_hit is not None:
            return copy.deepcopy(local_hit)
        remote_hit = _cache_get(init_cache_key)
        if remote_hit is not None:
            _local_set(init_cache_key, remote_hit)
            return copy.deepcopy(remote_hit)

    matrix = build_scope_matrix(scope=norm_scope, sex=sex, source_mode=source_mode)
    subject_filter = normalize_candidate_subjects(candidate_subjects)
    if subject_filter is not None:
        candidates = {i for i, rec in enumerate(matrix.species) if rec.subject in subject_filter}
    else:
        candidates = set(range(matrix.n_species))
    initial_pool_count = len(candidates)

    exhausted_chars = set()
    allowed_states = {}
    numeric_bounds = {}
    applied_path = []

    for raw_step in (path or ())[:40]:
        if not isinstance(raw_step, dict):
            continue
        outcome = _apply_step(
            matrix,
            candidates,
            raw_step,
            include_unrecorded=include_unrec,
            exhausted_chars=exhausted_chars,
            allowed_states=allowed_states,
            numeric_bounds=numeric_bounds,
        )
        if outcome is None:
            continue
        candidates = outcome.pop("next_candidates")
        applied_path.append(outcome)

    user_skipped = [str(cid) for cid in (skipped or ()) if cid in matrix.char_by_id]
    excluded = exhausted_chars | set(user_skipped)

    ranked = rank_splits(
        matrix,
        candidates,
        skipped_chars=excluded,
        include_unrecorded=include_unrec,
        allowed_states_by_char=allowed_states,
        bounds_by_char=numeric_bounds,
        limit=4,
    )

    active_split = None
    alternatives = []
    if pref and pref in matrix.char_by_id and pref not in excluded and len(candidates) >= 2:
        pref_char_obj = matrix.char_by_id[pref]
        if pref_char_obj.kind == "categorical":
            active_split = _categorical_split(
                pref_char_obj,
                candidates,
                use_doubted=False,
                allowed_states=allowed_states.get(pref),
                include_unrecorded=include_unrec,
            ) or _categorical_split(
                pref_char_obj,
                candidates,
                use_doubted=True,
                allowed_states=allowed_states.get(pref),
                include_unrecorded=include_unrec,
            )
        else:
            active_split = _numeric_split(
                pref_char_obj,
                candidates,
                use_doubted=False,
                bounds=numeric_bounds.get(pref),
                include_unrecorded=include_unrec,
            ) or _numeric_split(
                pref_char_obj,
                candidates,
                use_doubted=True,
                bounds=numeric_bounds.get(pref),
                include_unrecorded=include_unrec,
            )

    if active_split is not None:
        alternatives = [r for r in ranked if r["char_id"] != active_split["char_id"]][:3]
    elif ranked:
        active_split = ranked[0]
        alternatives = ranked[1:4]

    sorted_cands = sorted(candidates, key=lambda i: matrix.species[i].scientific_name.casefold())
    remaining_count = len(sorted_cands)
    is_terminal = remaining_count <= 1 or active_split is None

    terminal_details = []
    if is_terminal or remaining_count <= MAX_TERMINAL_DETAILS:
        terminal_details = _terminal_provenance(matrix, sorted_cands, applied_path)

    diagnostics = {
        "scope": matrix.scope,
        "scope_label": matrix.scope_label,
        "total_scope_species": matrix.total_scope_species,
        "species_with_traits": matrix.n_species,
        "initial_pool_count": initial_pool_count,
        "total_characters": len(matrix.characters),
        "key_backed_characters": sum(1 for c in matrix.characters if c.key_species),
        "tree_allowed": 0 < initial_pool_count <= MAX_TREE_SPECIES,
        "max_tree_species": MAX_TREE_SPECIES,
        "published_keys": matrix.published_keys,
        "total_published_keys": matrix.total_published_keys,
        "release_version": matrix.release_version,
    }

    payload = {
        "scope": matrix.scope,
        "scope_label": matrix.scope_label,
        "sex": matrix.sex,
        "source_mode": matrix.source_mode,
        "include_unrecorded": include_unrec,
        "path": applied_path,
        "skipped": user_skipped,
        "remaining_count": remaining_count,
        "is_terminal": is_terminal,
        "couplet": serialize_couplet(active_split) if active_split is not None else None,
        "alternatives": [
            {
                "char_id": alt["char_id"],
                "char_label": alt["char_label"],
                "key_backed": alt["key_backed"],
                "is_visible": alt["is_visible"],
                "unrecorded_count": alt["unrecorded_count"],
                "lead_a_count": alt["lead_a"]["count"],
                "lead_b_count": alt["lead_b"]["count"],
            }
            for alt in alternatives
        ],
        "candidates": [_species_summary(matrix.species[i]) for i in sorted_cands[:MAX_CANDIDATES_SHOWN]],
        "candidates_truncated": remaining_count > MAX_CANDIDATES_SHOWN,
        "terminal_details": terminal_details,
        "diagnostics": diagnostics,
    }
    if init_cache_key is not None:
        _cache_set(init_cache_key, payload, CACHE_TTL_SECONDS)
        _local_set(init_cache_key, payload)
        return copy.deepcopy(payload)
    return payload


# --- Full bracketed bifurcating tree generator -----------------------------------------------------------


def build_tree(
    scope="",
    sex="",
    source_mode="all",
    include_unrecorded=False,
    max_species=MAX_TREE_SPECIES,
    max_depth=MAX_TREE_DEPTH,
    candidate_subjects=None,
):
    """
    Build a classic numbered dichotomous bracketed tree for ``scope`` (or an optional subset
    ``candidate_subjects`` for Phase 4 AI handoff) up to ``max_species``.
    Returns numbered couplets, coverage/separability diagnostics, and plain-text export.
    """
    norm_scope, _, _ = normalize_scope(scope)
    sex = normalize_sex(sex)
    source_mode = normalize_source_mode(source_mode)
    include_unrec = bool(include_unrecorded)

    tree_cache_key = None
    if candidate_subjects is None:
        ver = get_key_version()
        tree_cache_key = _tree_cache_key(ver, norm_scope, sex, source_mode, include_unrec, max_species, max_depth)
        cached_tree = _cache_get(tree_cache_key)
        if cached_tree is not None:
            return cached_tree

    matrix = build_scope_matrix(scope=norm_scope, sex=sex, source_mode=source_mode)
    subject_filter = normalize_candidate_subjects(candidate_subjects)
    if subject_filter is not None:
        initial_candidates = {i for i, rec in enumerate(matrix.species) if rec.subject in subject_filter}
    else:
        initial_candidates = set(range(matrix.n_species))
    pool_count = len(initial_candidates)

    base_diag = {
        "scope": matrix.scope,
        "scope_label": matrix.scope_label,
        "total_scope_species": matrix.total_scope_species,
        "species_with_traits": matrix.n_species,
        "initial_pool_count": pool_count,
        "total_characters": len(matrix.characters),
        "key_backed_characters": sum(1 for c in matrix.characters if c.key_species),
        "max_tree_species": max_species,
        "published_keys": matrix.published_keys,
        "total_published_keys": matrix.total_published_keys,
        "release_version": matrix.release_version,
    }

    if pool_count == 0:
        empty_payload = {
            "scope": matrix.scope,
            "scope_label": matrix.scope_label,
            "sex": matrix.sex,
            "source_mode": matrix.source_mode,
            "include_unrecorded": include_unrec,
            "too_large": False,
            "empty": True,
            "couplets": [],
            "plain_text": "",
            "diagnostics": {
                **base_diag,
                "uniquely_separated": 0,
                "couplet_count": 0,
                "unresolved_clusters": 0,
                "max_depth_reached": 0,
            },
        }
        if tree_cache_key is not None:
            _cache_set(tree_cache_key, empty_payload, CACHE_TTL_SECONDS)
        return empty_payload

    if pool_count > max_species:
        too_large_payload = {
            "scope": matrix.scope,
            "scope_label": matrix.scope_label,
            "sex": matrix.sex,
            "source_mode": matrix.source_mode,
            "include_unrecorded": include_unrec,
            "too_large": True,
            "empty": False,
            "message": (
                f"This scope has {pool_count} species with trait records, above the "
                f"{max_species}-species limit for a single full tree. Choose a genus, tribe, "
                f"or smaller subfamily to generate the bracketed tree."
            ),
            "couplets": [],
            "plain_text": "",
            "diagnostics": {
                **base_diag,
                "uniquely_separated": 0,
                "couplet_count": 0,
                "unresolved_clusters": 0,
                "max_depth_reached": 0,
            },
        }
        if tree_cache_key is not None:
            _cache_set(tree_cache_key, too_large_payload, CACHE_TTL_SECONDS)
        return too_large_payload

    couplets = []
    unique_species_ids = set()
    unresolved_clusters = 0
    max_depth_reached = 0

    def _expand(candidates, depth, exhausted, allowed_states, bounds):
        nonlocal unresolved_clusters, max_depth_reached
        max_depth_reached = max(max_depth_reached, depth)

        if len(candidates) == 1:
            sp_idx = next(iter(candidates))
            rec = matrix.species[sp_idx]
            unique_species_ids.add(rec.species_id)
            return {"target_type": "species", "target_couplet": None, "species": _species_summary(rec), "cluster": None}

        if depth >= max_depth or len(couplets) >= MAX_TREE_COUPLETS:
            unresolved_clusters += 1
            cluster = [
                _species_summary(matrix.species[i])
                for i in sorted(candidates, key=lambda idx: matrix.species[idx].scientific_name.casefold())
            ]
            return {"target_type": "cluster", "target_couplet": None, "species": None, "cluster": cluster}

        split = best_split(
            matrix,
            candidates,
            skipped_chars=exhausted,
            include_unrecorded=bool(include_unrecorded),
            allowed_states_by_char=allowed_states,
            bounds_by_char=bounds,
            strict_shrink=True,
        )
        if split is None:
            unresolved_clusters += 1
            cluster = [
                _species_summary(matrix.species[i])
                for i in sorted(candidates, key=lambda idx: matrix.species[idx].scientific_name.casefold())
            ]
            return {"target_type": "cluster", "target_couplet": None, "species": None, "cluster": cluster}

        num = len(couplets) + 1
        node = {
            "number": num,
            "depth": depth,
            "char_id": split["char_id"],
            "char_label": split["char_label"],
            "group": split["group"],
            "aspect": split["aspect"],
            "kind": split["kind"],
            "key_backed": split["key_backed"],
            "is_visible": split["is_visible"],
            "uses_doubted": split["uses_doubted"],
            "unrecorded_count": split["unrecorded_count"],
            "glossary": glossary_for_couplet(
                split["group"],
                split["aspect"],
                split["lead_a"].get("states", ()) if split["kind"] == "categorical" else (),
                split["lead_b"].get("states", ()) if split["kind"] == "categorical" else (),
            ),
            "lead_a": None,
            "lead_b": None,
        }
        couplets.append(node)

        unknown = candidates - (split["in_a"] | split["in_b"])
        cands_a = split["in_a"] | unknown if include_unrecorded else split["in_a"]
        cands_b = split["in_b"] | unknown if include_unrecorded else split["in_b"]

        cid = split["char_id"]
        if split["kind"] == "categorical":
            st_a = split["lead_a"]["states"]
            st_b = split["lead_b"]["states"]
            ex_a = exhausted | ({cid} if len(st_a) <= 1 else set())
            ex_b = exhausted | ({cid} if len(st_b) <= 1 else set())
            al_a = {**allowed_states, cid: set(st_a)} if len(st_a) > 1 else allowed_states
            al_b = {**allowed_states, cid: set(st_b)} if len(st_b) > 1 else allowed_states
            bd_a, bd_b = bounds, bounds
        else:
            t = split["threshold"]
            prev_lo, prev_hi = bounds.get(cid, (None, None))
            ex_a = ex_b = exhausted
            al_a = al_b = allowed_states
            bd_a = {**bounds, cid: (prev_lo, t if prev_hi is None else min(prev_hi, t))}
            bd_b = {**bounds, cid: (t if prev_lo is None else max(prev_lo, t), prev_hi)}

        target_a = _expand(cands_a, depth + 1, ex_a, al_a, bd_a)
        target_b = _expand(cands_b, depth + 1, ex_b, al_b, bd_b)

        node["lead_a"] = {
            "code": f"{num}a",
            "label": split["lead_a"]["label"],
            "species_count": len(cands_a),
            **target_a,
        }
        node["lead_b"] = {
            "code": f"{num}b",
            "label": split["lead_b"]["label"],
            "species_count": len(cands_b),
            **target_b,
        }
        return {"target_type": "couplet", "target_couplet": num, "species": None, "cluster": None}

    root_outcome = _expand(initial_candidates, 0, set(), {}, {})

    # Handle single-species scope cleanly
    single_species = root_outcome["species"] if root_outcome["target_type"] == "species" else None
    root_cluster = root_outcome["cluster"] if root_outcome["target_type"] == "cluster" else None

    plain_lines = [f"Identification key: {matrix.scope_label}"]
    if matrix.sex:
        plain_lines.append(f"Sex filter: {matrix.sex}")
    if matrix.source_mode == "keys_only":
        plain_lines.append("Sources: Published key couplets only")
    plain_lines.append("")
    if single_species:
        plain_lines.append(f"Single species in scope: {single_species['scientific_name']}")
    elif root_cluster:
        names = ", ".join(sp["scientific_name"] for sp in root_cluster)
        plain_lines.append(f"Unresolved group ({len(root_cluster)} species): {names}")
    else:
        for c in couplets:
            for lead in (c["lead_a"], c["lead_b"]):
                if lead["target_type"] == "couplet":
                    dest = f"Couplet {lead['target_couplet']}"
                elif lead["target_type"] == "species":
                    dest = lead["species"]["scientific_name"]
                else:
                    names = ", ".join(sp["scientific_name"] for sp in lead["cluster"][:5])
                    extra = f" (+{len(lead['cluster']) - 5} more)" if len(lead["cluster"]) > 5 else ""
                    dest = f"Unresolved group ({len(lead['cluster'])} species): {names}{extra}"
                plain_lines.append(f"{lead['code']}. {c['char_label']}: {lead['label']} -> {dest}")

    payload = {
        "scope": matrix.scope,
        "scope_label": matrix.scope_label,
        "sex": matrix.sex,
        "source_mode": matrix.source_mode,
        "include_unrecorded": include_unrec,
        "too_large": False,
        "empty": False,
        "single_species": single_species,
        "root_cluster": root_cluster,
        "couplets": couplets,
        "plain_text": "\n".join(plain_lines),
        "diagnostics": {
            **base_diag,
            "uniquely_separated": len(unique_species_ids),
            "couplet_count": len(couplets),
            "unresolved_clusters": unresolved_clusters,
            "max_depth_reached": max_depth_reached,
        },
    }
    if tree_cache_key is not None:
        _cache_set(tree_cache_key, payload, CACHE_TTL_SECONDS)
    return payload


def warm_key_cache(*, include_subfamilies=True, include_keys_only=True):
    """
    Precompute and cache hot Identification Key payloads in Redis and local RAM:
      * available_scopes()
      * Global ScopeMatrix + root evaluate_step() for source_mode="all" and "keys_only"
      * Per-subfamily ScopeMatrix + root evaluate_step() for every subfamily with trait data
    """
    t0 = time.monotonic()
    prev_warming = getattr(_WARM_STATE, "active", False)
    _WARM_STATE.active = True
    try:
        scopes = available_scopes()
        modes = ("all", "keys_only") if include_keys_only else ("all",)
        for mode in modes:
            build_scope_matrix(scope="", sex="", source_mode=mode)
            evaluate_step(scope="", sex="", source_mode=mode, include_unrecorded=False)

        subfamilies_warmed = 0
        if include_subfamilies:
            for item in scopes.get("subfamilies", ()):
                sf_scope = item.get("value") or ""
                if not sf_scope:
                    continue
                build_scope_matrix(scope=sf_scope, sex="", source_mode="all")
                evaluate_step(scope=sf_scope, sex="", source_mode="all", include_unrecorded=False)
                subfamilies_warmed += 1

        elapsed_ms = round((time.monotonic() - t0) * 1000)
        return {
            "version": get_key_version(),
            "global_species": scopes.get("global_count", 0),
            "subfamilies_warmed": subfamilies_warmed,
            "modes_warmed": len(modes),
            "elapsed_ms": elapsed_ms,
        }
    finally:
        _WARM_STATE.active = prev_warming


step = evaluate_step
tree = build_tree
