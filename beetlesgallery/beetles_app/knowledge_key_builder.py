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

from . import knowledge, knowledge_edits, knowledge_key_rules, morph_game_rules, morph_glossary
from .knowledge_load import link as safe_link
from .knowledge_models import (
    KeyLogicRule,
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
MAX_MATRIX_CHARACTERS = 120
MAX_MATRIX_STATES = 16
MAX_RUNNER_UPS = 5

OBS_ERROR_VISIBLE = 0.08
OBS_ERROR_INTERNAL = 0.14
NUMERIC_NEAR_TOLERANCE = 0.15
NUMERIC_NEAR_LIKELIHOOD = 0.35
NOVELTY_ALERT_MESSAGE = (
    "No known species matches all selected descriptions cleanly. "
    "Double-check the highlighted observations, or this specimen may belong "
    "to a species not yet covered in this key."
)

KEY_VERSION_KEY = "taxonomy_key:ver"
WARM_DEBOUNCE_KEY = "taxonomy_key:warm:queued"
WARM_DEBOUNCE_SECONDS = 30

CACHE_TTL_SECONDS = 7 * 86400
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
_NEG_PREFIXES = ("non-", "non ", "without ", "lacking ", "no ")
_ARTICLE_PREFIXES = ("a ", "an ", "any ")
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
    ratio_explanation: str = ""
    is_visible: bool = True
    # Primary (clean) postings: ONLY positive states in ``states``; explicit negations in ``excluded_states``
    states: dict = field(default_factory=dict)  # positive state_str -> frozenset[int]
    excluded_states: dict = field(default_factory=dict)  # positive base_str -> frozenset[int] ("not X")
    intervals: dict = field(default_factory=dict)  # sp_idx -> (lo, hi)
    known_species: frozenset = field(default_factory=frozenset)
    # Fallback (disputed / doubted) postings used only when no clean split exists
    doubted_states: dict = field(default_factory=dict)
    doubted_excluded_states: dict = field(default_factory=dict)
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


def _strip_not_prefix(st):
    """If normalized lowercase ``st`` starts with ``'not '``, return the remainder else ``''``."""
    if st.startswith("not "):
        return st[4:].strip()
    return ""


def _strip_neg_prefix(st):
    """If normalized lowercase ``st`` starts with a negation prefix, return the remainder else ``''``."""
    for prefix in _NEG_PREFIXES:
        if st.startswith(prefix):
            rem = st[len(prefix):]
            if prefix.startswith("non"):
                rem = rem.lstrip("- ")
            return rem.strip()
    return ""


def _strip_leading_article(st):
    """Strip a single leading English indefinite article from a normalized lowercase term."""
    for art in _ARTICLE_PREFIXES:
        if st.startswith(art):
            return st[len(art):].strip()
    return st


def _split_lead_label_parts(label):
    """Split a formatted categorical lead label on commas and ``' or '`` in strictly linear time."""
    cleaned = norm_text(label).lower()
    if not cleaned:
        return []
    parts = []
    for chunk in cleaned.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if chunk.startswith("or "):
            chunk = chunk[3:].strip()
        for sub in chunk.split(" or "):
            st = norm_state(sub)
            if st:
                parts.append(st)
    return parts


def parse_negated_state(state, positive_terms=None):
    """
    Detect whether a categorical state string is a logical negation of a positive base state.

    Returns ``(is_negated, base_term)``:
      * Explicit ``"not <X>"`` always maps to ``(True, "<X>")``.
      * ``"non-<X>"``, ``"non <X>"``, ``"without <X>"``, ``"lacking <X>"``, and ``"no <X>"``
        map to ``(True, matched_positive)`` when ``<X>`` (or ``"with <X>"``) is in ``positive_terms``.
      * Otherwise returns ``(False, normalized_state)``.
    """
    st = norm_state(state)
    if not st:
        return False, ""
    not_rem = _strip_not_prefix(st)
    if not_rem:
        base = norm_state(not_rem)
        if base and not _strip_not_prefix(base):
            return True, base
    if positive_terms:
        pref_rem = _strip_neg_prefix(st)
        if pref_rem:
            raw_base = norm_state(pref_rem)
            if raw_base:
                trimmed = norm_state(_strip_leading_article(raw_base))
                for cand in (raw_base, trimmed, f"with {raw_base}", f"with {trimmed}"):
                    if cand and cand in positive_terms:
                        return True, cand
    return False, st


def classify_character_states(raw_clean, raw_doubted=None):
    """
    Separate raw categorical state postings into positive ``states`` and logical ``excluded_states``.
    Guarantees negated states like ``"not convex"`` never live alongside ``"convex"`` in positive states.
    """
    all_raw = set(raw_clean.keys())
    if raw_doubted:
        all_raw.update(raw_doubted.keys())
    candidate_positives = {
        st for st in all_raw
        if st and not _strip_not_prefix(st) and not _strip_neg_prefix(st)
    }

    def _partition(raw_map):
        pos = defaultdict(set)
        excl = defaultdict(set)
        for raw_st, items in (raw_map or {}).items():
            is_neg, base = parse_negated_state(raw_st, positive_terms=candidate_positives)
            if not base:
                continue
            if is_neg:
                excl[base].update(items)
            else:
                pos[base].update(items)
        return pos, excl

    c_pos, c_excl = _partition(raw_clean)
    d_pos, d_excl = _partition(raw_doubted) if raw_doubted else (defaultdict(set), defaultdict(set))
    return c_pos, c_excl, d_pos, d_excl


def lead_has_negation_tautology(label, states=(), exclude_states=()):
    """
    Return True if a lead illegally combines a positive state ``X`` with its own negation ``not X``.
    """
    pos_set = {norm_state(s) for s in (states or ()) if norm_state(s)}
    excl_set = {norm_state(s) for s in (exclude_states or ()) if norm_state(s)}
    if pos_set & excl_set:
        return True
    for st in pos_set:
        is_neg, base = parse_negated_state(st, positive_terms=pos_set)
        if is_neg and base in pos_set:
            return True
    parts = _split_lead_label_parts(label)
    if len(parts) >= 2:
        part_set = set(parts)
        part_pos = set()
        part_neg = set()
        for part in parts:
            is_neg, base = parse_negated_state(part, positive_terms=part_set)
            if is_neg:
                part_neg.add(base)
            else:
                part_pos.add(part)
        if part_pos & part_neg:
            return True
    return False


def format_number(val):
    """Compact human-readable decimal formatting without trailing zeroes."""
    rounded = round(float(val), 4)
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:.4f}".rstrip("0").rstrip(".")


def parse_numeric_interval(text, default_unit=""):
    """
    Parse a numeric measurement or count/ratio string into ``(lo, hi, unit)``, or ``None``.

    Accepts single numbers ("3", "2.4 mm"), ranges ("1.5-2.0", "2 to 4", "1.8 to 2.5 mm"),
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


# Explicit numerator / denominator definitions for standard scolytine ratios so users
# always see what is divided by what rather than an ambiguous "Pronotum · ratio" heading.
RATIO_CHARACTER_SPECS = {
    "val:body|ratio": (
        "Body length / width ratio",
        "Total body length divided by body width",
    ),
    "val:pronotum|ratio": (
        "Pronotum length / width ratio",
        "Pronotum length divided by pronotum width",
    ),
    "val:elytra|ratio": (
        "Elytra length / width ratio",
        "Elytra length divided by combined elytra width",
    ),
    "val:elytral declivity|ratio": (
        "Elytral declivity / elytra length ratio",
        "Elytral declivity length divided by total elytra length",
    ),
    "val:elytral disc|ratio": (
        "Elytral disc / elytra length ratio",
        "Elytral disc length divided by total elytra length",
    ),
    "val:pronotal disc|ratio": (
        "Pronotal disc / pronotum length ratio",
        "Pronotal disc length divided by total pronotum length",
    ),
    "val:antennal club|ratio": (
        "Antennal club length / width ratio",
        "Antennal club length divided by antennal club width",
    ),
    "val:eye|ratio": (
        "Eye length / width ratio",
        "Compound eye length divided by eye width",
    ),
    "val:scutellum|ratio": (
        "Scutellum length / width ratio",
        "Scutellum length divided by scutellum width",
    ),
    "val:aedeagus|ratio": (
        "Aedeagus length / width ratio",
        "Aedeagus length divided by aedeagus width",
    ),
    "val:penis|ratio": (
        "Penis length / width ratio",
        "Penis length divided by penis width",
    ),
    "val:procoxa|ratio": (
        "Procoxa separation / width ratio",
        "Distance between procoxae divided by procoxa width",
    ),
    "val:mesocoxa|ratio": (
        "Mesocoxa separation / width ratio",
        "Distance between mesocoxae divided by mesocoxa width",
    ),
    "val:metacoxa|ratio": (
        "Metacoxa separation / width ratio",
        "Distance between metacoxae divided by metacoxa width",
    ),
}


def format_ratio_character(char_id, group, aspect):
    """
    Return ``(display_label, ratio_explanation)`` for numeric ratio characters so
    every ratio clearly states what is divided by what (or notes when source literature
    records a relative proportion without a fixed denominator).
    """
    cid = (char_id or "").lower()
    if cid in RATIO_CHARACTER_SPECS:
        return RATIO_CHARACTER_SPECS[cid]

    grp = norm_text(group)
    asp = norm_text(aspect)
    asp_low = asp.lower()
    if asp_low != "ratio" and not asp_low.endswith(" ratio"):
        return "", ""

    grp_title = title_first(grp)
    if asp_low == "ratio":
        if grp:
            return (
                f"{grp_title} · relative ratio",
                f"Relative proportion of {grp.lower()} (length / width or ratio to an adjacent structure in source descriptions)",
            )
        return "", ""

    subpart = asp[:-6].strip()
    sub_low = subpart.lower()
    if sub_low == "scales":
        label = f"{grp_title} · scale length / width ratio" if grp else "Scale length / width ratio"
        expl = f"Scale length divided by scale width on {grp.lower()}" if grp else "Scale length divided by scale width"
        return label, expl

    if "interstria" in sub_low:
        label = f"{grp_title} · {subpart} / stria width ratio" if grp else f"{title_first(subpart)} / stria width ratio"
        expl = f"Width of {sub_low} divided by adjacent stria width"
        return label, expl

    if "puncture" in sub_low:
        label = f"{grp_title} · {subpart} spacing / diameter ratio" if grp else f"{title_first(subpart)} spacing / diameter ratio"
        expl = f"Spacing or size of {sub_low} relative to puncture diameter or adjacent punctures"
        return label, expl

    if sub_low in ("setae", "hairs", "bristles"):
        label = f"{grp_title} · {subpart} relative length ratio" if grp else f"{title_first(subpart)} relative length ratio"
        expl = (
            f"Length of {sub_low} on {grp.lower()} relative to interstria width or adjacent structures"
            if grp
            else f"Length of {sub_low} relative to adjacent structures"
        )
        return label, expl

    if sub_low == "striae":
        label = f"{grp_title} · stria / interstria width ratio" if grp else "Stria / interstria width ratio"
        expl = "Stria width divided by adjacent interstria width"
        return label, expl

    if grp:
        return (
            f"{grp_title} · {subpart} relative ratio",
            f"Relative proportion of {sub_low} on {grp.lower()} as reported in source literature",
        )
    return (
        f"{title_first(subpart)} relative ratio",
        f"Relative proportion of {sub_low} as reported in source literature",
    )


def classify_fact_character(section, predicate, target, label, group, region, aspect):
    """
    Map one raw fact row to a normalized character specification, or ``None`` if unusable.

    Returns dict with keys:
      ``char_id``, ``char_label``, ``ratio_explanation``, ``group``, ``region``, ``aspect``,
      ``kind``, ``state`` (categorical) or ``interval`` (numeric), ``unit``, ``is_visible``.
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
            "ratio_explanation": "",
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
            "ratio_explanation": "",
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
        ratio_label, ratio_expl = format_ratio_character(char_id, grp, asp)
        if ratio_label:
            char_label = ratio_label
        return {
            "char_id": char_id,
            "char_label": char_label,
            "ratio_explanation": ratio_expl,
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
            "ratio_explanation": "",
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
    knowledge_key_rules.clear_compiled_rules_cache()


def _is_warming():
    return bool(getattr(_WARM_STATE, "active", False))


def _warm_enabled():
    default_on = getattr(settings, "GAME_RECOMPUTE_IN_BACKGROUND", False)
    return bool(getattr(settings, "TAXONOMY_WARM_IN_BACKGROUND", default_on))


def schedule_key_warm(countdown=2):
    """Queue a debounced Celery background warming task after commit when background tasks are enabled."""
    if _is_warming() or not _warm_enabled():
        return False
    try:
        if not cache.add(WARM_DEBOUNCE_KEY, 1, WARM_DEBOUNCE_SECONDS):
            return False
    except Exception:
        return False

    delay_seconds = max(0, int(countdown))

    def _dispatch():
        try:
            from .tasks import warm_taxonomy_key_cache_task
            warm_taxonomy_key_cache_task.apply_async(countdown=delay_seconds, retry=False)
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

    for model in (KnowledgeRelease, Taxon, KnowledgeKey, KeyLogicRule):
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
    raw_tag = f"v5|{norm_scope.lower()}|{sex}|{source_mode}"
    digest = hashlib.sha256(raw_tag.encode("utf-8")).hexdigest()[:24]
    return f"taxonomy_key:matrix:{ver}:{digest}"


def _matrix_catalog_cache_key(ver, norm_scope, sex, source_mode):
    raw_tag = f"v5|{norm_scope.lower()}|{sex}|{source_mode}"
    digest = hashlib.sha256(raw_tag.encode("utf-8")).hexdigest()[:24]
    return f"taxonomy_key:catalog:{ver}:{digest}"


def _init_step_cache_key(ver, norm_scope, sex, source_mode):
    raw_tag = f"v5|{norm_scope.lower()}|{sex}|{source_mode}"
    digest = hashlib.sha256(raw_tag.encode("utf-8")).hexdigest()[:24]
    return f"taxonomy_key:init_step:{ver}:{digest}"


def _tree_cache_key(ver, norm_scope, sex, source_mode, include_unrecorded, max_species, max_depth):
    raw_tag = (
        f"v4|{norm_scope.lower()}|{sex}|{source_mode}|"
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
                        fact.by_people or bool(fact.edited) or bool(fact.validated),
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
                    fact.by_people or bool(fact.edited) or bool(fact.validated),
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
                    fact.by_people or bool(fact.edited) or bool(fact.validated),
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
                "ratio_explanation": spec.get("ratio_explanation", ""),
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
            c_pos_raw, c_excl_raw, d_pos_raw, d_excl_raw = classify_character_states(
                clean_cat.get(cid, {}),
                doubted_cat.get(cid, {}),
            )
            c_states = {
                st: frozenset(subj_to_idx[s] for s in subjs if s in subj_to_idx)
                for st, subjs in c_pos_raw.items()
            }
            c_states = {st: idxs for st, idxs in c_states.items() if idxs}
            c_excluded = {
                st: frozenset(subj_to_idx[s] for s in subjs if s in subj_to_idx)
                for st, subjs in c_excl_raw.items()
            }
            c_excluded = {st: idxs for st, idxs in c_excluded.items() if idxs}

            known_sets = [*c_states.values(), *c_excluded.values()]
            known_sp = frozenset().union(*known_sets) if known_sets else frozenset()

            # Doubted fallback only for species lacking a clean fact on this character
            d_states = {}
            for st, subjs in d_pos_raw.items():
                idxs = frozenset(subj_to_idx[s] for s in subjs if s in subj_to_idx and subj_to_idx[s] not in known_sp)
                if idxs:
                    d_states[st] = idxs
            d_excluded = {}
            for st, subjs in d_excl_raw.items():
                idxs = frozenset(subj_to_idx[s] for s in subjs if s in subj_to_idx and subj_to_idx[s] not in known_sp)
                if idxs:
                    d_excluded[st] = idxs
            d_sets = [*d_states.values(), *d_excluded.values()]
            d_sp = frozenset().union(*d_sets) if d_sets else frozenset()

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
                ratio_explanation=meta.get("ratio_explanation", ""),
                is_visible=meta["is_visible"],
                states=c_states,
                excluded_states=c_excluded,
                known_species=known_sp,
                doubted_states=d_states,
                doubted_excluded_states=d_excluded,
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
                ratio_explanation=meta.get("ratio_explanation", ""),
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


def _score_partition_weighted(w_a, w_b, w_both, w_total, vis_w, key_w, conf_w):
    """Weighted expected information gain (posterior Shannon entropy reduction) for a binary split."""
    if w_a <= 1e-12 or w_b <= 1e-12 or w_total <= 1e-12:
        return 0.0
    w_exc = w_a + w_b
    coverage = min(1.0, w_exc / w_total)
    p = w_a / w_exc
    if p <= 1e-12 or p >= 1.0 - 1e-12:
        return 0.0
    balance = -(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p))
    overlap_penalty = 1.0 / (1.0 + w_both / max(1e-12, w_exc))
    return coverage * balance * overlap_penalty * vis_w * key_w * conf_w


def _conflict_disambiguation_boost(only_a, only_b, weights, conflict_sigs):
    """
    During conflict recovery, reward splits that separate competing conflict-signature
    hypotheses (e.g. separating the 'spiky' conflict group from the 'small' conflict group)
    by measuring the reduction in Shannon entropy of the conflict signature distribution.
    """
    if not conflict_sigs or not only_a or not only_b:
        return 1.0

    def _sig_entropy(sp_set):
        by_sig = defaultdict(float)
        tot = 0.0
        for sp in sp_set:
            w = weights.get(sp, 1.0) if weights is not None else 1.0
            sig = conflict_sigs.get(sp, ())
            by_sig[sig] += w
            tot += w
        if tot <= 1e-12 or len(by_sig) <= 1:
            return 0.0, tot
        ent = 0.0
        for mass in by_sig.values():
            p = mass / tot
            if p > 1e-12:
                ent -= p * math.log2(p)
        return ent, tot

    h_before, tot_all = _sig_entropy(only_a | only_b)
    if h_before <= 1e-9 or tot_all <= 1e-12:
        return 1.0
    h_a, tot_a = _sig_entropy(only_a)
    h_b, tot_b = _sig_entropy(only_b)
    h_after = (tot_a / tot_all) * h_a + (tot_b / tot_all) * h_b
    info_gain_ratio = max(0.0, min(1.0, (h_before - h_after) / h_before))
    return 1.0 + 0.35 * info_gain_ratio


def _categorical_split(
    char_obj,
    candidates,
    use_doubted=False,
    allowed_states=None,
    strict_shrink=False,
    include_unrecorded=False,
    is_full_pool=False,
    weights=None,
    conflict_sigs=None,
    rules=None,
):
    """
    Evaluate the best binary partition for a categorical character over ``candidates``,
    enforcing formal ``not X`` exclusion semantics and active ``KeyLogicRule`` constraints
    so contradictory, non-contiguous, synonym-splitting, or blocked leads are never emitted.
    """
    if rules is None:
        rules = knowledge_key_rules.get_compiled_rules()
    if rules.is_character_blocked(char_obj.char_id, char_obj.aspect, char_obj.group):
        return None

    state_map = char_obj.states
    excl_map = char_obj.excluded_states
    if use_doubted:
        if char_obj.doubted_states:
            merged = {st: set(idxs) for st, idxs in char_obj.states.items()}
            for st, idxs in char_obj.doubted_states.items():
                merged.setdefault(st, set()).update(idxs)
            state_map = merged
        if char_obj.doubted_excluded_states:
            merged_e = {st: set(idxs) for st, idxs in char_obj.excluded_states.items()}
            for st, idxs in char_obj.doubted_excluded_states.items():
                merged_e.setdefault(st, set()).update(idxs)
            excl_map = merged_e

    active = {}
    if is_full_pool and allowed_states is None:
        for st, idxs in state_map.items():
            if idxs and not rules.is_state_blocked(char_obj.char_id, char_obj.aspect, char_obj.group, st):
                active[st] = idxs
    else:
        for st, idxs in state_map.items():
            if allowed_states is not None and st not in allowed_states:
                continue
            if rules.is_state_blocked(char_obj.char_id, char_obj.aspect, char_obj.group, st):
                continue
            hit = idxs if is_full_pool else (idxs & candidates)
            if hit:
                active[st] = hit

    active_excl = {}
    if excl_map:
        for base, idxs in excl_map.items():
            if rules.is_state_blocked(char_obj.char_id, char_obj.aspect, char_obj.group, base):
                continue
            hit = idxs if is_full_pool else (idxs & candidates)
            if hit:
                active_excl[base] = hit

    if not active:
        return None
    has_pure_binary_neg = any(active_excl.get(st) for st in active)
    if len(active) < 2 and not has_pure_binary_neg:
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
    w_total = sum(weights.get(sp, 0.0) for sp in candidates) if weights is not None else float(n_cand)

    # Precompute exclusion memberships only for the subset of species that have explicit negations
    excl_by_sp = defaultdict(set)
    for base, idxs in active_excl.items():
        for sp in idxs:
            excl_by_sp[sp].add(base)
    excl_species = set(excl_by_sp.keys())
    pos_by_excl_sp = defaultdict(set)
    if excl_species:
        for st, idxs in active.items():
            for sp in (idxs & excl_species):
                pos_by_excl_sp[sp].add(st)

    best = None
    seen_parts = set()

    def _consider(a_states, b_states, base_set_a, base_set_b, b_exclude=()):
        nonlocal best
        key_pair = (frozenset(a_states), frozenset(b_states), frozenset(b_exclude))
        rev_pair = (frozenset(b_states), frozenset(a_states), frozenset())
        if key_pair in seen_parts or (not b_exclude and rev_pair in seen_parts):
            return
        seen_parts.add(key_pair)

        set_a = set(base_set_a)
        set_b = set(base_set_b)
        a_set = set(a_states)
        b_set = set(b_states)
        b_excl_set = set(b_exclude)
        a_has_pure_neg_only = False
        b_has_pure_neg_only = False

        if excl_species:
            for sp in excl_species:
                e_terms = excl_by_sp[sp]
                p_terms = pos_by_excl_sp.get(sp)
                if p_terms:
                    # Polymorphic species recorded with both positive and negated states
                    if a_set and (a_set <= e_terms):
                        set_b.add(sp)
                    if b_set and (b_set <= e_terms) and not b_excl_set:
                        set_a.add(sp)
                else:
                    # Pure negation-only species (e.g. only "not convex")
                    if b_excl_set:
                        if a_set and (a_set <= e_terms):
                            set_b.add(sp)
                            b_has_pure_neg_only = True
                        else:
                            # Does not contradict either lead
                            set_a.add(sp)
                            set_b.add(sp)
                    else:
                        a_blocked = bool(a_set) and (a_set <= e_terms)
                        b_blocked = bool(b_set) and (b_set <= e_terms)
                        if a_blocked and not b_blocked:
                            set_b.add(sp)
                            b_has_pure_neg_only = True
                        elif b_blocked and not a_blocked:
                            set_a.add(sp)
                            a_has_pure_neg_only = True
                        elif not a_blocked and not b_blocked:
                            set_a.add(sp)
                            set_b.add(sp)

        both = set_a & set_b
        only_a = set_a - both
        only_b = set_b - both
        if not only_a or not only_b:
            return
        if strict_shrink:
            next_a_n = len(set_a) + (unknown_n if include_unrecorded else 0)
            next_b_n = len(set_b) + (unknown_n if include_unrecorded else 0)
            if next_a_n >= n_cand or next_b_n >= n_cand:
                return

        if weights is not None:
            w_a = sum(weights.get(sp, 0.0) for sp in only_a)
            w_b = sum(weights.get(sp, 0.0) for sp in only_b)
            w_both = sum(weights.get(sp, 0.0) for sp in both)
            score = _score_partition_weighted(w_a, w_b, w_both, w_total, vis_w, key_w, conf_w)
        else:
            score = _score_partition(len(only_a), len(only_b), len(both), n_cand, vis_w, key_w, conf_w)
        if score <= 0.0:
            return
        if conflict_sigs:
            score *= _conflict_disambiguation_boost(only_a, only_b, weights, conflict_sigs)
        # Mild readability tie-breaker favoring partitions with concise state lists
        if len(a_states) > 4 and len(b_states) > 4:
            score *= 0.96

        # Build logically clean labels and exclusion lists without ever mixing X and "not X"
        final_a_states = tuple(a_states)
        final_b_states = tuple(b_states)
        final_a_excl = ()
        final_b_excl = tuple(sorted(b_excl_set))

        if b_has_pure_neg_only and a_has_pure_neg_only and len(final_a_states) == 1 and len(final_b_states) == 1:
            final_a_excl = (final_b_states[0],)
            final_b_excl = (final_a_states[0],)
            a_label = f"not {final_b_states[0]}"
            b_label = f"not {final_a_states[0]}"
        elif len(final_a_states) == 1 and (b_has_pure_neg_only or not final_b_states or b_excl_set):
            x = final_a_states[0]
            final_a_excl = ()
            final_b_excl = (x,)
            a_label = x
            b_label = f"not {x}" if (b_has_pure_neg_only or not final_b_states) else format_state_list(final_b_states)
        elif len(final_b_states) == 1 and a_has_pure_neg_only:
            # Put single positive state X first as Lead A and "not X" as Lead B
            final_a_states, final_b_states = final_b_states, final_a_states
            set_a, set_b = set_b, set_a
            only_a, only_b = only_b, only_a
            x = final_a_states[0]
            final_a_excl = ()
            final_b_excl = (x,)
            a_label = x
            b_label = f"not {x}"
        else:
            # Put the more concise positive side first as Lead A
            if len(final_b_states) < len(final_a_states) or (
                len(final_b_states) == len(final_a_states) and final_a_states > final_b_states
            ):
                final_a_states, final_b_states = final_b_states, final_a_states
                set_a, set_b = set_b, set_a
                only_a, only_b = only_b, only_a
                final_a_excl, final_b_excl = final_b_excl, final_a_excl
            a_label = format_state_list(final_a_states)
            b_label = format_state_list(final_b_states)

        if lead_has_negation_tautology(a_label, final_a_states, final_a_excl):
            return
        if lead_has_negation_tautology(b_label, final_b_states, final_b_excl):
            return
        if rules.validate_split(
            char_obj.char_id,
            char_obj.aspect,
            char_obj.group,
            final_a_states,
            final_b_states,
            a_excl=final_a_excl,
            b_excl=final_b_excl,
            a_label=a_label,
            b_label=b_label,
        ):
            return

        if best is None or (score, len(only_a) + len(only_b), -len(both)) > (
            best["score"],
            best["known_exclusive"],
            -best["both_count"],
        ):
            best = {
                "char_id": char_obj.char_id,
                "char_label": char_obj.label,
                "ratio_explanation": char_obj.ratio_explanation,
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
                    "states": list(final_a_states),
                    "exclude_states": list(final_a_excl),
                    "label": a_label,
                    "count": len(set_a),
                    "known_count": len(set_a),
                    "only_count": len(only_a),
                },
                "lead_b": {
                    "kind": "categorical",
                    "states": list(final_b_states),
                    "exclude_states": list(final_b_excl),
                    "label": b_label,
                    "count": len(set_b),
                    "known_count": len(set_b),
                    "only_count": len(only_b),
                },
            }

    if n_states >= 2:
        # Always evaluate contiguous ordinal and comparison cuts cleanly for matching scales
        for cut_a, cut_b in rules.candidate_ordinal_cuts(
            char_obj.char_id, char_obj.aspect, char_obj.group, ordered_states
        ):
            set_a = set().union(*(active[s] for s in cut_a))
            set_b = set().union(*(active[s] for s in cut_b))
            b_excl = ()
            if len(cut_a) == 1 and active_excl.get(cut_a[0]):
                b_excl = (cut_a[0],)
            elif len(cut_b) == 1 and active_excl.get(cut_b[0]):
                cut_a, cut_b = cut_b, cut_a
                set_a, set_b = set_b, set_a
                b_excl = (cut_a[0],)
            _consider(cut_a, cut_b, set_a, set_b, b_exclude=b_excl)

    if n_states == 1:
        st_x = ordered_states[0]
        if active_excl.get(st_x):
            _consider((st_x,), (), active[st_x], set(), b_exclude=(st_x,))
    elif n_states == 2:
        st_a = ordered_states[0]
        st_b = ordered_states[1]
        _consider((st_a,), (st_b,), active[st_a], active[st_b])
    elif n_states <= 6:
        # Exhaustive exact search over all 2^(k-1) - 1 non-empty bipartitions (at most 31)
        for mask in range(0, (1 << (n_states - 1)) - 1):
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
            b_excl = ()
            if len(a_st) == 1 and active_excl.get(a_st[0]):
                b_excl = (a_st[0],)
            elif len(b_st) == 1 and active_excl.get(b_st[0]):
                a_st, b_st = b_st, a_st
                set_a, set_b = set_b, set_a
                b_excl = (a_st[0],)
            _consider(tuple(a_st), tuple(b_st), set_a, set_b, b_exclude=b_excl)
    else:
        # Group synonymous states into indivisible clusters so neither cluster-vs-rest
        # nor greedy partitioning ever splits synonyms across opposite leads.
        clusters = rules.synonym_clusters(char_obj.char_id, char_obj.aspect, char_obj.group, ordered_states)
        cluster_sets = [set().union(*(active[s] for s in cl)) for cl in clusters]

        seen_once = set()
        in_multi = set()
        for sp_set in cluster_sets:
            in_multi.update(seen_once & sp_set)
            seen_once.update(sp_set)

        extra_excl_idxs = [
            idx for idx, cl in enumerate(clusters)
            if idx >= 12 and len(cl) == 1 and active_excl.get(cl[0])
        ]
        for idx in [*range(min(len(clusters), 12)), *extra_excl_idxs]:
            cl = clusters[idx]
            cl_set = set(cl)
            rest = tuple(s for s in ordered_states if s not in cl_set)
            if not rest:
                continue
            set_a = set(cluster_sets[idx])
            both_pos = set_a & in_multi
            only_b_pos = seen_once - set_a
            set_b = only_b_pos | both_pos
            b_excl = (cl[0],) if (len(cl) == 1 and active_excl.get(cl[0])) else ()
            _consider(cl, rest, set_a, set_b, b_exclude=b_excl)

        # Rule-aware greedy balanced, overlap-minimizing 2-way partition over synonym clusters
        if len(clusters) >= 2:
            grp_a = list(clusters[0])
            set_a = set(cluster_sets[0])
            grp_b = list(clusters[1])
            set_b = set(cluster_sets[1])
            cur_both = len(set_a & set_b)
            cur_oa = len(set_a) - cur_both
            cur_ob = len(set_b) - cur_both
            for cl, sp in zip(clusters[2:], cluster_sets[2:]):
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

                cand_a = grp_a + list(cl)
                cand_b = grp_b + list(cl)
                split_a_ok = not rules.validate_split(char_obj.char_id, char_obj.aspect, char_obj.group, cand_a, grp_b)
                split_b_ok = not rules.validate_split(char_obj.char_id, char_obj.aspect, char_obj.group, grp_a, cand_b)
                if split_a_ok and not split_b_ok:
                    choose_a = True
                elif split_b_ok and not split_a_ok:
                    choose_a = False
                else:
                    lead_a_ok = rules.lead_is_consistent(char_obj.char_id, char_obj.aspect, char_obj.group, cand_a)
                    lead_b_ok = rules.lead_is_consistent(char_obj.char_id, char_obj.aspect, char_obj.group, cand_b)
                    if lead_a_ok and not lead_b_ok:
                        choose_a = True
                    elif lead_b_ok and not lead_a_ok:
                        choose_a = False
                    else:
                        choose_a = sc_1 > sc_2 or (sc_1 == sc_2 and new_a_len <= new_b_len)

                if choose_a:
                    grp_a.extend(cl)
                    set_a.update(sp)
                    cur_oa, cur_ob, cur_both = oa_1, ob_1, both_1
                else:
                    grp_b.extend(cl)
                    set_b.update(sp)
                    cur_oa, cur_ob, cur_both = oa_2, ob_2, both_2

            _consider(tuple(grp_a), tuple(grp_b), set_a, set_b)

    return best


def _numeric_split(
    char_obj,
    candidates,
    use_doubted=False,
    bounds=None,
    strict_shrink=False,
    include_unrecorded=False,
    is_full_pool=False,
    weights=None,
    conflict_sigs=None,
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
    w_total = sum(weights.get(sp, 0.0) for sp in candidates) if weights is not None else float(n_cand)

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
    if weights is None:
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
    else:
        weighted_records = [(sp, lo, hi, weights.get(sp, 0.0)) for sp, lo, hi in records]
        for t in thresholds:
            only_a_n = 0
            only_b_n = 0
            both_n = 0
            w_a = 0.0
            w_b = 0.0
            w_both = 0.0
            oa_set = set() if conflict_sigs else None
            ob_set = set() if conflict_sigs else None
            for sp, lo, hi, wt in weighted_records:
                if hi <= t:
                    only_a_n += 1
                    w_a += wt
                    if oa_set is not None:
                        oa_set.add(sp)
                elif lo > t:
                    only_b_n += 1
                    w_b += wt
                    if ob_set is not None:
                        ob_set.add(sp)
                else:
                    both_n += 1
                    w_both += wt
            if only_a_n < 1 or only_b_n < 1:
                continue
            if strict_shrink:
                next_a_n = only_a_n + both_n + (unknown_n if include_unrecorded else 0)
                next_b_n = only_b_n + both_n + (unknown_n if include_unrecorded else 0)
                if next_a_n >= n_cand or next_b_n >= n_cand:
                    continue
            score = _score_partition_weighted(w_a, w_b, w_both, w_total, vis_w, key_w, conf_w)
            if score <= 0.0:
                continue
            if conflict_sigs:
                score *= _conflict_disambiguation_boost(oa_set, ob_set, weights, conflict_sigs)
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
        "ratio_explanation": char_obj.ratio_explanation,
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
            "count": len(in_a),
            "known_count": len(in_a),
            "only_count": len(only_a),
        },
        "lead_b": {
            "kind": "numeric",
            "op": "gt",
            "threshold": best_t,
            "label": format_numeric_lead("gt", best_t, char_obj.unit),
            "count": len(in_b),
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
    weights=None,
    conflict_sigs=None,
    rules=None,
):
    """
    Score candidate characters and return the top ``limit`` binary splits in deterministic order.
    Prefers clean non-doubted splits; falls back to doubted/disputed facts only if no clean
    character can separate ``candidate_indices``. When ``weights`` is provided, ranks splits by
    posterior-weighted Expected Information Gain (Shannon entropy reduction).
    """
    candidates = set(candidate_indices)
    if len(candidates) < 2 or limit <= 0:
        return []
    if rules is None:
        rules = knowledge_key_rules.get_compiled_rules()
    skipped = set(skipped_chars or ())
    allowed_states_by_char = allowed_states_by_char or {}
    bounds_by_char = bounds_by_char or {}

    char_indices = list(_relevant_char_indices(matrix, candidates))
    n_cand = len(candidates)
    is_full_pool = n_cand == matrix.n_species and weights is None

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
            if rules.is_character_blocked(char_obj.char_id, char_obj.aspect, char_obj.group):
                continue
            if use_doubted and not char_obj.doubted_species:
                continue
            if cutoff > 0.0 and weights is None:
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
                    weights=weights,
                    conflict_sigs=conflict_sigs,
                    rules=rules,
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
                    weights=weights,
                    conflict_sigs=conflict_sigs,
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
    rules=None,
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
        rules=rules,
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
        "ratio_explanation": split.get("ratio_explanation", ""),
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


# --- Matrix filter catalog -------------------------------------------------------------------------------

_MATRIX_REGION_ORDER = {
    "size": 0,
    "head": 1,
    "antenna": 2,
    "thorax": 3,
    "elytra": 4,
    "declivity": 5,
    "other": 6,
}

MATRIX_REGION_LABELS = (
    ("all", "All"),
    ("size", "Size"),
    ("head", "Head"),
    ("antenna", "Antenna"),
    ("thorax", "Thorax"),
    ("elytra", "Elytra"),
    ("declivity", "Declivity"),
    ("other", "Other"),
)

# Measurable macro body dimensions entered directly in millimetres on the Size tab.
# Ratios and relative comparisons for these structures are derived automatically so users
# never have to compute pronotum, elytra, declivity, or body ratios by hand.
MACRO_SIZE_MEASUREMENTS = (
    {
        "char_id": "size:body length",
        "label": "Body length",
        "group_key": "body",
        "group_label": "Body",
        "dim": "length",
        "unit": "mm",
    },
    {
        "char_id": "size:body width",
        "label": "Body width",
        "group_key": "body",
        "group_label": "Body",
        "dim": "width",
        "unit": "mm",
    },
    {
        "char_id": "val:pronotum|length",
        "label": "Pronotum length",
        "group_key": "pronotum",
        "group_label": "Pronotum",
        "dim": "length",
        "unit": "mm",
    },
    {
        "char_id": "val:pronotum|width",
        "label": "Pronotum width",
        "group_key": "pronotum",
        "group_label": "Pronotum",
        "dim": "width",
        "unit": "mm",
    },
    {
        "char_id": "val:elytra|length",
        "label": "Elytra length",
        "group_key": "elytra",
        "group_label": "Elytra",
        "dim": "length",
        "unit": "mm",
    },
    {
        "char_id": "val:elytra|width",
        "label": "Elytra width",
        "group_key": "elytra",
        "group_label": "Elytra",
        "dim": "width",
        "unit": "mm",
    },
    {
        "char_id": "val:elytral declivity|length",
        "label": "Elytral declivity length",
        "group_key": "declivity",
        "group_label": "Elytral declivity",
        "dim": "length",
        "unit": "mm",
    },
)
MACRO_SIZE_BY_ID = {item["char_id"]: item for item in MACRO_SIZE_MEASUREMENTS}

DERIVED_RATIO_SPECS = (
    ("size:body length", "size:body width", "val:body|ratio"),
    ("val:pronotum|length", "val:pronotum|width", "val:pronotum|ratio"),
    ("val:elytra|length", "val:elytra|width", "val:elytra|ratio"),
    ("val:elytral declivity|length", "val:elytra|length", "val:elytral declivity|ratio"),
)

DERIVED_COMPARISON_SPECS = (
    (
        "val:pronotum|length",
        "val:pronotum|width",
        "cmp:pronotum length|pronotum width",
        "pronotum length",
        "pronotum width",
    ),
    (
        "val:elytra|length",
        "val:elytra|width",
        "cmp:elytra length|elytra width",
        "elytra length",
        "elytra width",
    ),
    (
        "val:elytra|length",
        "val:pronotum|length",
        "cmp:elytra length|pronotum length",
        "elytra length",
        "pronotum length",
    ),
    (
        "val:elytra|width",
        "val:pronotum|width",
        "cmp:elytra width|pronotum width",
        "elytra width",
        "pronotum width",
    ),
)

MACRO_DERIVED_RATIO_IDS = frozenset(target_id for _, _, target_id in DERIVED_RATIO_SPECS)
COMPARISON_EQUALITY_TOLERANCE = 0.03


def _compare_pair_state(lhs_name, a_val, rhs_name, b_val, eq_tol=COMPARISON_EQUALITY_TOLERANCE):
    """Map two positive measurements into a canonical ``cmp:`` state string (``<``, ``=``, or ``>``)."""
    hi = max(a_val, b_val)
    if hi <= 0:
        return ""
    if abs(a_val - b_val) / hi <= eq_tol:
        op = "="
    elif a_val < b_val:
        op = "<"
    else:
        op = ">"
    return f"{lhs_name} {op} {rhs_name}"


def build_size_measurements_metadata(matrix, rules=None):
    """
    Return the ordered list of macro millimetre measurements relevant to ``matrix``.
    Includes a dimension whenever either that raw mm character OR any derived ratio or
    comparison depending on it exists in ``matrix.char_by_id``.
    """
    if rules is None:
        rules = knowledge_key_rules.get_compiled_rules()

    active_targets_by_input = defaultdict(list)
    for num_id, den_id, target_id in DERIVED_RATIO_SPECS:
        t_obj = matrix.char_by_id.get(target_id)
        if t_obj is not None and not rules.is_character_blocked(t_obj.char_id, t_obj.aspect, t_obj.group):
            active_targets_by_input[num_id].append(target_id)
            active_targets_by_input[den_id].append(target_id)
    for a_id, b_id, target_id, _lhs, _rhs in DERIVED_COMPARISON_SPECS:
        t_obj = matrix.char_by_id.get(target_id)
        if t_obj is not None and not rules.is_character_blocked(t_obj.char_id, t_obj.aspect, t_obj.group):
            active_targets_by_input[a_id].append(target_id)
            active_targets_by_input[b_id].append(target_id)

    items = []
    for spec in MACRO_SIZE_MEASUREMENTS:
        cid = spec["char_id"]
        char_obj = matrix.char_by_id.get(cid)
        direct_ok = (
            char_obj is not None
            and not rules.is_character_blocked(char_obj.char_id, char_obj.aspect, char_obj.group)
        )
        derives = sorted(set(active_targets_by_input.get(cid, ())))
        if not direct_ok and not derives:
            continue

        min_v = None
        max_v = None
        if direct_ok:
            iv_map = char_obj.intervals or char_obj.doubted_intervals
            if iv_map:
                min_v = round(min(iv[0] for iv in iv_map.values()), 4)
                max_v = round(max(iv[1] for iv in iv_map.values()), 4)

        items.append(
            {
                "char_id": cid,
                "label": spec["label"],
                "group_key": spec["group_key"],
                "group_label": spec["group_label"],
                "dim": spec["dim"],
                "unit": spec["unit"],
                "min_value": min_v,
                "max_value": max_v,
                "direct_in_scope": direct_ok,
                "derives": derives,
            }
        )
    return items


def _parse_obs_enabled(raw):
    """Parse optional boolean ``enabled`` flag on an observation (defaults to True)."""
    if "enabled" not in raw or raw.get("enabled") is None:
        return True
    val = raw.get("enabled")
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val).strip().lower() not in ("0", "false", "no", "off")


def _parse_obs_confidence(raw):
    """
    Parse optional observation confidence in ``[0.0, 1.0]`` (defaults to ``1.0``).
    Also accepts percentage numbers above ``1.0`` (for example ``75`` -> ``0.75``).
    """
    raw_conf = raw.get("confidence", 1.0)
    if raw_conf is None or raw_conf == "":
        return 1.0
    try:
        conf = float(raw_conf)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(conf):
        return 1.0
    if conf > 1.0:
        conf = conf / 100.0
    return round(max(0.0, min(1.0, conf)), 2)


def derive_measurement_observations(matrix, observations):
    """
    Derive ratio and comparison observations automatically from active positive macro mm
    measurements entered by the user.

    Returns ``(derived_observations, derived_ratios_summary)``. Never overrides an active
    derived character that the user already supplied explicitly. Derived observations inherit
    the minimum confidence of their source measurements.
    """
    raw_mm = {}
    explicit_active_cids = set()
    for obs in observations or ():
        cid = obs.get("char_id") or ""
        if not cid:
            continue
        enabled = bool(obs.get("enabled", True))
        conf = float(obs.get("confidence", 1.0))
        if not enabled or conf <= 0.0:
            continue
        explicit_active_cids.add(cid)
        if cid in MACRO_SIZE_BY_ID and obs.get("kind") == "numeric" and obs.get("op") == "eq":
            val = obs.get("value")
            if isinstance(val, (int, float)) and math.isfinite(val) and val > 0:
                raw_mm[cid] = (float(val), conf)

    if len(raw_mm) < 2:
        return [], []

    derived_obs = []
    derived_summary = []

    for num_id, den_id, target_id in DERIVED_RATIO_SPECS:
        if target_id in explicit_active_cids:
            continue
        if num_id not in raw_mm or den_id not in raw_mm:
            continue
        target_char = matrix.char_by_id.get(target_id)
        if target_char is None or target_char.kind != "numeric":
            continue
        num_val, num_conf = raw_mm[num_id]
        den_val, den_conf = raw_mm[den_id]
        if den_val <= 0:
            continue
        derived_conf = round(min(num_conf, den_conf), 2)
        if target_char.unit == "%":
            ratio_val = round((num_val / den_val) * 100.0, 1)
        else:
            ratio_val = round(num_val / den_val, 2)
        display_val = _format_numeric_obs_label("eq", value=ratio_val, unit=target_char.unit)
        derived_obs.append(
            {
                "char_id": target_id,
                "char_label": target_char.label,
                "ratio_explanation": target_char.ratio_explanation,
                "kind": "numeric",
                "op": "eq",
                "value": ratio_val,
                "threshold": ratio_val,
                "label": display_val,
                "source": "matrix",
                "branch": "a",
                "enabled": True,
                "confidence": derived_conf,
                "derived": True,
                "source_char_ids": [num_id, den_id],
            }
        )
        derived_summary.append(
            {
                "char_id": target_id,
                "char_label": target_char.label,
                "ratio_explanation": target_char.ratio_explanation,
                "display_value": display_val,
                "value": ratio_val,
                "confidence": derived_conf,
            }
        )

    for a_id, b_id, target_id, lhs_name, rhs_name in DERIVED_COMPARISON_SPECS:
        if target_id in explicit_active_cids:
            continue
        if a_id not in raw_mm or b_id not in raw_mm:
            continue
        target_char = matrix.char_by_id.get(target_id)
        if target_char is None or target_char.kind != "categorical":
            continue
        a_val, a_conf = raw_mm[a_id]
        b_val, b_conf = raw_mm[b_id]
        derived_conf = round(min(a_conf, b_conf), 2)
        state_str = _compare_pair_state(lhs_name, a_val, rhs_name, b_val)
        if not state_str:
            continue
        derived_obs.append(
            {
                "char_id": target_id,
                "char_label": target_char.label,
                "ratio_explanation": target_char.ratio_explanation,
                "kind": "categorical",
                "states": [state_str],
                "exclude_states": [],
                "label": state_str,
                "source": "matrix",
                "branch": "a",
                "enabled": True,
                "confidence": derived_conf,
                "derived": True,
                "source_char_ids": [a_id, b_id],
            }
        )
        derived_summary.append(
            {
                "char_id": target_id,
                "char_label": target_char.label,
                "ratio_explanation": target_char.ratio_explanation,
                "display_value": state_str,
                "confidence": derived_conf,
            }
        )

    return derived_obs, derived_summary


def _matrix_region_bucket(char_obj):
    """Map a CharacterData entry into a clean anatomical region tab for the Matrix Filter."""
    cid = (char_obj.char_id or "").lower()
    grp = (char_obj.group or "").lower()
    reg = (char_obj.region or "").lower()
    asp = (char_obj.aspect or "").lower()

    if cid.startswith("size:") or asp in ("body length", "body width", "length", "width"):
        return "size"
    if "decliv" in grp or "decliv" in asp:
        return "declivity"
    if reg == "antenna" or "antenn" in grp or grp in ("funicle", "club", "scape", "pedicel"):
        return "antenna"
    if reg == "head" or grp in (
        "head",
        "frons",
        "eye",
        "eyes",
        "epistoma",
        "vertex",
        "mandible",
        "rostrum",
        "clypeus",
        "gena",
    ):
        return "head"
    if (
        reg in ("thorax", "scutellum")
        or "pronot" in grp
        or "thorax" in grp
        or "scutell" in grp
        or "prostern" in grp
        or "metastern" in grp
        or "mesostern" in grp
    ):
        return "thorax"
    if reg == "elytra" or "elytr" in grp or "stria" in grp or "interstri" in grp or "suture" in grp:
        return "elytra"
    return "other"


def build_matrix_catalog(matrix):
    """
    Build (or load from cache) a lightweight diagnostic trait catalog for the multi-access Matrix Filter.
    Returns positive selectable states for categorical traits (plus ``not X`` only for pure binary
    exclusion traits) and min/max bounds for numeric measurements.
    """
    ver = get_key_version()
    cache_key = _matrix_catalog_cache_key(ver, matrix.scope, matrix.sex, matrix.source_mode)
    local_hit = _local_get(cache_key)
    if local_hit is not None:
        return copy.deepcopy(local_hit)
    remote_hit = _cache_get(cache_key)
    if remote_hit is not None:
        _local_set(cache_key, remote_hit)
        return copy.deepcopy(remote_hit)

    rules = knowledge_key_rules.get_compiled_rules(ver=ver)
    scored_items = []
    n_species = max(1, matrix.n_species)

    for char_obj in matrix.characters:
        if rules.is_character_blocked(char_obj.char_id, char_obj.aspect, char_obj.group):
            continue
        if char_obj.char_id in MACRO_DERIVED_RATIO_IDS:
            continue
        region_key = _matrix_region_bucket(char_obj)
        coverage = len(char_obj.known_species) / n_species
        is_body_len = char_obj.char_id == "size:body length"

        if char_obj.kind == "categorical":
            pos_items = sorted(
                (
                    (st, idxs)
                    for st, idxs in char_obj.states.items()
                    if not rules.is_state_blocked(char_obj.char_id, char_obj.aspect, char_obj.group, st)
                ),
                key=lambda kv: (-len(kv[1]), kv[0]),
            )
            if not pos_items:
                continue
            has_binary_excl = len(pos_items) == 1 and bool(char_obj.excluded_states.get(pos_items[0][0]))
            if len(pos_items) < 2 and not has_binary_excl:
                continue

            states_payload = [
                {
                    "value": st,
                    "label": st,
                    "count": len(idxs),
                    "negated": False,
                }
                for st, idxs in pos_items[:MAX_MATRIX_STATES]
            ]
            if has_binary_excl:
                base_st = pos_items[0][0]
                excl_idxs = char_obj.excluded_states.get(base_st, frozenset())
                if excl_idxs:
                    states_payload.append(
                        {
                            "value": base_st,
                            "label": f"not {base_st}",
                            "count": len(excl_idxs),
                            "negated": True,
                        }
                    )

            diversity = min(1.0, math.log2(max(2, len(states_payload))) / 2.0)
            rank_score = coverage * diversity * char_obj.visibility_weight * char_obj.conf_weight
            scored_items.append(
                (
                    (
                        0 if is_body_len else 1,
                        0 if char_obj.is_visible else 1,
                        -round(rank_score, 6),
                        -len(char_obj.known_species),
                        _MATRIX_REGION_ORDER.get(region_key, 9),
                        char_obj.label.casefold(),
                    ),
                    {
                        "char_id": char_obj.char_id,
                        "label": char_obj.label,
                        "kind": "categorical",
                        "region_key": region_key,
                        "group": char_obj.group,
                        "aspect": char_obj.aspect,
                        "is_visible": char_obj.is_visible,
                        "species_count": len(char_obj.known_species),
                        "states": states_payload,
                    },
                )
            )
        else:
            iv_map = char_obj.intervals or char_obj.doubted_intervals
            if len(iv_map) < 2:
                continue
            los = [iv[0] for iv in iv_map.values()]
            his = [iv[1] for iv in iv_map.values()]
            min_v = min(los)
            max_v = max(his)
            if max_v <= min_v:
                continue
            all_int = all(abs(v - round(v)) < 1e-9 for v in (*los, *his))
            rank_score = coverage * char_obj.visibility_weight * char_obj.conf_weight
            scored_items.append(
                (
                    (
                        0 if is_body_len else 1,
                        0 if char_obj.is_visible else 1,
                        -round(rank_score, 6),
                        -len(iv_map),
                        _MATRIX_REGION_ORDER.get(region_key, 9),
                        char_obj.label.casefold(),
                    ),
                    {
                        "char_id": char_obj.char_id,
                        "label": char_obj.label,
                        "ratio_explanation": char_obj.ratio_explanation,
                        "kind": "numeric",
                        "region_key": region_key,
                        "group": char_obj.group,
                        "aspect": char_obj.aspect,
                        "unit": char_obj.unit,
                        "is_visible": char_obj.is_visible,
                        "species_count": len(iv_map),
                        "min_value": round(min_v, 4),
                        "max_value": round(max_v, 4),
                        "is_integer": all_int,
                    },
                )
            )

    scored_items.sort(key=lambda pair: pair[0])
    catalog = [item for _, item in scored_items[:MAX_MATRIX_CHARACTERS]]
    _cache_set(cache_key, catalog, CACHE_TTL_SECONDS)
    _local_set(cache_key, catalog)
    return copy.deepcopy(catalog)


# --- Unified observation model & error-tolerant Bayesian scoring -----------------------------------------


def _canonical_numeric_op(raw_op):
    token = norm_text(raw_op).lower()
    mapping = {
        "le": "le",
        "<=": "le",
        "lte": "le",
        "lt": "lt",
        "<": "lt",
        "gt": "gt",
        ">": "gt",
        "ge": "ge",
        ">=": "ge",
        "gte": "ge",
        "eq": "eq",
        "=": "eq",
        "value": "eq",
        "range": "range",
    }
    return mapping.get(token, "")


def _format_interval_label(lo, hi, unit=""):
    suffix = f" {unit}" if unit and unit != "%" else (unit or "")
    if abs(lo - hi) < 1e-9:
        return f"{format_number(lo)}{suffix}"
    return f"{format_number(lo)} to {format_number(hi)}{suffix}"


def _format_numeric_obs_label(op, value=None, min_val=None, max_val=None, unit=""):
    suffix = f" {unit}" if unit and unit != "%" else (unit or "")
    if op == "range" and min_val is not None and max_val is not None:
        return _format_interval_label(min_val, max_val, unit)
    if value is None:
        return ""
    num = format_number(value)
    if op == "eq":
        return f"{num}{suffix}"
    op_sym = {"le": "<=", "lt": "<", "gt": ">", "ge": ">="}.get(op, "=")
    return f"{op_sym} {num}{suffix}"


def normalize_observations(matrix, path=None, observations=None):
    """
    Normalize both modern ``observations`` (guided or matrix) and legacy ``path`` entries
    into a unified list of validated observation dicts against ``matrix``.
    """
    raw_items = []
    if isinstance(observations, list) and observations:
        for item in observations[:50]:
            if isinstance(item, dict):
                raw_items.append((item, item.get("source") or "matrix"))
    if isinstance(path, list) and path:
        for step in path[:40]:
            if isinstance(step, dict):
                raw_items.append((step, "guided"))

    normalized = []
    seen_sigs = set()

    for raw, default_source in raw_items:
        if raw.get("derived"):
            continue
        enabled = _parse_obs_enabled(raw)
        confidence = _parse_obs_confidence(raw)
        char_id = str(raw.get("char_id") or "")
        char_obj = matrix.char_by_id.get(char_id)
        if char_obj is None:
            macro_spec = MACRO_SIZE_BY_ID.get(char_id)
            if macro_spec is None:
                continue
            raw_val = raw.get("value")
            if raw_val is None:
                raw_val = raw.get("threshold")
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(val) or val <= 0:
                continue
            sig = ("num", char_id, "eq", round(val, 6))
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            normalized.append(
                {
                    "char_id": char_id,
                    "char_label": macro_spec["label"],
                    "ratio_explanation": "",
                    "kind": "numeric",
                    "op": "eq",
                    "value": val,
                    "threshold": val,
                    "label": _format_numeric_obs_label("eq", value=val, unit=macro_spec["unit"]),
                    "source": "matrix",
                    "branch": "a",
                    "enabled": enabled,
                    "confidence": confidence,
                }
            )
            continue

        lead = raw.get("lead") if isinstance(raw.get("lead"), dict) else {}
        kind = str(raw.get("kind") or lead.get("kind") or char_obj.kind).lower()
        source = "matrix" if str(raw.get("source") or default_source).lower() == "matrix" else "guided"
        branch = "b" if raw.get("branch") == "b" else "a"

        if kind == "categorical" and char_obj.kind == "categorical":
            raw_states = raw.get("states") if raw.get("states") is not None else lead.get("states")
            raw_excl = raw.get("exclude_states") if raw.get("exclude_states") is not None else lead.get("exclude_states")
            states = []
            exclude_states = []
            pos_vocab = set(char_obj.states.keys())

            for s in (raw_states or ()):
                st = norm_state(s)
                if not st:
                    continue
                is_neg, base = parse_negated_state(st, positive_terms=pos_vocab)
                if is_neg:
                    if base and base not in exclude_states:
                        exclude_states.append(base)
                elif st not in states:
                    states.append(st)

            for s in (raw_excl or ()):
                st = norm_state(s)
                if not st:
                    continue
                is_neg, base = parse_negated_state(st, positive_terms=pos_vocab)
                target_st = base if is_neg else st
                if target_st and target_st not in exclude_states:
                    exclude_states.append(target_st)

            # Never allow the same state in both states and exclude_states
            if exclude_states:
                excl_set = set(exclude_states)
                states = [s for s in states if s not in excl_set]

            if not states and not exclude_states:
                continue

            if exclude_states and not states:
                default_label = (
                    f"not {exclude_states[0]}"
                    if len(exclude_states) == 1
                    else "not " + format_state_list(exclude_states)
                )
            elif exclude_states and len(exclude_states) == 1 and norm_text(raw.get("label")).lower() == f"not {exclude_states[0]}":
                default_label = f"not {exclude_states[0]}"
            else:
                default_label = format_state_list(states)
            label = norm_text(raw.get("label")) or default_label
            if lead_has_negation_tautology(label, states, exclude_states):
                label = default_label

            sig = ("cat", char_id, tuple(sorted(states)), tuple(sorted(exclude_states)))
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)

            normalized.append(
                {
                    "char_id": char_id,
                    "char_label": char_obj.label,
                    "ratio_explanation": char_obj.ratio_explanation,
                    "kind": "categorical",
                    "states": states,
                    "exclude_states": exclude_states,
                    "label": label,
                    "source": source,
                    "branch": branch,
                    "enabled": enabled,
                    "confidence": confidence,
                }
            )
            continue

        if kind == "numeric" and char_obj.kind == "numeric":
            raw_op = raw.get("op") if raw.get("op") is not None else lead.get("op")
            op = _canonical_numeric_op(raw_op)
            if not op:
                if raw.get("min_value") is not None or raw.get("max_value") is not None:
                    op = "range"
                elif raw.get("value") is not None:
                    op = "eq"
                elif lead.get("threshold") is not None or raw.get("threshold") is not None:
                    op = "le"
                else:
                    continue

            if op == "range":
                try:
                    min_v = float(raw.get("min_value", lead.get("min_value")))
                    max_v = float(raw.get("max_value", lead.get("max_value")))
                except (TypeError, ValueError):
                    continue
                if not (math.isfinite(min_v) and math.isfinite(max_v)):
                    continue
                if min_v > max_v:
                    min_v, max_v = max_v, min_v
                label = norm_text(raw.get("label")) or _format_numeric_obs_label("range", min_val=min_v, max_val=max_v, unit=char_obj.unit)
                sig = ("num", char_id, "range", round(min_v, 6), round(max_v, 6))
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                normalized.append(
                    {
                        "char_id": char_id,
                        "char_label": char_obj.label,
                        "ratio_explanation": char_obj.ratio_explanation,
                        "kind": "numeric",
                        "op": "range",
                        "min_value": min_v,
                        "max_value": max_v,
                        "value": None,
                        "threshold": None,
                        "label": label,
                        "source": source,
                        "branch": branch,
                        "enabled": enabled,
                        "confidence": confidence,
                    }
                )
            else:
                raw_val = raw.get("value")
                if raw_val is None:
                    raw_val = raw.get("threshold")
                if raw_val is None:
                    raw_val = lead.get("threshold")
                if raw_val is None:
                    raw_val = lead.get("value")
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(val):
                    continue
                label = norm_text(raw.get("label")) or _format_numeric_obs_label(op, value=val, unit=char_obj.unit)
                sig = ("num", char_id, op, round(val, 6))
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                normalized.append(
                    {
                        "char_id": char_id,
                        "char_label": char_obj.label,
                        "ratio_explanation": char_obj.ratio_explanation,
                        "kind": "numeric",
                        "op": op,
                        "value": val,
                        "threshold": val,
                        "label": label,
                        "source": source,
                        "branch": branch,
                        "enabled": enabled,
                        "confidence": confidence,
                    }
                )

    return normalized


def _evaluate_categorical_observation(char_obj, obs, pool_indices):
    """
    Evaluate one categorical observation across ``pool_indices``.
    Returns ``(outcomes_by_sp, recorded_labels_for_mismatches, match_count, eval_count)``.
    """
    obs_states = set(obs.get("states") or ())
    obs_excl = set(obs.get("exclude_states") or ())

    # Build clean-first postings for species in pool that have any record on this character
    known_in_pool = char_obj.known_species & pool_indices
    doubted_in_pool = (char_obj.doubted_species & pool_indices) - known_in_pool
    recorded_in_pool = known_in_pool | doubted_in_pool

    pos_by_sp = defaultdict(set)
    excl_by_sp = defaultdict(set)
    for st, idxs in char_obj.states.items():
        for sp in (idxs & known_in_pool):
            pos_by_sp[sp].add(st)
    for base, idxs in char_obj.excluded_states.items():
        for sp in (idxs & known_in_pool):
            excl_by_sp[sp].add(base)
    if doubted_in_pool:
        for st, idxs in char_obj.doubted_states.items():
            for sp in (idxs & doubted_in_pool):
                pos_by_sp[sp].add(st)
        for base, idxs in char_obj.doubted_excluded_states.items():
            for sp in (idxs & doubted_in_pool):
                excl_by_sp[sp].add(base)

    outcomes = {}
    mismatch_recorded = {}
    n_match = 0
    n_eval = 0

    for sp in recorded_in_pool:
        sp_pos = pos_by_sp.get(sp, set())
        sp_excl = excl_by_sp.get(sp, set())
        if not sp_pos and not sp_excl:
            continue

        if obs_excl:
            # User observed a complement / exclusion (e.g. "not convex" or "flat or concave" excluding "convex")
            if (obs_excl & sp_excl) or (obs_states and (sp_pos & obs_states)) or (sp_pos and (sp_pos - obs_excl)):
                outcomes[sp] = "match"
                n_match += 1
                n_eval += 1
            elif sp_pos and (sp_pos <= obs_excl):
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = format_state_list(sorted(sp_pos))
                n_eval += 1
            else:
                # Species only asserts an unrelated exclusion (e.g. "not flat"): compatible, neutral
                outcomes[sp] = "unrecorded"
        else:
            # User observed positive state(s)
            if sp_pos & obs_states:
                outcomes[sp] = "match"
                n_match += 1
                n_eval += 1
            elif sp_pos:
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = format_state_list(sorted(sp_pos))
                n_eval += 1
            elif sp_excl and (obs_states <= sp_excl):
                outcomes[sp] = "mismatch"
                excl_sorted = sorted(sp_excl & obs_states)
                mismatch_recorded[sp] = (
                    f"not {excl_sorted[0]}" if len(excl_sorted) == 1 else "not " + format_state_list(excl_sorted)
                )
                n_eval += 1
            else:
                outcomes[sp] = "unrecorded"

    return outcomes, mismatch_recorded, n_match, n_eval


def _evaluate_numeric_observation(char_obj, obs, pool_indices):
    """
    Evaluate one numeric observation across ``pool_indices`` with a 15% soft measurement tolerance band.
    Returns ``(outcomes_by_sp, recorded_labels_for_mismatches, match_count, eval_count)``.
    """
    op = obs["op"]
    iv_map = {**char_obj.doubted_intervals, **char_obj.intervals} if char_obj.doubted_intervals else char_obj.intervals

    outcomes = {}
    mismatch_recorded = {}
    n_match = 0
    n_eval = 0

    if op == "range":
        v_lo = obs["min_value"]
        v_hi = obs["max_value"]
        tol = NUMERIC_NEAR_TOLERANCE * max(abs(0.5 * (v_lo + v_hi)), 0.1)
    else:
        val = obs["value"]
        tol = NUMERIC_NEAR_TOLERANCE * max(abs(val), 0.1)

    for sp in pool_indices:
        iv = iv_map.get(sp)
        if iv is None:
            continue
        lo, hi = iv
        n_eval += 1
        if op == "le":
            if lo <= val:
                outcomes[sp] = "match"
                n_match += 1
            elif lo <= val + tol:
                outcomes[sp] = "near"
            else:
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = _format_interval_label(lo, hi, char_obj.unit)
        elif op == "lt":
            if lo < val:
                outcomes[sp] = "match"
                n_match += 1
            elif lo <= val + tol:
                outcomes[sp] = "near"
            else:
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = _format_interval_label(lo, hi, char_obj.unit)
        elif op == "gt":
            if hi > val:
                outcomes[sp] = "match"
                n_match += 1
            elif hi >= val - tol:
                outcomes[sp] = "near"
            else:
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = _format_interval_label(lo, hi, char_obj.unit)
        elif op == "ge":
            if hi >= val:
                outcomes[sp] = "match"
                n_match += 1
            elif hi >= val - tol:
                outcomes[sp] = "near"
            else:
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = _format_interval_label(lo, hi, char_obj.unit)
        elif op == "eq":
            if lo <= val <= hi:
                outcomes[sp] = "match"
                n_match += 1
            elif lo - tol <= val <= hi + tol:
                outcomes[sp] = "near"
            else:
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = _format_interval_label(lo, hi, char_obj.unit)
        elif op == "range":
            if lo <= v_hi and hi >= v_lo:
                outcomes[sp] = "match"
                n_match += 1
            elif lo - tol <= v_hi and hi + tol >= v_lo:
                outcomes[sp] = "near"
            else:
                outcomes[sp] = "mismatch"
                mismatch_recorded[sp] = _format_interval_label(lo, hi, char_obj.unit)

    return outcomes, mismatch_recorded, n_match, n_eval


def score_observations(matrix, pool_indices, observations, user_obs_count=None):
    """
    Compute confidence-weighted Bayesian log-likelihoods, normalized posterior probabilities,
    per-species conflict lists, suspected conflicting observations, open-set novelty alerts,
    and exact leave-one-out choice impact diagnostics.
    """
    pool = set(pool_indices)
    n_pool = len(pool)
    obs_list = list(observations or ())
    n_user = len(obs_list) if user_obs_count is None else max(0, min(len(obs_list), int(user_obs_count)))
    if n_pool == 0:
        return {
            "scores": {},
            "ranked_indices": [],
            "exact_indices": [],
            "zero_conflict_indices": [],
            "hard_zero_conflict_indices": [],
            "has_conflicts": False,
            "has_soft_weights": False,
            "active_obs_count": 0,
            "suspected_conflicts": [],
            "unusual_combination": False,
            "novelty_alert": "",
            "observation_impacts": [],
        }

    pool_list = sorted(pool)
    log_liks = {sp: 0.0 for sp in pool_list}
    matched_counts = {sp: 0 for sp in pool_list}
    near_counts = {sp: 0 for sp in pool_list}
    eval_counts = {sp: 0 for sp in pool_list}
    mismatch_counts = {sp: 0 for sp in pool_list}
    hard_mismatch_counts = {sp: 0 for sp in pool_list}
    weighted_mismatches = {sp: 0.0 for sp in pool_list}
    conflicts_by_sp = {sp: [] for sp in pool_list}

    obs_weights = []
    obs_scored_flags = []
    obs_shift_deltas = []
    obs_all_mismatches = []
    obs_all_matches = []
    obs_scored_mismatches = []
    active_obs_count = 0
    has_soft_weights = False

    for obs in obs_list:
        enabled = bool(obs.get("enabled", True))
        conf = float(obs.get("confidence", 1.0))
        if not math.isfinite(conf):
            conf = 1.0
        conf = max(0.0, min(1.0, conf))
        weight = conf if enabled else 0.0
        obs_weights.append(weight)

        char_obj = matrix.char_by_id.get(obs["char_id"])
        if char_obj is None:
            obs_scored_flags.append(False)
            obs_shift_deltas.append({})
            obs_all_mismatches.append(frozenset())
            obs_all_matches.append(frozenset())
            obs_scored_mismatches.append(frozenset())
            continue

        if obs["kind"] == "categorical":
            outcomes, mismatch_recorded, n_match, n_eval = _evaluate_categorical_observation(char_obj, obs, pool)
        else:
            outcomes, mismatch_recorded, n_match, n_eval = _evaluate_numeric_observation(char_obj, obs, pool)

        mm_set = frozenset(sp for sp, oc in outcomes.items() if oc == "mismatch")
        mt_set = frozenset(sp for sp, oc in outcomes.items() if oc == "match")
        obs_all_mismatches.append(mm_set)
        obs_all_matches.append(mt_set)

        if weight <= 0.0:
            obs_scored_flags.append(False)
            obs_shift_deltas.append({})
            obs_scored_mismatches.append(frozenset())
            continue

        active_obs_count += 1
        if weight < 0.99:
            has_soft_weights = True
        is_hard = weight >= 0.99

        eps = OBS_ERROR_VISIBLE if char_obj.is_visible else OBS_ERROR_INTERNAL
        base_log_match = math.log(1.0 - eps)
        base_log_mismatch = math.log(eps)
        base_log_near = math.log(NUMERIC_NEAR_LIKELIHOOD)

        # Calibrated Bayesian marginal likelihood for unrecorded characters:
        # strictly below confirmed match (1 - eps) and well above contradiction (eps).
        q_o = (n_match / n_eval) if n_eval > 0 else 0.35
        p_missing = min(0.55, max(0.16, q_o * (1.0 - eps) + (1.0 - q_o) * eps))
        base_log_missing = math.log(p_missing)

        log_match = weight * base_log_match
        log_mismatch = weight * base_log_mismatch
        log_near = weight * base_log_near
        log_missing = weight * base_log_missing

        d_match = log_match - log_missing
        d_near = log_near - log_missing
        d_mismatch = log_mismatch - log_missing
        shift_delta = {}

        for sp in pool_list:
            outcome = outcomes.get(sp, "unrecorded")
            if outcome == "match":
                log_liks[sp] += log_match
                matched_counts[sp] += 1
                eval_counts[sp] += 1
                shift_delta[sp] = d_match
            elif outcome == "near":
                log_liks[sp] += log_near
                near_counts[sp] += 1
                eval_counts[sp] += 1
                shift_delta[sp] = d_near
            elif outcome == "mismatch":
                log_liks[sp] += log_mismatch
                mismatch_counts[sp] += 1
                if is_hard:
                    hard_mismatch_counts[sp] += 1
                weighted_mismatches[sp] += weight
                eval_counts[sp] += 1
                shift_delta[sp] = d_mismatch
                conflicts_by_sp[sp].append(
                    {
                        "char_id": obs["char_id"],
                        "char_label": obs["char_label"],
                        "observed": obs["label"],
                        "recorded": mismatch_recorded.get(sp, ""),
                        "confidence": round(weight, 2),
                    }
                )
            else:
                log_liks[sp] += log_missing

        obs_scored_flags.append(True)
        obs_shift_deltas.append(shift_delta)
        obs_scored_mismatches.append(mm_set)

    # Softmax normalization into posterior probabilities P(s | observations)
    max_ll = max(log_liks.values())
    unnorm = {sp: math.exp(max(-700.0, ll - max_ll)) for sp, ll in log_liks.items()}
    total_mass = sum(unnorm.values()) or 1.0

    scores = {}
    for sp in pool_list:
        post = unnorm[sp] / total_mass
        scores[sp] = {
            "log_lik": log_liks[sp],
            "posterior": post,
            "score_pct": round(post * 100.0, 1),
            "matched_count": matched_counts[sp],
            "near_count": near_counts[sp],
            "evaluated_count": eval_counts[sp],
            "mismatch_count": mismatch_counts[sp],
            "hard_mismatch_count": hard_mismatch_counts[sp],
            "weighted_mismatch": round(weighted_mismatches[sp], 4),
            "conflicts": conflicts_by_sp[sp],
        }

    ranked_indices = sorted(
        pool_list,
        key=lambda sp: (
            -round(scores[sp]["log_lik"], 9),
            round(scores[sp]["weighted_mismatch"], 6),
            scores[sp]["mismatch_count"],
            -scores[sp]["matched_count"],
            matrix.species[sp].scientific_name.casefold(),
            matrix.species[sp].species_id,
        ),
    )

    # Map derived observations (indices >= n_user) back to their source user observations
    derived_by_user = defaultdict(list)
    if n_user < len(obs_list):
        user_idxs_by_cid = defaultdict(list)
        for u_idx in range(n_user):
            user_idxs_by_cid[obs_list[u_idx]["char_id"]].append(u_idx)
        for d_idx in range(n_user, len(obs_list)):
            for src_cid in obs_list[d_idx].get("source_char_ids", ()):
                for u_idx in user_idxs_by_cid.get(src_cid, ()):
                    derived_by_user[u_idx].append(d_idx)

    if active_obs_count == 0:
        impacts = []
        for u_idx in range(n_user):
            group_idxs = [u_idx, *derived_by_user.get(u_idx, ())]
            st_mm = set()
            st_mt = set()
            for g in group_idxs:
                st_mm.update(obs_all_mismatches[g])
                st_mt.update(obs_all_matches[g])
            impacts.append(
                {
                    "standalone_matched": len(st_mt),
                    "standalone_eliminated": len(st_mm),
                    "standalone_eliminated_pct": round(100.0 * len(st_mm) / max(1, n_pool), 1),
                    "narrowed_species": 0,
                    "resolves_conflict_matches": 0,
                    "posterior_shift_pct": 0.0,
                    "top_prob_delta_pct": 0.0,
                    "changes_top_species": False,
                    "alt_top_species": None,
                    "impact_share_pct": 0.0,
                    "impact_rank": None,
                    "impact_level": "off",
                    "drives_labels": [
                        obs_list[d_idx]["char_label"]
                        for d_idx in derived_by_user.get(u_idx, ())
                    ],
                }
            )
        return {
            "scores": scores,
            "ranked_indices": ranked_indices,
            "exact_indices": list(ranked_indices),
            "zero_conflict_indices": list(ranked_indices),
            "hard_zero_conflict_indices": list(ranked_indices),
            "has_conflicts": False,
            "has_soft_weights": False,
            "active_obs_count": 0,
            "suspected_conflicts": [],
            "unusual_combination": False,
            "novelty_alert": "",
            "observation_impacts": impacts,
        }

    exact_indices = [
        sp for sp in ranked_indices
        if scores[sp]["mismatch_count"] == 0 and scores[sp]["near_count"] == 0 and scores[sp]["matched_count"] >= 1
    ]
    zero_conflict_indices = [sp for sp in ranked_indices if scores[sp]["mismatch_count"] == 0]
    hard_zero_conflict_indices = [sp for sp in ranked_indices if scores[sp]["hard_mismatch_count"] == 0]
    evaluated_species = [sp for sp in ranked_indices if scores[sp]["evaluated_count"] >= 1]
    has_conflicts = (
        len(exact_indices) == 0
        and len(evaluated_species) > 0
        and not any(scores[sp]["mismatch_count"] == 0 and scores[sp]["near_count"] >= 1 for sp in evaluated_species)
    )

    # Identify which earlier observation(s) are most frequently implicated in conflicts across top candidates
    suspected_conflicts = []
    if has_conflicts and evaluated_species:
        min_eval_mm = min(scores[sp]["mismatch_count"] for sp in evaluated_species)
        top_conflict_pool = [
            sp for sp in evaluated_species
            if scores[sp]["mismatch_count"] <= min_eval_mm
        ][:20]
        if not top_conflict_pool:
            top_conflict_pool = evaluated_species[:10]
        top_post_sum = sum(scores[sp]["posterior"] for sp in top_conflict_pool) or 1.0
        char_conflict_mass = Counter()
        for sp in top_conflict_pool:
            w = scores[sp]["posterior"] / top_post_sum
            seen_cids = set()
            for cf in scores[sp]["conflicts"]:
                cid = cf["char_id"]
                if cid not in seen_cids:
                    seen_cids.add(cid)
                    char_conflict_mass[cid] += w
        suspected_conflicts = [
            cid for cid, mass in char_conflict_mass.most_common()
            if mass >= 0.20
        ]
        if not suspected_conflicts and char_conflict_mass:
            suspected_conflicts = [char_conflict_mass.most_common(1)[0][0]]

    # Open-set / novel species detection: >= 3 distinct active evaluated characters and >= 2 contradictions
    n_distinct_obs_chars = len(
        {
            obs["char_id"]
            for idx, obs in enumerate(obs_list)
            if obs_scored_flags[idx]
        }
    )
    has_clean_or_single_conflict = any(
        scores[sp]["matched_count"] >= 1 and scores[sp]["mismatch_count"] <= 1
        for sp in pool_list
    )
    eval2_species = [sp for sp in pool_list if scores[sp]["evaluated_count"] >= 2]
    best_eval_min_mm = min((scores[sp]["mismatch_count"] for sp in eval2_species), default=0)
    unusual_combination = (
        n_distinct_obs_chars >= 3
        and not has_clean_or_single_conflict
        and bool(eval2_species)
        and best_eval_min_mm >= 2
    )
    novelty_alert = NOVELTY_ALERT_MESSAGE if unusual_combination else ""

    # Exact leave-one-out counterfactual impact for every picked user observation
    top_sp = ranked_indices[0]
    zero_mm_with = len(zero_conflict_indices)
    active_user_groups = sum(
        1
        for u_idx in range(n_user)
        if obs_weights[u_idx] > 0.0
        and (
            obs_scored_flags[u_idx]
            or any(obs_scored_flags[d_idx] for d_idx in derived_by_user.get(u_idx, ()))
        )
    )

    impacts = []
    raw_tvds = []
    for u_idx in range(n_user):
        group_idxs = [u_idx, *derived_by_user.get(u_idx, ())]
        drives_labels = [obs_list[d_idx]["char_label"] for d_idx in derived_by_user.get(u_idx, ())]
        st_mm = set()
        st_mt = set()
        for g in group_idxs:
            st_mm.update(obs_all_mismatches[g])
            st_mt.update(obs_all_matches[g])
        st_elim = len(st_mm)
        st_elim_pct = round(100.0 * st_elim / max(1, n_pool), 1)
        st_match = len(st_mt)

        is_group_active = obs_weights[u_idx] > 0.0 and any(obs_scored_flags[g] for g in group_idxs)
        if not is_group_active:
            raw_tvds.append(0.0)
            impacts.append(
                {
                    "standalone_matched": st_match,
                    "standalone_eliminated": st_elim,
                    "standalone_eliminated_pct": st_elim_pct,
                    "narrowed_species": 0,
                    "resolves_conflict_matches": 0,
                    "posterior_shift_pct": 0.0,
                    "top_prob_delta_pct": 0.0,
                    "changes_top_species": False,
                    "alt_top_species": None,
                    "impact_share_pct": 0.0,
                    "impact_rank": None,
                    "impact_level": "off",
                    "drives_labels": drives_labels,
                }
            )
            continue

        combined_shift = {}
        group_mm_counts = Counter()
        for g in group_idxs:
            if not obs_scored_flags[g]:
                continue
            for sp, delta in obs_shift_deltas[g].items():
                combined_shift[sp] = combined_shift.get(sp, 0.0) + delta
            for sp in obs_scored_mismatches[g]:
                group_mm_counts[sp] += 1

        ll_wo = {}
        max_wo = -1e300
        for sp in pool_list:
            v = log_liks[sp] - combined_shift.get(sp, 0.0)
            ll_wo[sp] = v
            if v > max_wo:
                max_wo = v

        unnorm_wo = {sp: math.exp(max(-700.0, ll_wo[sp] - max_wo)) for sp in pool_list}
        tot_wo = sum(unnorm_wo.values()) or 1.0
        post_wo = {sp: unnorm_wo[sp] / tot_wo for sp in pool_list}

        tvd = 0.5 * sum(abs(scores[sp]["posterior"] - post_wo[sp]) for sp in pool_list)
        tvd = max(0.0, min(1.0, tvd))
        raw_tvds.append(tvd)

        top_prob_delta_pct = round((scores[top_sp]["posterior"] - post_wo[top_sp]) * 100.0, 1)

        zero_mm_without = sum(
            1
            for sp in pool_list
            if (mismatch_counts[sp] - group_mm_counts.get(sp, 0)) <= 0
        )
        narrowed_species = max(0, zero_mm_without - zero_mm_with)
        resolves_conflict_matches = (
            zero_mm_without if (has_conflicts and zero_mm_with == 0 and zero_mm_without > 0) else 0
        )

        changes_top = False
        alt_top_info = None
        if active_user_groups >= 2 and n_pool >= 2:
            alt_sp = min(
                pool_list,
                key=lambda sp: (
                    -round(ll_wo[sp], 9),
                    matrix.species[sp].scientific_name.casefold(),
                    matrix.species[sp].species_id,
                ),
            )
            if alt_sp != top_sp and post_wo[alt_sp] > (1.0 / n_pool) + 1e-6:
                changes_top = True
                alt_rec = matrix.species[alt_sp]
                alt_top_info = {
                    "species_id": alt_rec.species_id,
                    "scientific_name": alt_rec.scientific_name,
                    "score_pct": round(post_wo[alt_sp] * 100.0, 1),
                }

        impacts.append(
            {
                "standalone_matched": st_match,
                "standalone_eliminated": st_elim,
                "standalone_eliminated_pct": st_elim_pct,
                "narrowed_species": narrowed_species,
                "resolves_conflict_matches": resolves_conflict_matches,
                "posterior_shift_pct": round(tvd * 100.0, 1),
                "top_prob_delta_pct": top_prob_delta_pct,
                "changes_top_species": changes_top,
                "alt_top_species": alt_top_info,
                "impact_share_pct": 0.0,
                "impact_rank": None,
                "impact_level": "low",
                "drives_labels": drives_labels,
            }
        )

    # Normalize contribution share across active observations and assign impact rank/tier
    active_idxs = [
        idx
        for idx in range(n_user)
        if impacts[idx]["impact_level"] != "off"
    ]
    total_tvd = sum(raw_tvds[idx] for idx in active_idxs)
    if total_tvd > 1e-9:
        for idx in active_idxs:
            impacts[idx]["impact_share_pct"] = round(100.0 * raw_tvds[idx] / total_tvd, 1)
    elif active_idxs:
        total_elim = sum(impacts[idx]["standalone_eliminated"] for idx in active_idxs)
        if total_elim > 0:
            for idx in active_idxs:
                impacts[idx]["impact_share_pct"] = round(
                    100.0 * impacts[idx]["standalone_eliminated"] / total_elim, 1
                )

    ranked_active = sorted(
        active_idxs,
        key=lambda idx: (
            -raw_tvds[idx],
            -impacts[idx]["narrowed_species"],
            -impacts[idx]["standalone_eliminated"],
            idx,
        ),
    )
    for rank_pos, idx in enumerate(ranked_active, start=1):
        imp = impacts[idx]
        imp["impact_rank"] = rank_pos
        if imp["changes_top_species"] or imp["posterior_shift_pct"] >= 30.0 or (
            len(ranked_active) >= 2 and imp["impact_share_pct"] >= 35.0
        ):
            imp["impact_level"] = "high"
        elif imp["posterior_shift_pct"] >= 10.0 or imp["narrowed_species"] > 0:
            imp["impact_level"] = "medium"
        else:
            imp["impact_level"] = "low"

    return {
        "scores": scores,
        "ranked_indices": ranked_indices,
        "exact_indices": exact_indices,
        "zero_conflict_indices": zero_conflict_indices,
        "hard_zero_conflict_indices": hard_zero_conflict_indices,
        "has_conflicts": has_conflicts,
        "has_soft_weights": has_soft_weights,
        "active_obs_count": active_obs_count,
        "suspected_conflicts": suspected_conflicts,
        "unusual_combination": unusual_combination,
        "novelty_alert": novelty_alert,
        "observation_impacts": impacts,
    }


def _species_ranked_summary(rec, score_info=None):
    base = _species_summary(rec)
    if not score_info:
        return {
            **base,
            "posterior": 0.0,
            "score_pct": 0.0,
            "matched_count": 0,
            "near_count": 0,
            "evaluated_count": 0,
            "mismatch_count": 0,
            "conflicts": [],
        }
    return {
        **base,
        "posterior": round(score_info["posterior"], 6),
        "score_pct": score_info["score_pct"],
        "matched_count": score_info["matched_count"],
        "near_count": score_info["near_count"],
        "evaluated_count": score_info["evaluated_count"],
        "mismatch_count": score_info["mismatch_count"],
        "conflicts": list(score_info["conflicts"]),
    }


# --- Step-by-step interactive evaluation -----------------------------------------------------------------


def peek_cached_initial_step(scope="", sex="", source_mode="all", include_unrecorded=True):
    """
    Non-blocking cache peek for a root ``evaluate_step()`` payload.
    Returns a cached payload dict (0 DB queries) when warm, or ``None`` when cold.
    """
    norm_scope, _, _ = normalize_scope(scope)
    sex = normalize_sex(sex)
    source_mode = normalize_source_mode(source_mode)
    ver = get_key_version()
    cache_key = _init_step_cache_key(ver, norm_scope, sex, source_mode)
    local_hit = _local_get(cache_key)
    if local_hit is not None:
        out = copy.deepcopy(local_hit)
        out["include_unrecorded"] = bool(include_unrecorded)
        return out
    remote_hit = _cache_get(cache_key)
    if remote_hit is not None:
        _local_set(cache_key, remote_hit)
        out = copy.deepcopy(remote_hit)
        out["include_unrecorded"] = bool(include_unrecorded)
        return out
    return None


def evaluate_step(
    scope="",
    sex="",
    source_mode="all",
    include_unrecorded=True,
    path=None,
    observations=None,
    skipped=None,
    preferred_char="",
    candidate_subjects=None,
    include_matrix=True,
):
    """
    Evaluate the hybrid Matrix + Error-Tolerant Bayesian identification key state after
    replaying ``observations`` (and/or legacy ``path``), compute Bayesian posterior rankings,
    conflict flags, open-set novelty alerts, and select the highest expected-information-gain
    next bifurcating couplet.

    ``candidate_subjects`` (optional iterable of ``species:<id>`` or ``<id>``) restricts the
    initial candidate pool cleanly, enabling hybrid AI-to-Key handoff in Phase 4.
    """
    norm_scope, _, _ = normalize_scope(scope)
    sex = normalize_sex(sex)
    source_mode = normalize_source_mode(source_mode)
    include_unrec = bool(include_unrecorded)
    pref = str(preferred_char or "")
    has_inputs = bool(path) or bool(observations)
    is_root_cacheable = (
        not has_inputs
        and not skipped
        and not pref
        and candidate_subjects is None
        and bool(include_matrix)
    )

    init_cache_key = None
    if is_root_cacheable:
        ver = get_key_version()
        init_cache_key = _init_step_cache_key(ver, norm_scope, sex, source_mode)
        local_hit = _local_get(init_cache_key)
        if local_hit is not None:
            out = copy.deepcopy(local_hit)
            out["include_unrecorded"] = include_unrec
            return out
        remote_hit = _cache_get(init_cache_key)
        if remote_hit is not None:
            _local_set(init_cache_key, remote_hit)
            out = copy.deepcopy(remote_hit)
            out["include_unrecorded"] = include_unrec
            return out

    matrix = build_scope_matrix(scope=norm_scope, sex=sex, source_mode=source_mode)
    subject_filter = normalize_candidate_subjects(candidate_subjects)
    if subject_filter is not None:
        initial_pool = {i for i, rec in enumerate(matrix.species) if rec.subject in subject_filter}
    else:
        initial_pool = set(range(matrix.n_species))
    initial_pool_count = len(initial_pool)

    applied_observations = normalize_observations(matrix, path=path, observations=observations)
    derived_observations, derived_ratios = derive_measurement_observations(matrix, applied_observations)
    scoring_observations = applied_observations + derived_observations
    scoring = score_observations(
        matrix,
        initial_pool,
        scoring_observations,
        user_obs_count=len(applied_observations),
    )
    scores = scoring["scores"]
    ranked_indices = scoring["ranked_indices"]
    exact_indices = scoring["exact_indices"]
    zero_conflict_indices = scoring["zero_conflict_indices"]
    hard_zero_conflict_indices = scoring.get("hard_zero_conflict_indices", zero_conflict_indices)
    has_conflicts = scoring["has_conflicts"]
    has_soft_weights = bool(scoring.get("has_soft_weights", False))
    active_obs_count = int(scoring.get("active_obs_count", 0))
    suspected_conflicts = scoring["suspected_conflicts"]
    observation_impacts = scoring.get("observation_impacts", [])
    suspected_set = set(suspected_conflicts)
    for d_obs in derived_observations:
        if d_obs["char_id"] in suspected_set:
            for src_cid in d_obs.get("source_char_ids", ()):
                suspected_set.add(src_cid)
    unusual_combination = scoring["unusual_combination"]
    novelty_alert = scoring["novelty_alert"]

    for idx, obs in enumerate(applied_observations):
        imp = observation_impacts[idx] if idx < len(observation_impacts) else None
        if imp is not None:
            obs["impact"] = imp
            obs["impact_share_pct"] = imp["impact_share_pct"]
            obs["posterior_shift_pct"] = imp["posterior_shift_pct"]
            obs["narrowed_species"] = imp["narrowed_species"]
            obs["standalone_eliminated"] = imp["standalone_eliminated"]
            obs["standalone_eliminated_pct"] = imp["standalone_eliminated_pct"]
            obs["top_prob_delta_pct"] = imp["top_prob_delta_pct"]
            obs["changes_top_species"] = imp["changes_top_species"]
            obs["alt_top_species"] = imp["alt_top_species"]
            obs["impact_rank"] = imp["impact_rank"]
            obs["impact_level"] = imp["impact_level"]
            obs["drives_labels"] = imp["drives_labels"]

    # Build refinement constraints for choosing the next Guided Question
    exhausted_chars = set()
    allowed_states = {}
    numeric_bounds = {}
    applied_path = []

    for obs in scoring_observations:
        cid = obs["char_id"]
        is_derived = bool(obs.get("derived"))
        is_active = bool(obs.get("enabled", True)) and float(obs.get("confidence", 1.0)) > 0.0
        if not is_derived:
            obs["suspected_conflict"] = bool(is_active and cid in suspected_set)
        if not is_active:
            # Keep paused or zero-confidence choices from being immediately re-asked
            exhausted_chars.add(cid)
            continue
        if is_derived:
            exhausted_chars.add(cid)
        if obs["kind"] == "categorical":
            states = obs["states"]
            excl_st = obs["exclude_states"]
            if has_conflicts or has_soft_weights or is_derived or len(states) <= 1:
                exhausted_chars.add(cid)
            else:
                prev = allowed_states.get(cid)
                allowed_states[cid] = set(states) if prev is None else (prev & set(states))
            applied_path.append(
                {
                    "char_id": cid,
                    "char_label": obs["char_label"],
                    "branch": obs["branch"],
                    "lead": {"kind": "categorical", "states": list(states), "exclude_states": list(excl_st)},
                    "lead_label": obs["label"],
                    "source": obs["source"],
                    "confidence": obs.get("confidence", 1.0),
                }
            )
        else:
            op = obs["op"]
            if has_conflicts or has_soft_weights or is_derived or op in ("eq", "range"):
                exhausted_chars.add(cid)
            elif op in ("le", "lt"):
                prev_lo, prev_hi = numeric_bounds.get(cid, (None, None))
                t = obs["value"]
                numeric_bounds[cid] = (prev_lo, t if prev_hi is None else min(prev_hi, t))
            elif op in ("gt", "ge"):
                prev_lo, prev_hi = numeric_bounds.get(cid, (None, None))
                t = obs["value"]
                numeric_bounds[cid] = (t if prev_lo is None else max(prev_lo, t), prev_hi)
            applied_path.append(
                {
                    "char_id": cid,
                    "char_label": obs["char_label"],
                    "branch": obs["branch"],
                    "lead": {
                        "kind": "numeric",
                        "op": op,
                        "threshold": obs.get("threshold"),
                        "value": obs.get("value"),
                    },
                    "lead_label": obs["label"],
                    "source": obs["source"],
                    "confidence": obs.get("confidence", 1.0),
                }
            )

    # Determine displayed Likely Species list and posterior-weighted active pool for next question
    q_conflict_sigs = None
    if active_obs_count == 0:
        display_indices = sorted(initial_pool, key=lambda i: matrix.species[i].scientific_name.casefold())
        q_pool = initial_pool
        q_weights = None
        exact_match_count = len(initial_pool)
        runner_up_indices = []
    elif has_soft_weights:
        exact_match_count = len(exact_indices)
        if hard_zero_conflict_indices:
            if include_unrec:
                display_indices = hard_zero_conflict_indices
            else:
                eval_hard = [sp for sp in hard_zero_conflict_indices if scores[sp]["evaluated_count"] >= 1]
                display_indices = eval_hard or hard_zero_conflict_indices
        else:
            eval_ranked = [sp for sp in ranked_indices if scores[sp]["evaluated_count"] >= 1]
            if eval_ranked:
                min_hard = min(scores[sp]["hard_mismatch_count"] for sp in eval_ranked)
                display_indices = [sp for sp in eval_ranked if scores[sp]["hard_mismatch_count"] <= min_hard]
                if len(display_indices) < 2:
                    display_indices = [sp for sp in eval_ranked if scores[sp]["hard_mismatch_count"] <= min_hard + 1]
            else:
                display_indices = ranked_indices

        # Build posterior-weighted question pool from the highest-probability species
        q_list = []
        cum_mass = 0.0
        for sp in display_indices[:120]:
            q_list.append(sp)
            cum_mass += scores[sp]["posterior"]
            if len(q_list) >= 2 and cum_mass >= 0.98:
                break
        if len(q_list) == 1 and len(display_indices) >= 2:
            q_list.append(display_indices[1])
        q_pool = set(q_list)
        q_mass = sum(scores[sp]["posterior"] for sp in q_list) or 1.0
        q_weights = {sp: scores[sp]["posterior"] / q_mass for sp in q_list} if len(q_list) >= 2 else None
        runner_up_indices = []
    elif exact_indices:
        exact_match_count = len(exact_indices)
        if include_unrec:
            display_indices = [sp for sp in zero_conflict_indices if scores[sp]["near_count"] == 0]
        else:
            display_indices = exact_indices

        if len(exact_indices) >= 2:
            q_list = exact_indices[:250]
            q_pool = set(q_list)
            q_mass = sum(scores[sp]["posterior"] for sp in q_list) or 1.0
            q_weights = {sp: scores[sp]["posterior"] / q_mass for sp in q_list}
        else:
            # Single exact match: check if runner-ups warrant a confirming question
            top_sp = exact_indices[0]
            top_post = scores[top_sp]["posterior"]
            competing = [
                sp for sp in ranked_indices
                if sp == top_sp
                or (
                    scores[sp]["evaluated_count"] >= 1
                    and scores[sp]["mismatch_count"] <= 1
                    and scores[sp]["posterior"] >= top_post * 0.04
                )
            ][:40]
            if len(competing) >= 2 and top_post < 0.90:
                q_pool = set(competing)
                q_mass = sum(scores[sp]["posterior"] for sp in competing) or 1.0
                q_weights = {sp: scores[sp]["posterior"] / q_mass for sp in competing}
            else:
                q_pool = set(exact_indices)
                q_weights = None

        runner_up_indices = []
        if len(exact_indices) <= 3 and active_obs_count >= 2:
            exact_set = set(display_indices)
            runner_up_indices = [
                sp for sp in ranked_indices
                if sp not in exact_set
                and (
                    (scores[sp]["mismatch_count"] == 0 and scores[sp]["near_count"] >= 1)
                    or (scores[sp]["mismatch_count"] == 1 and scores[sp]["matched_count"] >= 1)
                )
            ][:MAX_RUNNER_UPS]
    else:
        exact_match_count = 0
        eval_ranked = [sp for sp in ranked_indices if scores[sp]["evaluated_count"] >= 1]
        near_only = [
            sp for sp in eval_ranked
            if scores[sp]["mismatch_count"] == 0 and scores[sp]["near_count"] >= 1
        ]
        if near_only:
            # Soft numeric tolerance matches exist without contradictions; preserve unrecorded species too
            display_indices = zero_conflict_indices if include_unrec else near_only
            q_list = near_only[:120]
            q_pool = set(q_list)
            q_mass = sum(scores[sp]["posterior"] for sp in q_list) or 1.0
            q_weights = {sp: scores[sp]["posterior"] / q_mass for sp in q_list}
        elif eval_ranked:
            min_mm = min(scores[sp]["mismatch_count"] for sp in eval_ranked)
            recovery = [sp for sp in eval_ranked if scores[sp]["mismatch_count"] <= min_mm]
            if len(recovery) < 2:
                recovery = [sp for sp in eval_ranked if scores[sp]["mismatch_count"] <= min_mm + 1]
            if not recovery:
                recovery = eval_ranked[:20]
            display_indices = recovery
            q_list = recovery[:120]
            q_pool = set(q_list)
            q_mass = sum(scores[sp]["posterior"] for sp in q_list) or 1.0
            q_weights = {sp: scores[sp]["posterior"] / q_mass for sp in q_list}
            q_conflict_sigs = {
                sp: tuple(sorted({cf["char_id"] for cf in scores[sp]["conflicts"]}))
                for sp in q_list
            }
        else:
            # Every species in scope was unrecorded on the entered traits
            display_indices = zero_conflict_indices if include_unrec else []
            q_pool = set(display_indices)
            q_weights = None
        runner_up_indices = []

    user_skipped = [str(cid) for cid in (skipped or ()) if cid in matrix.char_by_id]
    excluded = exhausted_chars | set(user_skipped)
    rules = knowledge_key_rules.get_compiled_rules()

    ranked = rank_splits(
        matrix,
        q_pool,
        skipped_chars=excluded,
        include_unrecorded=include_unrec,
        allowed_states_by_char=allowed_states,
        bounds_by_char=numeric_bounds,
        limit=4,
        weights=q_weights,
        conflict_sigs=q_conflict_sigs,
        rules=rules,
    )

    active_split = None
    alternatives = []
    if pref and pref in matrix.char_by_id and pref not in excluded and len(q_pool) >= 2:
        pref_char_obj = matrix.char_by_id[pref]
        if not rules.is_character_blocked(pref_char_obj.char_id, pref_char_obj.aspect, pref_char_obj.group):
            if pref_char_obj.kind == "categorical":
                active_split = _categorical_split(
                    pref_char_obj,
                    q_pool,
                    use_doubted=False,
                    allowed_states=allowed_states.get(pref),
                    include_unrecorded=include_unrec,
                    weights=q_weights,
                    rules=rules,
                ) or _categorical_split(
                    pref_char_obj,
                    q_pool,
                    use_doubted=True,
                    allowed_states=allowed_states.get(pref),
                    include_unrecorded=include_unrec,
                    weights=q_weights,
                    rules=rules,
                )
            else:
                active_split = _numeric_split(
                    pref_char_obj,
                    q_pool,
                    use_doubted=False,
                    bounds=numeric_bounds.get(pref),
                    include_unrecorded=include_unrec,
                    weights=q_weights,
                ) or _numeric_split(
                    pref_char_obj,
                    q_pool,
                    use_doubted=True,
                    bounds=numeric_bounds.get(pref),
                    include_unrecorded=include_unrec,
                    weights=q_weights,
                )

    if active_split is not None:
        alternatives = [r for r in ranked if r["char_id"] != active_split["char_id"]][:3]
    elif ranked:
        active_split = ranked[0]
        alternatives = ranked[1:4]

    remaining_count = len(display_indices)

    # Determine clean single dominant top_match confirmation card
    top_match = None
    if active_obs_count > 0 and display_indices:
        lead_sp = display_indices[0]
        lead_score = scores[lead_sp]
        clean_dominant = (
            lead_score["mismatch_count"] == 0
            and lead_score["matched_count"] >= 1
            and (exact_match_count == 1 or lead_score["posterior"] >= 0.90)
        )
        soft_dominant = (
            has_soft_weights
            and lead_score["hard_mismatch_count"] == 0
            and lead_score["matched_count"] >= 1
            and lead_score["posterior"] >= 0.85
        )
        if clean_dominant or soft_dominant:
            top_match = _species_ranked_summary(matrix.species[lead_sp], lead_score)
    elif active_obs_count == 0 and len(initial_pool) == 1:
        only_sp = next(iter(initial_pool))
        top_match = _species_ranked_summary(matrix.species[only_sp], scores.get(only_sp))

    is_terminal = (top_match is not None) or (remaining_count <= 1) or (active_split is None)

    active_ranked_obs = [
        obs
        for obs in applied_observations
        if obs.get("impact_rank") is not None
    ]
    active_ranked_obs.sort(key=lambda o: o["impact_rank"])
    choices_summary = {
        "total_picked": len(applied_observations),
        "active_count": sum(
            1
            for obs in applied_observations
            if obs.get("enabled", True) and float(obs.get("confidence", 1.0)) > 0.0
        ),
        "disabled_count": sum(
            1
            for obs in applied_observations
            if (not obs.get("enabled", True)) or float(obs.get("confidence", 1.0)) <= 0.0
        ),
        "uncertain_count": sum(
            1
            for obs in applied_observations
            if obs.get("enabled", True) and 0.0 < float(obs.get("confidence", 1.0)) < 0.99
        ),
        "highest_impact_label": active_ranked_obs[0]["char_label"] if active_ranked_obs else "",
        "lowest_impact_label": active_ranked_obs[-1]["char_label"] if len(active_ranked_obs) >= 2 else "",
    }

    terminal_details = []
    if is_terminal or remaining_count <= MAX_TERMINAL_DETAILS:
        top_for_prov = display_indices[:MAX_TERMINAL_DETAILS]
        raw_prov = _terminal_provenance(matrix, top_for_prov, applied_path)
        prov_by_id = {item["species_id"]: item for item in raw_prov}
        for sp_idx in top_for_prov:
            sp_id = matrix.species[sp_idx].species_id
            prov = prov_by_id.get(sp_id)
            if prov is not None:
                sc = scores.get(sp_idx)
                if sc:
                    prov["posterior"] = round(sc["posterior"], 6)
                    prov["score_pct"] = sc["score_pct"]
                    prov["matched_count"] = sc["matched_count"]
                    prov["evaluated_count"] = sc["evaluated_count"]
                    prov["mismatch_count"] = sc["mismatch_count"]
                    prov["conflicts"] = list(sc["conflicts"])
                terminal_details.append(prov)
        if top_match is not None and top_match["species_id"] in prov_by_id:
            top_match["matched_traits"] = prov_by_id[top_match["species_id"]].get("matched_traits", [])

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
        "observations": applied_observations,
        "choices_summary": choices_summary,
        "has_soft_weights": has_soft_weights,
        "derived_ratios": derived_ratios,
        "size_measurements": build_size_measurements_metadata(matrix, rules=rules),
        "skipped": user_skipped,
        "remaining_count": remaining_count,
        "exact_match_count": exact_match_count,
        "has_conflicts": has_conflicts,
        "suspected_conflicts": suspected_conflicts,
        "unusual_combination": unusual_combination,
        "novelty_alert": novelty_alert,
        "top_match": top_match,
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
        "candidates": [
            _species_ranked_summary(matrix.species[i], scores.get(i))
            for i in display_indices[:MAX_CANDIDATES_SHOWN]
        ],
        "runner_ups": [
            _species_ranked_summary(matrix.species[i], scores.get(i))
            for i in runner_up_indices
        ],
        "candidates_truncated": remaining_count > MAX_CANDIDATES_SHOWN,
        "terminal_details": terminal_details,
        "diagnostics": diagnostics,
    }
    if include_matrix:
        payload["matrix_characters"] = build_matrix_catalog(matrix)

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
                f"This scope has {pool_count} species with description records, above the "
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
    rules = knowledge_key_rules.get_compiled_rules()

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
            rules=rules,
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


def audit_key_logic(scope="", sex="", source_mode="all", limit_multi_state=150):
    """
    Inspect every categorical character split and root step couplet in ``scope`` against all active
    ``KeyLogicRule`` entries. Returns a JSON-serializable report confirming 0 violations and surfacing
    multi-state leads for curator review.
    """
    norm_scope, _, _ = normalize_scope(scope)
    sex = normalize_sex(sex)
    source_mode = normalize_source_mode(source_mode)

    rules = knowledge_key_rules.get_compiled_rules()
    matrix = build_scope_matrix(scope=norm_scope, sex=sex, source_mode=source_mode)
    all_candidates = set(range(matrix.n_species))

    total_categorical = 0
    valid_splits = 0
    suppressed_by_rules = 0
    violations = []
    multi_state_leads = []

    for char_obj in matrix.characters:
        if char_obj.kind != "categorical":
            continue
        total_categorical += 1
        split = _categorical_split(
            char_obj,
            all_candidates,
            is_full_pool=True,
            rules=rules,
        )
        if split is None:
            unfiltered = _categorical_split(
                char_obj,
                all_candidates,
                is_full_pool=True,
                rules=knowledge_key_rules.EMPTY_RULES,
            )
            if unfiltered is not None:
                suppressed_by_rules += 1
            continue

        valid_splits += 1
        lead_a = split["lead_a"]
        lead_b = split["lead_b"]
        errs = rules.validate_split(
            char_obj.char_id,
            char_obj.aspect,
            char_obj.group,
            lead_a.get("states", ()),
            lead_b.get("states", ()),
            a_excl=lead_a.get("exclude_states", ()),
            b_excl=lead_b.get("exclude_states", ()),
            a_label=lead_a.get("label", ""),
            b_label=lead_b.get("label", ""),
        )
        if errs:
            violations.append(
                {
                    "char_id": char_obj.char_id,
                    "char_label": char_obj.label,
                    "aspect": char_obj.aspect,
                    "lead_a_label": lead_a.get("label", ""),
                    "lead_b_label": lead_b.get("label", ""),
                    "reasons": errs,
                }
            )
        states_a = list(lead_a.get("states", ()))
        states_b = list(lead_b.get("states", ()))
        if len(states_a) >= 2 or len(states_b) >= 2:
            multi_state_leads.append(
                {
                    "char_id": char_obj.char_id,
                    "char_label": char_obj.label,
                    "group": char_obj.group,
                    "aspect": char_obj.aspect,
                    "lead_a_states": states_a,
                    "lead_b_states": states_b,
                    "lead_a_label": lead_a.get("label", ""),
                    "lead_b_label": lead_b.get("label", ""),
                    "species_covered": int(split["known_exclusive"] + split["both_count"]),
                }
            )

    root_step = evaluate_step(scope=norm_scope, sex=sex, source_mode=source_mode, include_unrecorded=True)
    root_couplet = root_step.get("couplet")
    if root_couplet and root_couplet.get("kind") == "categorical":
        ra = root_couplet.get("lead_a") or {}
        rb = root_couplet.get("lead_b") or {}
        root_errs = rules.validate_split(
            root_couplet.get("char_id", ""),
            root_couplet.get("aspect", ""),
            root_couplet.get("group", ""),
            ra.get("states", ()),
            rb.get("states", ()),
            a_excl=ra.get("exclude_states", ()),
            b_excl=rb.get("exclude_states", ()),
            a_label=ra.get("label", ""),
            b_label=rb.get("label", ""),
        )
        if root_errs:
            violations.append(
                {
                    "char_id": root_couplet.get("char_id", ""),
                    "char_label": root_couplet.get("char_label", ""),
                    "aspect": root_couplet.get("aspect", ""),
                    "lead_a_label": ra.get("label", ""),
                    "lead_b_label": rb.get("label", ""),
                    "reasons": root_errs,
                }
            )

    multi_state_leads.sort(
        key=lambda item: (-item["species_covered"], item["char_label"].casefold(), item["char_id"])
    )
    cap = max(0, int(limit_multi_state)) if limit_multi_state is not None else len(multi_state_leads)
    return {
        "scope": matrix.scope,
        "scope_label": matrix.scope_label,
        "total_species": matrix.n_species,
        "total_categorical_characters": total_categorical,
        "valid_splits": valid_splits,
        "suppressed_by_rules": suppressed_by_rules,
        "violation_count": len(violations),
        "violations": violations,
        "multi_state_count": len(multi_state_leads),
        "multi_state_leads": multi_state_leads[:cap],
        "active_rule_count": rules.rule_count,
    }


def warm_key_cache(*, include_subfamilies=True, include_keys_only=False):
    """
    Precompute and cache hot Identification Key payloads in Redis and local RAM:
      * Compiled KeyLogicRule ruleset
      * available_scopes()
      * Global ScopeMatrix + root evaluate_step() for source_mode="all" (and optionally "keys_only")
      * Per-subfamily ScopeMatrix + root evaluate_step() for every subfamily with trait data
    """
    t0 = time.monotonic()
    prev_warming = getattr(_WARM_STATE, "active", False)
    _WARM_STATE.active = True
    try:
        knowledge_key_rules.get_compiled_rules()
        scopes = available_scopes()
        modes = ("all", "keys_only") if include_keys_only else ("all",)
        for mode in modes:
            build_scope_matrix(scope="", sex="", source_mode=mode)
            evaluate_step(scope="", sex="", source_mode=mode, include_unrecorded=True)

        subfamilies_warmed = 0
        if include_subfamilies:
            for item in scopes.get("subfamilies", ()):
                sf_scope = item.get("value") or ""
                if not sf_scope:
                    continue
                build_scope_matrix(scope=sf_scope, sex="", source_mode="all")
                evaluate_step(scope=sf_scope, sex="", source_mode="all", include_unrecorded=True)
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
