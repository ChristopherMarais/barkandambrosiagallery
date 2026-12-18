"""
Deterministic Identification Key logic rules engine and pre-filled entomological catalog.

Prevents contradictory, non-contiguous, synonym-splitting, or unusable leads from ever
being emitted by the Identification Key, with zero LLM calls at runtime and 0-DB-query
caching keyed on ``taxonomy_key:ver``.
"""
from collections import defaultdict
from dataclasses import dataclass, field
import fnmatch
import re
import threading

from django.core.cache import cache

from .knowledge_models import KeyLogicRule

_RULES_LOCK = threading.Lock()
_LOCAL_RULES_VERSION = None
_LOCAL_RULES_VALUE = None

_CMP_OP_RE = re.compile(r"\s+(<=|>=|<|>|=)\s+")
_CMP_OP_RANKS = {
    "<": 0,
    "<=": 1,
    "=": 2,
    ">=": 3,
    ">": 4,
}


def norm_term(value):
    """Canonical lowercase term string for rule matching."""
    cleaned = " ".join(str(value or "").replace("\x00", "").split()).strip().rstrip(".,;:")
    return cleaned.lower()


def split_patterns(raw_pattern):
    """Parse a comma- or semicolon-separated glob pattern string into lowercase patterns."""
    raw = str(raw_pattern or "").strip()
    if not raw:
        return ("*",)
    parts = [p.strip().lower() for p in re.split(r"[,;]", raw) if p.strip()]
    return tuple(parts) if parts else ("*",)


def is_catchall_pattern(patterns):
    """Return True when any glob matches every character indiscriminately."""
    return any(p in ("*", "**") for p in patterns)


def pattern_matches(patterns, char_id="", aspect="", group=""):
    """Match normalized globs case-insensitively against char_id, aspect, group, and group|aspect."""
    if not patterns or is_catchall_pattern(patterns):
        return True
    cid = (char_id or "").strip().lower()
    asp = (aspect or "").strip().lower()
    grp = (group or "").strip().lower()
    candidates = [c for c in (cid, asp, grp, f"{grp}|{asp}" if (grp or asp) else "") if c]
    if not candidates:
        return False
    for pat in patterns:
        for cand in candidates:
            if fnmatch.fnmatchcase(cand, pat):
                return True
    return False


def comparison_operator_rank(state):
    """Extract the ordinal rank (0..4) of a comparison operator in a normalized ``cmp:`` state."""
    match = _CMP_OP_RE.search(norm_term(state))
    if not match:
        return None
    return _CMP_OP_RANKS.get(match.group(1))


def normalize_rule_terms(rule_type, raw_terms):
    """Validate and normalize ``terms`` JSON payloads for each ``KeyLogicRule.RuleType``."""
    if rule_type == KeyLogicRule.RuleType.INCOMPATIBLE_PAIR:
        if not isinstance(raw_terms, dict):
            raise ValueError("Incompatible pair rules require side_a and side_b term lists.")
        side_a = _dedup_terms(raw_terms.get("side_a", ()))
        side_b = _dedup_terms(raw_terms.get("side_b", ()))
        if not side_a or not side_b:
            raise ValueError("Provide at least one term on both Side A and Side B.")
        overlap = sorted(set(side_a) & set(side_b))
        if overlap:
            raise ValueError(f"A term cannot appear on both sides: {', '.join(overlap)}.")
        return {"side_a": side_a, "side_b": side_b}

    if rule_type == KeyLogicRule.RuleType.ORDINAL_SCALE:
        if not isinstance(raw_terms, list):
            raise ValueError("Ordered scale rules require a list of ordered tiers.")
        tiers = []
        seen = set()
        for raw_tier in raw_terms:
            if isinstance(raw_tier, str):
                tier_items = _dedup_terms(raw_tier.split(","))
            elif isinstance(raw_tier, (list, tuple)):
                tier_items = _dedup_terms(raw_tier)
            else:
                continue
            tier_clean = []
            for item in tier_items:
                if item not in seen:
                    seen.add(item)
                    tier_clean.append(item)
            if tier_clean:
                tiers.append(tier_clean)
        if len(tiers) < 2:
            raise ValueError("Provide at least two ordered tiers (one tier per line).")
        return tiers

    if rule_type == KeyLogicRule.RuleType.SYNONYM_GROUP:
        if not isinstance(raw_terms, list):
            raise ValueError("Synonym group rules require a list of terms.")
        items = _dedup_terms(raw_terms)
        if len(items) < 2:
            raise ValueError("Provide at least two synonymous terms.")
        return items

    if rule_type == KeyLogicRule.RuleType.BLOCKED_TERM:
        if raw_terms is None:
            return []
        if not isinstance(raw_terms, list):
            raise ValueError("Blocked term rules require a list of terms (or empty to block matching characters).")
        return _dedup_terms(raw_terms)

    raise ValueError(f"Unsupported rule type: {rule_type}")


def _dedup_terms(raw_iter):
    seen = set()
    out = []
    for item in (raw_iter or ()):
        term = norm_term(item)
        if term and term not in seen:
            seen.add(term)
            out.append(term)
    return out


# Comprehensive built-in entomological logic catalog (generic morphology terms only).
DEFAULT_KEY_LOGIC_RULES = (
    # --- Ordered scales (13) ---
    {
        "slug": "ordinal-density-spacing",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Density and spacing scale",
        "character_pattern": "*density*, *spacing*",
        "terms": [
            ["absent"],
            ["sparse", "widely separated"],
            ["moderate"],
            ["dense", "close"],
            ["abundant", "contiguous"],
        ],
        "note": "Keeps density and spacing leads contiguous from absent or sparse through dense or abundant.",
    },
    {
        "slug": "ordinal-quantity",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Quantity scale",
        "character_pattern": "*quantity*",
        "terms": [
            ["absent"],
            ["single"],
            ["few"],
            ["several"],
            ["many", "numerous"],
            ["abundant"],
        ],
        "note": "Keeps count and quantity terms in monotonic order from absent to abundant.",
    },
    {
        "slug": "ordinal-size",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Size scale",
        "character_pattern": "*size*",
        "terms": [
            ["obsolete"],
            ["minute"],
            ["reduced"],
            ["fine", "small", "low"],
            ["moderate", "medium"],
            ["coarse", "large", "high"],
            ["robust", "strong"],
        ],
        "note": "Prevents pairing small or minute states with large or robust states across moderate.",
    },
    {
        "slug": "ordinal-depth",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Depth scale",
        "character_pattern": "*depth*",
        "terms": [
            ["obsolete"],
            ["shallow"],
            ["moderate"],
            ["deep"],
        ],
        "note": "Orders impression and groove depths from obsolete and shallow to deep.",
    },
    {
        "slug": "ordinal-length",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Length scale",
        "character_pattern": "*length*",
        "terms": [
            ["short", "shortened"],
            ["medium", "moderate"],
            ["long", "elongate", "extended"],
        ],
        "note": "Orders relative length states from short through medium to long.",
    },
    {
        "slug": "ordinal-width",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Width scale",
        "character_pattern": "*width*",
        "terms": [
            ["narrow", "constricted"],
            ["moderate"],
            ["broad", "wide", "broadening", "widening"],
        ],
        "note": "Orders relative width states from narrow through moderate to broad.",
    },
    {
        "slug": "ordinal-thickness",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Thickness scale",
        "character_pattern": "*thickness*",
        "terms": [
            ["flattened", "thin"],
            ["moderate"],
            ["thick", "stout"],
        ],
        "note": "Orders thickness states from thin or flattened through moderate to thick.",
    },
    {
        "slug": "ordinal-curvature",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Curvature scale",
        "character_pattern": "*curvature*",
        "terms": [
            ["concave", "planoconcave"],
            ["flat", "straight"],
            ["planoconvex"],
            ["arched", "arcuate", "curved", "convex"],
        ],
        "note": "Allows concave or flat versus convex, while blocking concave or convex versus flat.",
    },
    {
        "slug": "ordinal-slope",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Slope scale",
        "character_pattern": "*slope*",
        "terms": [
            ["horizontal", "flat"],
            ["gradual"],
            ["sloping", "ascending", "moderate"],
            ["steep", "abrupt"],
            ["vertical"],
        ],
        "note": "Orders declivity and surface slope from horizontal and gradual to steep and vertical.",
    },
    {
        "slug": "ordinal-relief",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Relief scale",
        "character_pattern": "*relief*",
        "terms": [
            ["excavated", "sulcate", "grooved"],
            ["impressed", "depressed", "shallow"],
            ["flat"],
            ["low", "weak"],
            ["raised", "elevated", "carinate", "prominent", "high"],
        ],
        "note": "Orders surface relief from excavated and impressed through flat to raised and carinate.",
    },
    {
        "slug": "ordinal-visibility",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Visibility scale",
        "character_pattern": "*visibility*",
        "terms": [
            ["concealed", "covered", "obscured"],
            ["indistinct"],
            ["indicated"],
            ["visible"],
            ["conspicuous"],
        ],
        "note": "Orders structure visibility from concealed and indistinct to visible and conspicuous.",
    },
    {
        "slug": "ordinal-development",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Development scale",
        "character_pattern": "*development*",
        "terms": [
            ["absent"],
            ["reduced"],
            ["moderate"],
            ["well developed"],
        ],
        "note": "Orders structural development from absent and reduced to well developed.",
    },
    {
        "slug": "ordinal-colour-lightness",
        "rule_type": KeyLogicRule.RuleType.ORDINAL_SCALE,
        "title": "Colour lightness scale",
        "character_pattern": "*colour*, *color*",
        "terms": [
            ["white", "pale", "light", "yellow"],
            ["orange", "reddish brown", "red"],
            ["brown"],
            ["dark", "black"],
        ],
        "note": "Orders body and vestiture colours cleanly from pale or yellow to dark or black.",
    },
    # --- Incompatible opposite pairs (33) ---
    {
        "slug": "incompat-sparse-dense",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Sparse versus dense or abundant",
        "character_pattern": "*",
        "terms": {
            "side_a": ["absent", "sparse", "widely separated"],
            "side_b": ["dense", "abundant", "contiguous"],
        },
        "note": "Prevents sparse or absent states from sharing a lead with dense or abundant states.",
    },
    {
        "slug": "incompat-presence",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Absent versus present",
        "character_pattern": "*",
        "terms": {
            "side_a": ["absent", "lacking", "none"],
            "side_b": ["present", "reduced", "well developed"],
        },
        "note": "Prevents absence from sharing a lead with explicit presence.",
    },
    {
        "slug": "incompat-armature",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Unarmed versus armed or dentate",
        "character_pattern": "*",
        "terms": {
            "side_a": ["unarmed"],
            "side_b": [
                "armed", "dentate", "denticulate", "mucronate", "spinose", "tuberculate",
                "horn", "horned", "sharp", "process", "projection", "protuberance", "hook",
                "flange", "projecting", "protruding", "extension",
            ],
        },
        "note": "Keeps unarmed cleanly separated from spines, teeth, tubercles, and projections.",
    },
    {
        "slug": "incompat-vestiture",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Glabrous versus setose or scaly",
        "character_pattern": "*",
        "terms": {
            "side_a": ["glabrous"],
            "side_b": [
                "pubescent", "setose", "scaly", "squamose", "ciliate", "pilose",
                "hirsute", "hispid", "villose", "tomentose",
            ],
        },
        "note": "Keeps hairless (glabrous) states separate from hairy or scaly vestiture states.",
    },
    {
        "slug": "incompat-lustre",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Dull or opaque versus shining",
        "character_pattern": "*",
        "terms": {
            "side_a": ["dull", "matte", "opaque", "subopaque"],
            "side_b": ["shining", "shiny", "polished", "glossy", "lustrous"],
        },
        "note": "Keeps matte or opaque surfaces separate from shining or polished surfaces.",
    },
    {
        "slug": "incompat-smooth-rough",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Smooth versus rough or sculptured",
        "character_pattern": "*",
        "terms": {
            "side_a": ["smooth"],
            "side_b": [
                "asperate", "rugose", "granulate", "scabrous", "coarse",
                "tuberculate", "verrucose", "variolose", "punctate",
            ],
        },
        "note": "Keeps smooth surfaces separate from rough, granulate, rugose, or punctate states.",
    },
    {
        "slug": "incompat-fine-coarse",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Fine or small versus coarse or large",
        "character_pattern": "*",
        "terms": {
            "side_a": ["fine", "minute", "small"],
            "side_b": ["coarse", "large", "robust"],
        },
        "note": "Prevents small or fine structures from sharing a lead with large or coarse structures.",
    },
    {
        "slug": "incompat-soft-hard",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Soft or membranous versus sclerotized",
        "character_pattern": "*",
        "terms": {
            "side_a": ["soft", "membranous", "spongy"],
            "side_b": ["hard", "solid", "corneous", "sclerotized", "sclerotised", "chitinized"],
        },
        "note": "Keeps soft or membranous states separate from hardened sclerotized states.",
    },
    {
        "slug": "incompat-concave-convex",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Concave versus convex",
        "character_pattern": "*",
        "terms": {
            "side_a": ["concave", "planoconcave", "excavated"],
            "side_b": ["convex", "planoconvex", "inflated", "humped", "gibbous"],
        },
        "note": "Prevents concave or excavated states from sharing a lead with convex or inflated states.",
    },
    {
        "slug": "incompat-impressed-elevated",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Impressed versus elevated or carinate",
        "character_pattern": "*",
        "terms": {
            "side_a": ["impressed", "depressed", "excavated", "sulcate", "grooved"],
            "side_b": ["elevated", "raised", "carinate", "prominent", "high"],
        },
        "note": "Prevents sunken or grooved states from sharing a lead with raised or carinate states.",
    },
    {
        "slug": "incompat-acute-obtuse",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Acute or pointed versus obtuse or rounded",
        "character_pattern": "*",
        "terms": {
            "side_a": ["acute", "acuminate", "sharp", "sharpened", "pointed"],
            "side_b": ["obtuse", "blunt", "blunted", "truncate", "round", "rounded"],
        },
        "note": "Prevents sharp or pointed apices from sharing a lead with blunt, truncate, or rounded ones.",
    },
    {
        "slug": "incompat-narrow-broad",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Narrow versus broad or wide",
        "character_pattern": "*",
        "terms": {
            "side_a": ["narrow", "constricted", "slender"],
            "side_b": ["broad", "wide", "inflated", "flared", "stout"],
        },
        "note": "Prevents narrow or slender shapes from sharing a lead with broad or wide shapes.",
    },
    {
        "slug": "incompat-short-long",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Short versus long or elongate",
        "character_pattern": "*",
        "terms": {
            "side_a": ["short", "shortened"],
            "side_b": ["long", "elongate", "extended"],
        },
        "note": "Prevents short states from sharing a lead with long or elongate states.",
    },
    {
        "slug": "incompat-thin-thick",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Thin or flattened versus thick or stout",
        "character_pattern": "*",
        "terms": {
            "side_a": ["thin", "flattened"],
            "side_b": ["thick", "stout"],
        },
        "note": "Prevents thin or flattened states from sharing a lead with thick or stout states.",
    },
    {
        "slug": "incompat-shallow-deep",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Shallow versus deep",
        "character_pattern": "*",
        "terms": {
            "side_a": ["shallow"],
            "side_b": ["deep"],
        },
        "note": "Prevents shallow and deep from appearing in the same lead.",
    },
    {
        "slug": "incompat-gradual-steep",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Gradual or horizontal versus steep or vertical",
        "character_pattern": "*",
        "terms": {
            "side_a": ["gradual", "horizontal", "flat"],
            "side_b": ["steep", "abrupt", "vertical"],
        },
        "note": "Prevents gradual or flat slopes from sharing a lead with steep or vertical slopes.",
    },
    {
        "slug": "incompat-erect-recumbent",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Erect versus recumbent or appressed",
        "character_pattern": "*",
        "terms": {
            "side_a": ["erect", "vertical", "perpendicular"],
            "side_b": ["recumbent", "appressed", "horizontal", "reclinate"],
        },
        "note": "Prevents upright setae from sharing a lead with flat-lying or appressed setae.",
    },
    {
        "slug": "incompat-convergent-divergent",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Convergent versus divergent",
        "character_pattern": "*",
        "terms": {
            "side_a": ["convergent", "converging"],
            "side_b": ["divergent", "diverging"],
        },
        "note": "Prevents opposite convergence directions from sharing a lead.",
    },
    {
        "slug": "incompat-anterior-posterior",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Anterior versus posterior",
        "character_pattern": "*",
        "terms": {
            "side_a": ["anterior", "anteriorly directed", "forward"],
            "side_b": ["posterior", "posteriorly directed", "backward"],
        },
        "note": "Prevents anterior and posterior positions or directions from sharing a lead.",
    },
    {
        "slug": "incompat-procurved-recurved",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Procurved versus recurved",
        "character_pattern": "*",
        "terms": {
            "side_a": ["procurved"],
            "side_b": ["recurved"],
        },
        "note": "Prevents procurved and recurved sutures or margins from sharing a lead.",
    },
    {
        "slug": "incompat-dorsal-ventral",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Dorsal versus ventral",
        "character_pattern": "*",
        "terms": {
            "side_a": ["dorsal", "dorsad", "dorsally directed", "upper"],
            "side_b": ["ventral", "ventrally directed", "lower"],
        },
        "note": "Prevents dorsal and ventral directions or positions from sharing a lead.",
    },
    {
        "slug": "incompat-apical-basal",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Apical versus basal",
        "character_pattern": "*",
        "terms": {
            "side_a": ["apical", "subapical"],
            "side_b": ["basal"],
        },
        "note": "Prevents apical and basal locations from sharing a lead.",
    },
    {
        "slug": "incompat-longitudinal-transverse",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Longitudinal versus transverse",
        "character_pattern": "*",
        "terms": {
            "side_a": ["longitudinal"],
            "side_b": ["transverse"],
        },
        "note": "Prevents orthogonal orientations from sharing a lead.",
    },
    {
        "slug": "incompat-median-lateral",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Median versus lateral or marginal",
        "character_pattern": "*",
        "terms": {
            "side_a": ["median"],
            "side_b": ["lateral", "marginal"],
        },
        "note": "Prevents midline states from sharing a lead with lateral or marginal states.",
    },
    {
        "slug": "incompat-seriate-confused",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Seriate or in rows versus confused or irregular",
        "character_pattern": "*",
        "terms": {
            "side_a": ["seriate", "rows", "uniseriate", "regular"],
            "side_b": ["confused", "irregular", "scattered"],
        },
        "note": "Prevents regular row arrangements from sharing a lead with confused or scattered arrangements.",
    },
    {
        "slug": "incompat-continuous-interrupted",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Continuous versus interrupted",
        "character_pattern": "*",
        "terms": {
            "side_a": ["continuous"],
            "side_b": ["interrupted"],
        },
        "note": "Prevents continuous and interrupted states from sharing a lead.",
    },
    {
        "slug": "incompat-grouped-distributed",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Grouped or clustered versus scattered",
        "character_pattern": "*",
        "terms": {
            "side_a": ["grouped", "clustered"],
            "side_b": ["distributed", "scattered"],
        },
        "note": "Prevents clustered distributions from sharing a lead with scattered distributions.",
    },
    {
        "slug": "incompat-free-fused",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Free versus fused or contiguous",
        "character_pattern": "*",
        "terms": {
            "side_a": ["free"],
            "side_b": ["fused", "adnate", "contiguous"],
        },
        "note": "Prevents free structures from sharing a lead with fused or adnate structures.",
    },
    {
        "slug": "incompat-entire-divided",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Entire or simple versus divided or serrate",
        "character_pattern": "*",
        "terms": {
            "side_a": ["entire", "undivided", "simple"],
            "side_b": [
                "divided", "bifid", "trifid", "cleft", "emarginate",
                "segmented", "serrate", "crenulate", "dentate",
            ],
        },
        "note": "Prevents undivided or simple margins and structures from sharing a lead with divided ones.",
    },
    {
        "slug": "incompat-symmetrical-asymmetrical",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Symmetrical or equal versus asymmetrical or unequal",
        "character_pattern": "*",
        "terms": {
            "side_a": ["symmetrical", "equal", "subequal", "regular"],
            "side_b": ["asymmetrical", "unequal", "irregular"],
        },
        "note": "Prevents symmetrical or equal states from sharing a lead with asymmetrical or unequal ones.",
    },
    {
        "slug": "incompat-dark-pale",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Black or dark versus pale or yellow",
        "character_pattern": "*",
        "terms": {
            "side_a": ["black", "dark"],
            "side_b": ["white", "pale", "light", "yellow"],
        },
        "note": "Prevents opposite colour extremes from sharing a lead.",
    },
    {
        "slug": "incompat-concealed-visible",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Concealed versus visible or conspicuous",
        "character_pattern": "*",
        "terms": {
            "side_a": ["concealed", "covered", "obscured"],
            "side_b": ["visible", "conspicuous"],
        },
        "note": "Prevents hidden structures from sharing a lead with visible structures.",
    },
    {
        "slug": "incompat-single-many",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Single or few versus many or abundant",
        "character_pattern": "*",
        "terms": {
            "side_a": ["single", "few"],
            "side_b": ["many", "numerous", "abundant"],
        },
        "note": "Prevents low counts from sharing a lead with high counts.",
    },
    {
        "slug": "incompat-weak-strong",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Weak or obsolete versus strong or prominent",
        "character_pattern": "*",
        "terms": {
            "side_a": ["weak", "obsolete", "faint", "feebly developed"],
            "side_b": ["strong", "prominent", "robust", "well developed"],
        },
        "note": "Prevents weak or faint structures from sharing a lead with strong, robust, or prominent structures.",
    },
    {
        "slug": "incompat-obsolete-distinct",
        "rule_type": KeyLogicRule.RuleType.INCOMPATIBLE_PAIR,
        "title": "Obsolete or indistinct versus distinct or conspicuous",
        "character_pattern": "*",
        "terms": {
            "side_a": ["obsolete", "indistinct", "faint", "absent"],
            "side_b": ["distinct", "conspicuous", "prominent", "well developed"],
        },
        "note": "Prevents obsolete or indistinct features from sharing a lead with distinct or conspicuous features.",
    },
    # --- Synonym groups (23) ---
    {
        "slug": "syn-seriate-rows",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Seriate and rows",
        "character_pattern": "*",
        "terms": ["seriate", "rows", "uniseriate"],
        "note": "Keeps row-arranged terms on the same side of a couplet.",
    },
    {
        "slug": "syn-raised-elevated",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Raised and elevated",
        "character_pattern": "*",
        "terms": ["raised", "elevated", "elevation"],
        "note": "Prevents splitting raised against elevated or elevation.",
    },
    {
        "slug": "syn-dull-opaque",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Dull, matte, and opaque",
        "character_pattern": "*",
        "terms": ["dull", "matte", "opaque"],
        "note": "Prevents splitting dull against matte or opaque.",
    },
    {
        "slug": "syn-shining-glossy",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Shining, polished, and glossy",
        "character_pattern": "*",
        "terms": ["shining", "shiny", "polished", "glossy", "lustrous"],
        "note": "Prevents splitting synonymous lustrous surface terms across opposite leads.",
    },
    {
        "slug": "syn-broad-wide",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Broad and wide",
        "character_pattern": "*",
        "terms": ["broad", "wide"],
        "note": "Prevents splitting broad against wide.",
    },
    {
        "slug": "syn-round-rounded",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Round and rounded",
        "character_pattern": "*",
        "terms": ["round", "rounded"],
        "note": "Prevents splitting round against rounded.",
    },
    {
        "slug": "syn-blunt-blunted",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Blunt and blunted",
        "character_pattern": "*",
        "terms": ["blunt", "blunted"],
        "note": "Prevents splitting blunt against blunted.",
    },
    {
        "slug": "syn-grooved-sulcate",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Grooved, sulcate, and furrowed",
        "character_pattern": "*",
        "terms": ["grooved", "sulcate", "channeled", "furrowed"],
        "note": "Prevents splitting synonymous channel or groove terms across opposite leads.",
    },
    {
        "slug": "syn-convergent",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Convergent and converging",
        "character_pattern": "*",
        "terms": ["convergent", "converging"],
        "note": "Prevents splitting inflectional variants of convergent.",
    },
    {
        "slug": "syn-divergent",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Divergent and diverging",
        "character_pattern": "*",
        "terms": ["divergent", "diverging"],
        "note": "Prevents splitting inflectional variants of divergent.",
    },
    {
        "slug": "syn-sclerotized",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Sclerotized spelling variants",
        "character_pattern": "*",
        "terms": ["sclerotised", "sclerotized"],
        "note": "Prevents splitting British and American spelling variants.",
    },
    {
        "slug": "syn-steep-abrupt",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Steep and abrupt",
        "character_pattern": "*",
        "terms": ["steep", "abrupt"],
        "note": "Prevents splitting steep against abrupt.",
    },
    {
        "slug": "syn-vertical-perpendicular",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Vertical and perpendicular",
        "character_pattern": "*",
        "terms": ["vertical", "perpendicular"],
        "note": "Prevents splitting vertical against perpendicular.",
    },
    {
        "slug": "syn-concealed-covered",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Concealed, covered, and obscured",
        "character_pattern": "*",
        "terms": ["concealed", "covered", "obscured"],
        "note": "Prevents splitting hidden structure synonyms.",
    },
    {
        "slug": "syn-projecting-protruding",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Projecting and protruding",
        "character_pattern": "*",
        "terms": ["projecting", "projected", "protruding", "protuberant"],
        "note": "Prevents splitting projecting and protruding variants.",
    },
    {
        "slug": "syn-acuminate-pointed",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Acuminate, pointed, and sharpened",
        "character_pattern": "*",
        "terms": ["acuminate", "pointed", "sharpened"],
        "note": "Prevents splitting pointed apex synonyms.",
    },
    {
        "slug": "syn-scaly-squamose",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Scaly and squamose",
        "character_pattern": "*",
        "terms": ["scaly", "squamose"],
        "note": "Prevents splitting scaly against squamose.",
    },
    {
        "slug": "syn-impressed-depressed",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Impressed and depressed",
        "character_pattern": "*",
        "terms": ["impressed", "depressed"],
        "note": "Prevents splitting impressed against depressed.",
    },
    {
        "slug": "syn-moderate-medium",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Moderate and medium",
        "character_pattern": "*",
        "terms": ["moderate", "medium"],
        "note": "Prevents splitting moderate against medium.",
    },
    {
        "slug": "syn-many-numerous",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Many and numerous",
        "character_pattern": "*",
        "terms": ["many", "numerous"],
        "note": "Prevents splitting many against numerous.",
    },
    {
        "slug": "syn-size-small-fine",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Small and fine (size)",
        "character_pattern": "*size*",
        "terms": ["small", "fine"],
        "note": "Keeps small and fine together on size characters.",
    },
    {
        "slug": "syn-size-large-coarse",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Large and coarse (size)",
        "character_pattern": "*size*",
        "terms": ["large", "coarse"],
        "note": "Keeps large and coarse together on size characters.",
    },
    {
        "slug": "syn-colour-pale-light",
        "rule_type": KeyLogicRule.RuleType.SYNONYM_GROUP,
        "title": "Pale and light (colour)",
        "character_pattern": "*colour*, *color*",
        "terms": ["pale", "light"],
        "note": "Keeps pale and light together on colour characters.",
    },
    # --- Blocked unusable states (1) ---
    {
        "slug": "blocked-ambiguous-states",
        "rule_type": KeyLogicRule.RuleType.BLOCKED_TERM,
        "title": "Ambiguous or unusable states",
        "character_pattern": "*",
        "terms": [
            "variable",
            "intermediate",
            "other",
            "unknown",
            "uncertain",
            "unspecified",
            "poorly formed",
            "unmodified",
        ],
        "note": "Excludes vague, placeholder, or non-diagnostic state labels from key splits and filters.",
    },
)


@dataclass(frozen=True)
class _CompiledRuleEntry:
    rule_type: str
    title: str
    patterns: tuple
    side_a: frozenset = frozenset()
    side_b: frozenset = frozenset()
    rank_map: tuple = ()  # tuple[(term, rank), ...] for pickle-friendly immutability
    n_tiers: int = 0
    terms_set: frozenset = frozenset()


@dataclass
class _CharRuleSet:
    char_blocked: bool
    blocked_states: frozenset
    incompatible_pairs: tuple  # tuple[(title, side_a_frozenset, side_b_frozenset), ...]
    ordinal_scales: tuple  # tuple[(title, dict[term, rank], n_tiers), ...]
    synonym_groups: tuple  # tuple[(title, frozenset[term]), ...]
    is_comparison: bool


@dataclass
class CompiledKeyRules:
    """Immutable compiled ruleset cached in L1 RAM and Django cache under ``taxonomy_key:ver``."""

    entries: tuple = ()
    rule_count: int = 0
    _char_cache: dict = field(default_factory=dict, repr=False, compare=False)

    def __getstate__(self):
        return {"entries": self.entries, "rule_count": self.rule_count}

    def __setstate__(self, state):
        self.entries = state.get("entries", ())
        self.rule_count = state.get("rule_count", len(self.entries))
        self._char_cache = {}

    def for_character(self, char_id="", aspect="", group=""):
        key = (char_id or "", aspect or "", group or "")
        cached = self._char_cache.get(key)
        if cached is not None:
            return cached

        char_blocked = False
        blocked_states = set()
        incompat = []
        ordinals = []
        synonyms = []

        for entry in self.entries:
            if not pattern_matches(entry.patterns, char_id=char_id, aspect=aspect, group=group):
                continue
            rtype = entry.rule_type
            if rtype == KeyLogicRule.RuleType.BLOCKED_TERM:
                if entry.terms_set:
                    blocked_states.update(entry.terms_set)
                elif not is_catchall_pattern(entry.patterns):
                    char_blocked = True
            elif rtype == KeyLogicRule.RuleType.INCOMPATIBLE_PAIR:
                if entry.side_a and entry.side_b:
                    incompat.append((entry.title, entry.side_a, entry.side_b))
            elif rtype == KeyLogicRule.RuleType.ORDINAL_SCALE:
                if entry.rank_map and entry.n_tiers >= 2:
                    ordinals.append((entry.title, dict(entry.rank_map), entry.n_tiers))
            elif rtype == KeyLogicRule.RuleType.SYNONYM_GROUP:
                if len(entry.terms_set) >= 2:
                    synonyms.append((entry.title, entry.terms_set))

        result = _CharRuleSet(
            char_blocked=char_blocked,
            blocked_states=frozenset(blocked_states),
            incompatible_pairs=tuple(incompat),
            ordinal_scales=tuple(ordinals),
            synonym_groups=tuple(synonyms),
            is_comparison=str(char_id or "").startswith("cmp:"),
        )
        if len(self._char_cache) < 2048:
            self._char_cache[key] = result
        return result

    def is_character_blocked(self, char_id="", aspect="", group=""):
        return self.for_character(char_id, aspect, group).char_blocked

    def is_state_blocked(self, char_id="", aspect="", group="", state=""):
        st = norm_term(state)
        if not st:
            return False
        return st in self.for_character(char_id, aspect, group).blocked_states

    def _check_single_lead(self, cset, states):
        """Return list of violations inside a single lead's positive state list."""
        st_set = {norm_term(s) for s in (states or ()) if norm_term(s)}
        if not st_set:
            return []
        violations = []

        blocked_hits = st_set & cset.blocked_states
        if blocked_hits:
            violations.append(f"Blocked state in lead: {', '.join(sorted(blocked_hits))}")

        for title, side_a, side_b in cset.incompatible_pairs:
            hit_a = st_set & side_a
            hit_b = st_set & side_b
            if hit_a and hit_b:
                violations.append(
                    f"Incompatible terms ({title}): {', '.join(sorted(hit_a))} with {', '.join(sorted(hit_b))}"
                )

        for title, rank_map, n_tiers in cset.ordinal_scales:
            if n_tiers >= 3:
                ranks = {rank_map[s] for s in st_set if s in rank_map}
                if 0 in ranks and (n_tiers - 1) in ranks and not any(0 < r < n_tiers - 1 for r in ranks):
                    violations.append(f"Extreme tiers paired without middle ({title})")

        if cset.is_comparison:
            cmp_ranks = {r for s in st_set for r in (comparison_operator_rank(s),) if r is not None}
            has_lt = any(r <= 1 for r in cmp_ranks)
            has_gt = any(r >= 3 for r in cmp_ranks)
            if has_lt and has_gt and 2 not in cmp_ranks:
                violations.append("Opposite comparison directions (< and >) paired without equality (=)")

        return violations

    def lead_is_consistent(self, char_id, aspect, group, states):
        """Return True if ``states`` can legally appear together in one lead."""
        cset = self.for_character(char_id, aspect, group)
        if cset.char_blocked:
            return False
        return not self._check_single_lead(cset, states)

    def validate_split(
        self,
        char_id,
        aspect,
        group,
        a_states,
        b_states,
        a_excl=(),
        b_excl=(),
        a_label="",
        b_label="",
    ):
        """
        Validate a candidate binary split against all active rules.
        Returns a list of violation descriptions (empty list means valid).
        """
        cset = self.for_character(char_id, aspect, group)
        if cset.char_blocked:
            return ["Character is blocked by an active rule."]

        violations = []
        a_set = {norm_term(s) for s in (a_states or ()) if norm_term(s)}
        b_set = {norm_term(s) for s in (b_states or ()) if norm_term(s)}
        excl_set = {norm_term(s) for s in (*(a_excl or ()), *(b_excl or ())) if norm_term(s)}

        blocked_excl = excl_set & cset.blocked_states
        if blocked_excl:
            violations.append(f"Blocked state in exclusion: {', '.join(sorted(blocked_excl))}")

        violations.extend(self._check_single_lead(cset, a_set))
        violations.extend(self._check_single_lead(cset, b_set))

        # Ordinal scale contiguity across Lead A and Lead B
        for title, rank_map, _n_tiers in cset.ordinal_scales:
            ranks_a = {rank_map[s] for s in a_set if s in rank_map}
            ranks_b = {rank_map[s] for s in b_set if s in rank_map}
            if ranks_a and ranks_b:
                if not (max(ranks_a) < min(ranks_b) or max(ranks_b) < min(ranks_a)):
                    violations.append(f"Non-contiguous ordered scale split ({title})")

        # Built-in comparison operator contiguity on cmp:* characters
        if cset.is_comparison:
            cmp_a = {r for s in a_set for r in (comparison_operator_rank(s),) if r is not None}
            cmp_b = {r for s in b_set for r in (comparison_operator_rank(s),) if r is not None}
            if cmp_a and cmp_b:
                if not (max(cmp_a) < min(cmp_b) or max(cmp_b) < min(cmp_a)):
                    violations.append("Non-contiguous comparison operator split")

        # Synonym groups must never be split across Lead A vs Lead B
        for title, members in cset.synonym_groups:
            hit_a = a_set & members
            hit_b = b_set & members
            if hit_a and hit_b:
                violations.append(
                    f"Synonyms split across leads ({title}): "
                    f"{', '.join(sorted(hit_a))} versus {', '.join(sorted(hit_b))}"
                )

        from . import knowledge_key_builder as builder

        if builder.lead_has_negation_tautology(a_label, a_states, a_excl):
            violations.append("Lead A combines a state with its own negation.")
        if builder.lead_has_negation_tautology(b_label, b_states, b_excl):
            violations.append("Lead B combines a state with its own negation.")

        return violations

    def candidate_ordinal_cuts(self, char_id, aspect, group, active_states):
        """
        Generate valid contiguous ``(a_states, b_states)`` bipartitions for any character
        matching an ordinal scale or ``cmp:`` comparison operator ordering.
        """
        ordered = [norm_term(s) for s in (active_states or ()) if norm_term(s)]
        if len(ordered) < 2:
            return []
        cset = self.for_character(char_id, aspect, group)
        if cset.char_blocked:
            return []

        scales_to_try = []
        for _title, rank_map, _n_tiers in cset.ordinal_scales:
            scales_to_try.append(rank_map)
        if cset.is_comparison:
            cmp_map = {}
            for st in ordered:
                rank = comparison_operator_rank(st)
                if rank is not None:
                    cmp_map[st] = rank
            if cmp_map:
                scales_to_try.append(cmp_map)

        cuts = []
        seen = set()
        for rank_map in scales_to_try:
            by_rank = defaultdict(list)
            unranked = []
            for st in ordered:
                r = rank_map.get(st)
                if r is None:
                    unranked.append(st)
                else:
                    by_rank[r].append(st)
            present_ranks = sorted(by_rank.keys())
            if len(present_ranks) < 2:
                continue
            for cut_idx in range(1, len(present_ranks)):
                low = tuple(st for r in present_ranks[:cut_idx] for st in by_rank[r])
                high = tuple(st for r in present_ranks[cut_idx:] for st in by_rank[r])
                if not unranked:
                    pairs = ((low, high),)
                else:
                    unr_t = tuple(unranked)
                    pairs = ((low + unr_t, high), (low, high + unr_t))
                for left_s, right_s in pairs:
                    sig = (frozenset(left_s), frozenset(right_s))
                    rev = (frozenset(right_s), frozenset(left_s))
                    if sig in seen or rev in seen:
                        continue
                    seen.add(sig)
                    cuts.append((left_s, right_s))
        return cuts

    def synonym_clusters(self, char_id, aspect, group, ordered_states):
        """
        Group ``ordered_states`` into indivisible synonym clusters preserving highest-frequency order,
        so greedy partitioning and 1-vs-rest splits never break apart synonym groups.
        """
        ordered = [s for s in (ordered_states or ()) if s]
        if not ordered:
            return []
        cset = self.for_character(char_id, aspect, group)
        if not cset.synonym_groups:
            return [(st,) for st in ordered]

        parent = {st: st for st in ordered}

        def _find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(x, y):
            rx, ry = _find(x), _find(y)
            if rx != ry:
                parent[ry] = rx

        ordered_set = set(ordered)
        for _title, members in cset.synonym_groups:
            hits = [st for st in ordered if norm_term(st) in members and st in ordered_set]
            for other in hits[1:]:
                _union(hits[0], other)

        grouped = defaultdict(list)
        root_order = []
        for st in ordered:
            root = _find(st)
            if root not in grouped:
                root_order.append(root)
            grouped[root].append(st)
        return [tuple(grouped[r]) for r in root_order]


EMPTY_RULES = CompiledKeyRules()


def compile_rules_from_rows(rows):
    """Build a ``CompiledKeyRules`` instance from iterable rule dicts or ORM objects."""
    entries = []
    for row in rows:
        if isinstance(row, dict):
            rtype = row.get("rule_type", "")
            title = str(row.get("title") or "").strip()
            pattern = row.get("character_pattern", "*")
            raw_terms = row.get("terms")
        else:
            rtype = getattr(row, "rule_type", "")
            title = str(getattr(row, "title", "") or "").strip()
            pattern = getattr(row, "character_pattern", "*")
            raw_terms = getattr(row, "terms", None)

        patterns = split_patterns(pattern)
        if rtype == KeyLogicRule.RuleType.INCOMPATIBLE_PAIR and isinstance(raw_terms, dict):
            side_a = frozenset(_dedup_terms(raw_terms.get("side_a", ())))
            side_b = frozenset(_dedup_terms(raw_terms.get("side_b", ())))
            if side_a and side_b:
                entries.append(
                    _CompiledRuleEntry(
                        rule_type=rtype,
                        title=title,
                        patterns=patterns,
                        side_a=side_a,
                        side_b=side_b,
                    )
                )
        elif rtype == KeyLogicRule.RuleType.ORDINAL_SCALE and isinstance(raw_terms, list):
            rank_pairs = []
            seen_terms = set()
            tier_idx = 0
            for tier in raw_terms:
                tier_items = _dedup_terms(tier if isinstance(tier, (list, tuple)) else [tier])
                added = False
                for term in tier_items:
                    if term not in seen_terms:
                        seen_terms.add(term)
                        rank_pairs.append((term, tier_idx))
                        added = True
                if added:
                    tier_idx += 1
            if tier_idx >= 2:
                entries.append(
                    _CompiledRuleEntry(
                        rule_type=rtype,
                        title=title,
                        patterns=patterns,
                        rank_map=tuple(rank_pairs),
                        n_tiers=tier_idx,
                    )
                )
        elif rtype == KeyLogicRule.RuleType.SYNONYM_GROUP and isinstance(raw_terms, list):
            members = frozenset(_dedup_terms(raw_terms))
            if len(members) >= 2:
                entries.append(
                    _CompiledRuleEntry(
                        rule_type=rtype,
                        title=title,
                        patterns=patterns,
                        terms_set=members,
                    )
                )
        elif rtype == KeyLogicRule.RuleType.BLOCKED_TERM:
            blocked = frozenset(_dedup_terms(raw_terms if isinstance(raw_terms, list) else ()))
            if blocked or not is_catchall_pattern(patterns):
                entries.append(
                    _CompiledRuleEntry(
                        rule_type=rtype,
                        title=title,
                        patterns=patterns,
                        terms_set=blocked,
                    )
                )

    return CompiledKeyRules(entries=tuple(entries), rule_count=len(entries))


def clear_compiled_rules_cache():
    """Drop the process-local compiled rules cache."""
    global _LOCAL_RULES_VERSION, _LOCAL_RULES_VALUE
    with _RULES_LOCK:
        _LOCAL_RULES_VERSION = None
        _LOCAL_RULES_VALUE = None


def get_compiled_rules(ver=None):
    """
    Return the active ``CompiledKeyRules`` cached in L1 RAM and Django cache under ``taxonomy_key:ver``.
    Takes 0 DB queries on warm cache hits.
    """
    global _LOCAL_RULES_VERSION, _LOCAL_RULES_VALUE
    from . import knowledge_key_builder as builder

    ver = str(ver or builder.get_key_version())
    with _RULES_LOCK:
        if _LOCAL_RULES_VERSION == ver and _LOCAL_RULES_VALUE is not None:
            return _LOCAL_RULES_VALUE

    cache_key = f"taxonomy_key:logic_rules:{ver}"
    try:
        remote = cache.get(cache_key)
    except Exception:
        remote = None
    if isinstance(remote, CompiledKeyRules):
        with _RULES_LOCK:
            _LOCAL_RULES_VERSION = ver
            _LOCAL_RULES_VALUE = remote
        return remote

    rows = list(
        KeyLogicRule.objects.filter(active=True)
        .order_by("rule_type", "id")
        .values("rule_type", "title", "character_pattern", "terms")
    )
    compiled = compile_rules_from_rows(rows)
    try:
        cache.set(cache_key, compiled, builder.CACHE_TTL_SECONDS)
    except Exception:
        pass
    with _RULES_LOCK:
        _LOCAL_RULES_VERSION = ver
        _LOCAL_RULES_VALUE = compiled
    return compiled


def ensure_default_key_rules(*, restore_inactive=False, updated_by=None):
    """
    Idempotently seed all built-in default rules by slug without disturbing custom rules.
    When ``restore_inactive=True``, also re-activates and restores built-in defaults that were
    edited or disabled.
    Returns ``{"created": int, "restored": int, "total_defaults": int}``.
    """
    created_count = 0
    restored_count = 0
    for spec in DEFAULT_KEY_LOGIC_RULES:
        defaults = {
            "rule_type": spec["rule_type"],
            "title": spec["title"],
            "character_pattern": spec["character_pattern"],
            "terms": spec["terms"],
            "note": spec.get("note", ""),
            "active": True,
            "is_default": True,
            "updated_by": updated_by,
        }
        obj, created = KeyLogicRule.objects.get_or_create(slug=spec["slug"], defaults=defaults)
        if created:
            created_count += 1
        elif restore_inactive:
            changed = (
                not obj.active
                or obj.rule_type != spec["rule_type"]
                or obj.title != spec["title"]
                or obj.character_pattern != spec["character_pattern"]
                or obj.terms != spec["terms"]
                or obj.note != spec.get("note", "")
                or not obj.is_default
            )
            if changed:
                obj.rule_type = spec["rule_type"]
                obj.title = spec["title"]
                obj.character_pattern = spec["character_pattern"]
                obj.terms = spec["terms"]
                obj.note = spec.get("note", "")
                obj.active = True
                obj.is_default = True
                if updated_by is not None:
                    obj.updated_by = updated_by
                obj.save()
                restored_count += 1
    return {
        "created": created_count,
        "restored": restored_count,
        "total_defaults": len(DEFAULT_KEY_LOGIC_RULES),
    }
