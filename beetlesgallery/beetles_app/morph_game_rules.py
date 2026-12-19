"""
Pure rules for the Morphology game (docs/morph_game.md): visible-anatomy filtering, aspect preferences,
part-scaled pin tolerance radii, Weiszfeld geometric-median pin consensus, and scoring.

No database imports here so every rule is fast, deterministic, and unit-testable in isolation.
"""
import math
import random
import re
from collections import namedtuple

from . import game_agreement
from .orient_game_rules import canonical_orientation, is_tilted_key, view_set

# Externally visible anatomical regions from KnowledgeFact.region (knowledge.BODY minus wings, genitalia, internal)
VISIBLE_REGIONS = ("body", "head", "antenna", "thorax", "scutellum", "elytra", "abdomen", "legs")
_VISIBLE_REGION_SET = frozenset(VISIBLE_REGIONS)

# Hidden/internal anatomy terms excluded from photo-based morphology questions
_HIDDEN_SUBSTRINGS = (
    "internal",
    "genitalia",
    "genital",
    "aedeagus",
    "aedeag",
    "spicule",
    "spiculum",
    "proventriculus",
    "proventricul",
    "mycangia",
    "mycangium",
    "spermatheca",
    "spermathec",
    "hindwing",
    "hind wing",
    "endophallus",
    "ovipositor",
    "paramere",
    "tegmen",
    "bursa copulatrix",
    "alimentary",
)
_HIDDEN_WORD_RE = re.compile(r"\b(?:wings?|gut|internal)\b", re.I)

BODY_GROUPS = [
    ("body", "Body & overall"),
    ("head", "Head, frons & antennae"),
    ("thorax", "Pronotum & thorax"),
    ("elytra", "Elytra & declivity"),
    ("legs", "Legs & abdomen"),
]

# Morphology Map excludes whole-beetle "body" traits (only localized, clickable anatomy belongs on the map).
MAP_BODY_GROUPS = [item for item in BODY_GROUPS if item[0] != "body"]

_GROUP_REGIONS = {
    "body": ("body",),
    "head": ("head", "antenna"),
    "thorax": ("thorax", "scutellum"),
    "elytra": ("elytra",),
    "legs": ("legs", "abdomen"),
}

_REGION_TO_GROUP = {region: key for key, regions in _GROUP_REGIONS.items() for region in regions}

# Choices, formats, kinds (mirrored with MorphGameAnswer TextChoices)
CHECK_PHOTO, MATCH_BEETLE = "check_photo", "match_beetle"
MODE_LABELS = {
    CHECK_PHOTO: "Morphology Map",
    MATCH_BEETLE: "Morphology Picker",
}
PICKER_GRID_SIZES = (4, 6, 9)
PICKER_MAX_STEP = len(PICKER_GRID_SIZES)
REAL, SETTLED, SURE = "real", "settled", "sure"
MATCH, MISMATCH, WRONG_OPT, NOT_VISIBLE, SKIP = "match", "mismatch", "wrong_opt", "not_visible", "skip"
JUDGED = (MATCH, MISMATCH, WRONG_OPT, NOT_VISIBLE)
PINNED_CHOICES = (MATCH, MISMATCH, WRONG_OPT)

# Tolerance radii in ROI-normalized coordinates [0..1]
RADIUS_LARGE = 0.18
RADIUS_MEDIUM = 0.14
RADIUS_FINE = 0.10

_LARGE_PARTS = frozenset({"elytra", "elytron", "pronotum", "thorax", "abdomen"})
_MEDIUM_PARTS = frozenset({"elytral declivity", "declivity", "head", "frons", "legs", "leg", "prothorax", "mesosternum", "metasternum"})
_FINE_KEYWORDS = (
    "scutell",
    "antenn",
    "eye",
    "interstri",
    "stria",
    "spine",
    "tuberc",
    "tooth",
    "teeth",
    "dentic",
    "asperit",
    "club",
    "funicl",
    "scape",
    "suture",
    "mandib",
    "epistom",
    "clype",
    "tars",
    "tibia",
    "femur",
    "coxa",
    "seta",
    "granul",
    "punctur",
    "carina",
    "costa",
    "fovea",
    "emarginat",
)

# Pin bounds: accept small border clicks from the UI, verify ROI membership strictly
PIN_INPUT_MIN, PIN_INPUT_MAX = -0.1, 1.1
PIN_ROI_MIN, PIN_ROI_MAX = -0.05, 1.05

# Peer-review point-selection sub-mode defaults (Morphology Map)
PIN_REVIEW_MIN_PINS = 8
PIN_REVIEW_MAX_PINS = 8
PIN_REVIEW_MAX_PICKS = 2
PIN_REVIEW_DEDUP_DIST = 0.06
PIN_REVIEW_SYNTH_MIN_DIST = 0.16
PIN_REVIEW_SHARE = 0.45
PIN_REVIEW_ROI_MIN = 0.12
PIN_REVIEW_ROI_MAX = 0.88
PIN_REVIEW_SYNTH_MIN = 0.14
PIN_REVIEW_SYNTH_MAX = 0.86

# Consensus defaults
CONSENSUS_MIN_PLAYERS = 3
CONSENSUS_SHARE = 0.75

# Scoring defaults (tunable via GAME_POINTS_MORPH_* settings)
WORK_POINTS = 5.0
OPEN_PIN_POINTS = 3.0
CONSENSUS_BONUS_POINTS = 3.0
NOT_VISIBLE_POINTS = 0.5
MATCH_POINTS = 20.0
WRONG_PENALTY_POINTS = 5.0

# Part-difficulty multipliers by tolerance radius (rounded to nearest 0.5 pt)
PART_DIFFICULTY_LARGE = 0.7
PART_DIFFICULTY_MEDIUM = 1.0
PART_DIFFICULTY_FINE = 1.5

ConsensusResult = namedtuple("ConsensusResult", "settled not_visible x y spread inliers total")
ConsensusState = namedtuple("ConsensusState", "x y not_visible curator_verified settled", defaults=(None, None, False, False, False))
ScoreOutcome = namedtuple("ScoreOutcome", "right pin_hit points proof")


def canonical_part(body_part):
    """Canonical lowercase body part name with normalized whitespace."""
    return " ".join(str(body_part or "").strip().lower().split())


def canonical_submode(raw_submode):
    """
    Normalize a Morphology sub-mode token to ``"locate"``, ``"match"``, or ``""``.
    Accepts ``"pair"``, ``"picker"``, and ``"match_beetle"`` as aliases for Morphology Picker (``"match"``),
    and ``"check_photo"`` as an alias for Morphology Map (``"locate"``).
    """
    clean = canonical_part(raw_submode)
    if clean in ("locate", CHECK_PHOTO):
        return "locate"
    if clean in ("match", "pair", "picker", MATCH_BEETLE):
        return "match"
    return ""


def canonical_sex(raw_sex):
    """Normalize specimen or trait sex strings to ``"male"``, ``"female"``, or ``""`` (unsexed/unknown/both)."""
    clean = canonical_part(raw_sex).rstrip("?").strip()
    if clean in ("male", "males", "m", "\u2642"):
        return "male"
    if clean in ("female", "females", "f", "\u2640"):
        return "female"
    return ""


def sex_conflicts(specimen_sex, fact_sex):
    """
    True iff a specimen's known sex contradicts a morphology fact's sex qualifier.
    Blank/unsexed specimens or unsexed facts never conflict (return False).
    """
    f_sex = canonical_sex(fact_sex)
    if not f_sex:
        return False
    s_sex = canonical_sex(specimen_sex)
    if not s_sex:
        return False
    return s_sex != f_sex


def sex_match_score(specimen_sex, fact_sex):
    """
    Rank photo sex alignment with a morphology fact's sex qualifier:
    - ``-1``: opposite sex (must never be selected),
    - ``0``: fact has no sex qualifier (neutral),
    - ``1``: fact specifies a sex and photo is blank/unsexed (allowed fallback),
    - ``2``: photo explicitly matches ``fact_sex`` (preferred).
    """
    f_sex = canonical_sex(fact_sex)
    if not f_sex:
        return 0
    s_sex = canonical_sex(specimen_sex)
    if not s_sex:
        return 1
    return 2 if s_sex == f_sex else -1


def picker_grid_size(step):
    """Map a 1-based Morphology Picker difficulty step to a grid size in ``PICKER_GRID_SIZES`` (capped at 9)."""
    try:
        idx = max(1, min(PICKER_MAX_STEP, int(step))) - 1
    except (TypeError, ValueError):
        idx = 0
    return PICKER_GRID_SIZES[idx]


def picker_max_matches(grid_size):
    """Maximum matching beetles placed in a Morphology Picker grid (1 up to ~half the grid: 2/4, 3/6, 4/9)."""
    return max(1, int(grid_size) // 2)


_AN_PREFIXES = ("hour", "honest", "honor", "honour", "heir")
_A_PREFIXES = ("uni", "use", "user", "usual", "uter", "euro", "eucal", "euplat", "one", "once")


def indefinite_article(phrase):
    """Return 'an' before a vowel sound and 'a' before a consonant sound (for anatomy prompts)."""
    word = canonical_part(phrase).split(" ", 1)[0] if phrase else ""
    if not word:
        return "a"
    if any(word.startswith(p) for p in _AN_PREFIXES):
        return "an"
    if any(word.startswith(p) for p in _A_PREFIXES):
        return "a"
    return "an" if word[0] in "aeiou" else "a"


def group_regions(key):
    """Map a BODY_GROUPS key to KnowledgeFact.region values (all visible regions when key is empty)."""
    if not key:
        return VISIBLE_REGIONS
    return _GROUP_REGIONS.get(str(key).strip().lower(), ())


def region_to_group(region):
    """Map a KnowledgeFact.region value back to its BODY_GROUPS key, or '' if unknown."""
    return _REGION_TO_GROUP.get(canonical_part(region), "")


def _has_hidden_word(text):
    low = canonical_part(text)
    if not low:
        return False
    if any(word in low for word in _HIDDEN_SUBSTRINGS):
        return True
    return bool(_HIDDEN_WORD_RE.search(low))


# Morphology Map clickable-part filter: reject whole-beetle, abstract, and concealed/absent terms
_NON_PINNABLE_WHOLE_RE = re.compile(
    r"\b(?:body|overall|general|habitus|beetle|specimen|insect|adult|imago|"
    r"cuticle|cuticular|integument|exoskeleton)\b",
    re.I,
)
_NON_PINNABLE_CONCEALED_RE = re.compile(
    r"\b(?:ocellus|ocelli|labrum|tergites?|postnotum|postnota|spiracles?|spiracular|"
    r"stridulatory|pars\s+stridens|plectrum|apodemes?|median\s+lobe|internal\s+sac)\b",
    re.I,
)
_NON_PINNABLE_COMPARISON_RE = re.compile(r"\b(?:comparison|dimorphism)\b", re.I)
_NON_PINNABLE_ABSTRACT_TERMS = frozenset({
    "size",
    "length",
    "width",
    "ratio",
    "proportion",
    "proportions",
    "colour",
    "color",
    "lustre",
    "luster",
    "vestiture",
    "pubescence",
    "sculpture",
    "punctation",
    "surface",
    "shape",
    "outline",
    "profile",
    "comparison",
    "morphological comparison",
    "sexual dimorphism",
    "dimorphism",
    "slope",
    "curvature",
    "relief",
    "armature",
})
_PINNABLE_PART_RE = re.compile(
    r"\b(?:"
    # Head & mouthparts
    r"head|frons|frontal|vertex|vertices|occiput|occipital|genae?|genal|postgenae?|"
    r"epistoma|epistomal|clypeus|clypeal|eyes?|mandibles?|mandibular|"
    r"maxillae?|maxillary|palps?|palpus|palpi|labium|labial|mentum|submentum|"
    r"pregula|pregular|gulae?|gular|rostrum|rostra|rostral|"
    # Antenna
    r"antennae?|antennal|scrobes?|scapes?|pedicels?|funicle|funiculus|funicular|clubs?|"
    # Thorax, pronotum & scutellum
    r"thorax|thoracic|prothorax|prothoracic|mesothorax|mesothoracic|metathorax|metathoracic|"
    r"pronotum|pronotal|prosternum|prosternal|propleuron|propleura|propleural|"
    r"hypomeron|hypomera|hypomeral|mesosternum|mesosternal|mesoventrite|"
    r"mesepisternum|mesepisterna|mesanepisternum|mesepimeron|mesepimera|"
    r"metasternum|metasternal|metaventrite|metepisternum|metepisterna|metanepisternum|"
    r"metepimeron|metepimera|scutellum|scutellar|summit|"
    # Elytra
    r"elytra|elytron|elytral|declivity|declivital|striae?|strial|"
    r"interstriae?|interstrial|interstices?|sutures?|sutural|"
    r"epipleuron|epipleura|epipleural|humeral|humerus|humeri|"
    # Legs
    r"legs?|coxae?|coxal|procoxae?|procoxal|forecoxae?|mesocoxae?|mesocoxal|midcoxae?|"
    r"metacoxae?|metacoxal|hindcoxae?|trochanters?|femur|femora|femoral|"
    r"profemur|mesofemur|metafemur|tibiae?|tibial|protibiae?|protibial|foretibiae?|"
    r"mesotibiae?|mesotibial|midtibiae?|metatibiae?|metatibial|hindtibiae?|"
    r"tarsus|tarsi|tarsal|tarsomeres?|claws?|unguis|"
    # Abdomen
    r"abdomen|abdominal|ventrites?|sternites?|pygidium|pygidial|propygidium|"
    # Localized external surface features
    r"asperit(?:y|ies)|carinae?|sulcus|sulci|foveae?|callus|calli|costae?|"
    r"median\s+line|midline|denticles?|tubercles?|granules?|spines?|tooth|teeth|"
    r"uncus|unci|mucro|flanges?"
    r")\b",
    re.I,
)


def is_pinnable_part(body_part, body_region="", aspect=""):
    """
    True iff ``body_part`` names a localized, clickable external anatomical structure suitable for
    Morphology Map pinning (``check_photo``).

    Strictly rejects whole-beetle terms (``"body"``, ``"whole body"``, ``"habitus"``, ``"cuticle"``,
    ``"integument"``), abstract attributes/measurements (``"size"``, ``"colour"``, ``"morphological comparison"``),
    concealed/microscopic/absent structures (``"ocellus"``, ``"labrum"``, ``"tergite"``, ``"spiracle"``,
    ``"stridulatory organ"``, wings, genitalia, internal organs), and blank values.
    """
    part = canonical_part(body_part)
    if not part:
        return False
    reg = canonical_part(body_region)
    asp = canonical_part(aspect)
    if reg and reg not in _VISIBLE_REGION_SET:
        return False
    for text in (part, reg, asp):
        if _has_hidden_word(text):
            return False
    if _NON_PINNABLE_WHOLE_RE.search(part):
        return False
    if _NON_PINNABLE_CONCEALED_RE.search(part):
        return False
    if part in _NON_PINNABLE_ABSTRACT_TERMS or _NON_PINNABLE_COMPARISON_RE.search(part):
        return False
    return bool(_PINNABLE_PART_RE.search(part))


def is_visible_trait(region, group="", aspect="", target=""):
    """
    True iff a morphological trait refers to externally visible anatomy that can be inspected on a specimen photo.
    Excludes internal organs, genitalia, proventriculus, mycangia, hindwings/wings, etc.
    """
    reg = canonical_part(region)
    if reg and reg not in _VISIBLE_REGION_SET:
        return False
    for text in (reg, group, aspect, target):
        if _has_hidden_word(text):
            return False
    if reg:
        return True
    # When region is blank (e.g. manually entered trait), accept only if group/target names an external structure
    combined = f"{canonical_part(group)} {canonical_part(target)}".strip()
    if not combined:
        return False
    return any(
        hint in combined
        for hint in (
            *VISIBLE_REGIONS,
            "pronotum",
            "frons",
            "declivity",
            "eye",
            "tibia",
            "tars",
            "femur",
            "coxa",
            "epistoma",
            "mandible",
            "interstria",
            "stria",
            "prothorax",
            "metasternum",
            "mesosternum",
        )
    )


# Orientation-aware anatomical visibility rules
_VENTRAL_HIDDEN_KEYWORDS = (
    "pronot",
    "elytr",
    "decliv",
    "scutell",
    "interstria",
    "stria",
    "dorsum",
    "dorsal",
    "mesonotum",
    "metanotum",
    "humeral",
)
_SUTURE_NON_ELYTRAL_HINTS = (
    "antenn",
    "club",
    "gula",
    "head",
    "prostern",
    "mesostern",
    "metastern",
    "ventr",
)
_DORSAL_HIDDEN_KEYWORDS = (
    "ventrit",
    "sternit",
    "sternum",
    "prostern",
    "mesostern",
    "metastern",
    "metaventrit",
    "coxa",
    "trochanter",
    "frons",
    "epistom",
    "clype",
    "mandib",
    "labrum",
    "maxill",
    "mouthpart",
)
_DORSAL_HIDDEN_RE = re.compile(r"\b(?:frontal|(?:sub)?mentum|gula(?:r|e)?|oral)\b", re.I)
_POSTERIOR_HIDDEN_KEYWORDS = (
    "frons",
    "antenn",
    "funicl",
    "epistom",
    "clype",
    "mandib",
    "mouthpart",
    "labrum",
    "maxill",
    "pronotal anterior margin",
    "anterior margin",
)
_POSTERIOR_HIDDEN_RE = re.compile(r"\b(?:head|eyes?|club|scapes?|(?:sub)?mentum|gula(?:r|e)?|oral)\b", re.I)
_FRONTAL_HIDDEN_KEYWORDS = (
    "elytral declivity",
    "decliv",
    "elytral apex",
    "abdom",
    "ventrit",
    "sternit",
    "scutell",
    "posterior",
    "pygid",
)
_OBLIQUE_HIDDEN_KEYWORDS = (
    "prostern",
    "mesostern",
    "metastern",
    "sternum",
    "metaventrit",
    "ventrit",
    "sternit",
    "coxa",
    "trochanter",
)
_OBLIQUE_HIDDEN_RE = re.compile(r"\b(?:(?:sub)?mentum|gula(?:r|e)?)\b", re.I)

_VENTRAL_PREFERRED_KEYWORDS = (
    "leg",
    "tibia",
    "tars",
    "femur",
    "coxa",
    "trochanter",
    "abdom",
    "sternit",
    "sternum",
    "ventrit",
    "prostern",
    "mesostern",
    "metastern",
)
_FACIAL_PREFERRED_KEYWORDS = (
    "frons",
    "epistom",
    "clype",
    "mandib",
    "labrum",
    "maxill",
    "mouthpart",
)
_FACIAL_PREFERRED_RE = re.compile(r"\b(?:frontal|oral)\b", re.I)
_HEAD_PREFERRED_KEYWORDS = (
    "head",
    "antenn",
    "eye",
    "club",
    "funicl",
    "scape",
)

# Leading negation patterns for morphology character-state labels (strict word boundaries so "notched"/"nodule" stay positive)
_NEG_PREFIX_RE = re.compile(r"^(?:not|without|lacking|no)\s+(.+)$", re.I)
_NON_HYPHEN_RE = re.compile(r"^non-([a-z].+)$", re.I)


def aspect_hides_part(orientation, body_part, region=""):
    """
    True iff a specimen photo with known ``orientation`` hides the asked anatomical ``(body_part, region)``.
    Unknown/blank orientations return False (allowed as neutral fallback). Specimen labels hide every part.
    """
    orient = canonical_orientation(orientation)
    if not orient:
        return False
    if orient == "label":
        return True

    part = canonical_part(body_part)
    reg = canonical_part(region)
    combined = f"{part} {reg}".strip()
    if not combined:
        return False

    if orient == "ventral":
        if any(kw in combined for kw in _VENTRAL_HIDDEN_KEYWORDS):
            return True
        if "suture" in combined and not any(hint in combined for hint in _SUTURE_NON_ELYTRAL_HINTS):
            return True
        return False

    if orient == "dorsal":
        if any(kw in combined for kw in _DORSAL_HIDDEN_KEYWORDS) or _DORSAL_HIDDEN_RE.search(combined):
            return True
        if "abdom" in combined and "tergit" not in part and "pygid" not in part:
            return True
        return False

    if orient == "posterior":
        if any(kw in combined for kw in _POSTERIOR_HIDDEN_KEYWORDS) or _POSTERIOR_HIDDEN_RE.search(combined):
            return True
        return False

    if orient == "frontal":
        if any(kw in combined for kw in _FRONTAL_HIDDEN_KEYWORDS):
            return True
        if "elytr" in combined and "apex" in combined:
            return True
        return False

    if orient == "oblique":
        if any(kw in combined for kw in _OBLIQUE_HIDDEN_KEYWORDS) or _OBLIQUE_HIDDEN_RE.search(combined):
            return True
        return False

    views = view_set(orient)
    if len(views) >= 2:
        if "dorsal" in views and "ventral" not in views:
            if any(kw in combined for kw in _OBLIQUE_HIDDEN_KEYWORDS) or _OBLIQUE_HIDDEN_RE.search(combined):
                return True
        if "lateral" not in views and all(aspect_hides_part(v, body_part, region) for v in views):
            return True
        return False

    return False


def preferred_aspects(region, group=""):
    """
    Ordered tuple of preferred canonical orientation keys for photographing a given anatomical region/body part.
    First entries are preferred most strongly.
    """
    reg = canonical_part(region)
    grp = canonical_part(group)
    combined = f"{grp} {reg}".strip()
    if "decliv" in grp or "elytral apex" in grp:
        return ("posterior", "lateral", "oblique", "dorsal")
    if (
        reg in ("legs", "abdomen")
        or any(w in grp for w in _VENTRAL_PREFERRED_KEYWORDS)
        or _OBLIQUE_HIDDEN_RE.search(grp)
    ):
        return ("ventral", "lateral")
    if any(w in grp for w in _FACIAL_PREFERRED_KEYWORDS) or _FACIAL_PREFERRED_RE.search(grp):
        return ("frontal", "lateral", "oblique")
    if reg in ("head", "antenna") or any(w in combined for w in _HEAD_PREFERRED_KEYWORDS):
        return ("frontal", "lateral", "oblique", "dorsal")
    return ("dorsal", "oblique", "lateral")


def aspect_compatibility(orientation, body_part, region=""):
    """
    Classify how compatible a specimen photo's ``orientation`` is with inspecting ``(body_part, region)``:
    - ``"hidden"``: known orientation hides this structure (must never be selected)
    - ``"preferred"``: known orientation explicitly showcases this structure
    - ``"allowed"``: known orientation does not hide this structure (usable)
    - ``"unknown"``: blank or unrecognised orientation (neutral fallback below known compatible angles)
    """
    orient = canonical_orientation(orientation)
    if not orient:
        return "unknown"
    if aspect_hides_part(orient, body_part, region):
        return "hidden"
    prefs = preferred_aspects(region, body_part)
    views = view_set(orient)
    if orient in prefs or (views and any(v in prefs for v in views)) or (is_tilted_key(orient) and "oblique" in prefs):
        return "preferred"
    return "allowed"


def aspect_score(photo_aspect, region, group=""):
    """
    Higher score = better camera angle match for this trait.
    Returns:
    - ``-1`` when the known orientation hides the asked structure,
    - ``0`` for blank/unrecognised orientations (usable fallback below explicitly angle-matched photos),
    - ``1`` for known compatible but non-preferred orientations,
    - ``>= 2`` for preferred orientations (higher = earlier in ``preferred_aspects``).
    """
    orient = canonical_orientation(photo_aspect)
    if not orient:
        return 0
    if aspect_hides_part(orient, group, region):
        return -1
    prefs = preferred_aspects(region, group)
    views = view_set(orient)
    tilted = is_tilted_key(orient)
    for idx, token in enumerate(prefs):
        if orient == token or token in views or (token == "oblique" and tilted):
            return len(prefs) - idx + 1
    return 1


def parse_negated_state(label, aspect=""):
    """
    Detect leading negation patterns in a morphology character-state label (e.g. ``"not concave"``,
    ``"non-carinate"``, ``"without spines"``, ``"lacking setae"``, ``"no carina"``) and ``"absent"``
    as the negation of ``"present"``, returning the normalized negated positive state or ``None``.
    """
    clean = canonical_part(label)
    if not clean:
        return None
    if clean == "absent":
        return "present"
    match = _NEG_PREFIX_RE.match(clean)
    if match:
        state = canonical_part(match.group(1))
        return state or None
    match = _NON_HYPHEN_RE.match(clean)
    if match:
        state = canonical_part(match.group(1))
        return state or None
    return None


def is_negated_state(label, aspect=""):
    """True iff ``label`` represents a negated morphological character state."""
    return parse_negated_state(label, aspect=aspect) is not None


def contradicts_positive_state(positive_label, other_labels, aspect=""):
    """
    Evaluate whether another species' recorded labels ``other_labels`` for the same character confirm
    that the species does NOT exhibit positive trait ``positive_label``.

    Returns:
    - ``"explicit_negation"``: highest-priority distractor when any label explicitly negates ``positive_label``
      (e.g. ``"not concave"`` for ``"concave"``, or ``"absent"`` for ``"present"``).
    - ``"contrasting_positive"``: valid distractor when no label matches ``positive_label`` and at least one
      concrete non-negated contrasting state is recorded.
    - ``None``: unsafe distractor (shares ``positive_label``, ``positive_label`` is itself negated/empty, or
      ``other_labels`` only contains negations of unrelated states such as ``"not convex"`` for ``"concave"``).
    """
    pos = canonical_part(positive_label)
    if not pos or is_negated_state(pos, aspect=aspect):
        return None

    has_explicit_negation = False
    has_contrasting_positive = False
    for raw in other_labels or ():
        clean = canonical_part(raw)
        if not clean:
            continue
        if clean == pos:
            return None
        neg_target = parse_negated_state(clean, aspect=aspect)
        if neg_target is not None:
            if neg_target == pos:
                has_explicit_negation = True
        else:
            has_contrasting_positive = True

    if has_explicit_negation:
        return "explicit_negation"
    if has_contrasting_positive:
        return "contrasting_positive"
    return None


def is_valid_mcq_decoy(positive_label, candidate_label, aspect=""):
    """
    True iff ``candidate_label`` is an unambiguous false spotlight-MCQ decoy for positive state
    ``positive_label``: allows concrete contrasting positive states and explicit negations of
    ``positive_label`` itself, while rejecting ``positive_label`` and negations of unrelated states ``"not Y"``.
    """
    pos = canonical_part(positive_label)
    cand = canonical_part(candidate_label)
    if not pos or not cand or cand == pos or is_negated_state(pos, aspect=aspect):
        return False
    neg_target = parse_negated_state(cand, aspect=aspect)
    if neg_target is not None:
        return neg_target == pos
    return True


def pin_radius(body_part, body_region=""):
    """Part-scaled Euclidean hit tolerance radius in ROI-normalized coordinates [0..1]."""
    part = canonical_part(body_part)
    reg = canonical_part(body_region)
    if part in _LARGE_PARTS:
        return RADIUS_LARGE
    if part in _MEDIUM_PARTS:
        return RADIUS_MEDIUM
    if any(kw in part for kw in _FINE_KEYWORDS) or reg in ("scutellum", "antenna"):
        return RADIUS_FINE
    if "decliv" in part:
        return RADIUS_MEDIUM
    if not part and reg in ("elytra", "thorax", "abdomen"):
        return RADIUS_LARGE
    return RADIUS_MEDIUM


def parse_pin(raw_x, raw_y):
    """
    Parse and validate submitted ROI-normalized pin coordinates.
    Returns ``(float_x, float_y)`` if valid, or raises ``ValueError``.
    """
    try:
        x = float(raw_x)
        y = float(raw_y)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid pin coordinates.") from exc
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError("Pin coordinates must be finite numbers.")
    if not (PIN_INPUT_MIN <= x <= PIN_INPUT_MAX and PIN_INPUT_MIN <= y <= PIN_INPUT_MAX):
        raise ValueError("Pin coordinates are out of range.")
    return round(x, 6), round(y, 6)


def in_roi_bounds(x, y):
    """Whether a pin sits within the specimen ROI (with a 5% margin for edge structures)."""
    if x is None or y is None:
        return False
    return PIN_ROI_MIN <= float(x) <= PIN_ROI_MAX and PIN_ROI_MIN <= float(y) <= PIN_ROI_MAX


def pin_within_radius(x, y, cx, cy, body_part, body_region=""):
    """Whether ``(x, y)`` sits within the part-scaled hit tolerance radius of ``(cx, cy)``."""
    if any(v is None for v in (x, y, cx, cy)):
        return False
    try:
        px, py, tx, ty = float(x), float(y), float(cx), float(cy)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(v) for v in (px, py, tx, ty)):
        return False
    if not in_roi_bounds(px, py):
        return False
    radius = pin_radius(body_part, body_region)
    return math.hypot(px - tx, py - ty) <= float(radius) + 1e-9


def _extract_review_pin(raw):
    """Extract ``(x, y, answer_id)`` from a dict, tuple/list, or object with ``x``/``y``, or ``None`` if invalid."""
    if raw is None:
        return None
    answer_id = None
    if isinstance(raw, dict):
        if raw.get("not_visible"):
            return None
        raw_x = raw.get("x")
        raw_y = raw.get("y")
        answer_id = raw.get("answer_id")
    elif isinstance(raw, (tuple, list)) and len(raw) >= 2:
        raw_x, raw_y = raw[0], raw[1]
        if len(raw) >= 3:
            answer_id = raw[2]
    elif hasattr(raw, "x") and hasattr(raw, "y"):
        if getattr(raw, "not_visible", False):
            return None
        raw_x = getattr(raw, "x")
        raw_y = getattr(raw, "y")
    else:
        return None
    if raw_x is None or raw_y is None:
        return None
    try:
        x = float(raw_x)
        y = float(raw_y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)) or not in_roi_bounds(x, y):
        return None
    # Keep real edge clicks cleanly inside [0.02, 0.98] so markers stay comfortably on the specimen crop
    x = max(0.02, min(0.98, x))
    y = max(0.02, min(0.98, y))
    return round(x, 4), round(y, 4), answer_id


def pin_review_max_picks(pin_count):
    """Maximum points a player may pick in Morphology Map peer-review (2 when 8+ points are shown, else 1)."""
    try:
        n = int(pin_count or 0)
    except (TypeError, ValueError):
        return 1
    return PIN_REVIEW_MAX_PICKS if n >= 8 else 1


def parse_review_slot_picks(raw):
    """
    Parse one or more candidate pin slot indices from an int, iterable of ints, or string like
    ``"pin_slot:2"`` or ``"pin_slot:0,2"`` into a sorted list of unique non-negative ints.
    """
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, int):
        return [raw] if raw >= 0 else []
    if isinstance(raw, (list, tuple, set, frozenset)):
        out = set()
        for item in raw:
            if isinstance(item, bool):
                continue
            if isinstance(item, int) and item >= 0:
                out.add(item)
            elif isinstance(item, str):
                tok = item.strip().lower()
                if tok.startswith("pin_slot:"):
                    tok = tok[9:].strip()
                if tok.isdigit():
                    out.add(int(tok))
        return sorted(out)
    text = str(raw).strip().lower()
    if not text:
        return []
    if text.startswith("pin_slot:"):
        text = text[9:].strip()
    out = set()
    for part in text.split(","):
        tok = part.strip()
        if tok.startswith("pin_slot:"):
            tok = tok[9:].strip()
        if tok.isdigit():
            out.add(int(tok))
    return sorted(out)


def build_review_pins(existing_pins, *, consensus_pin=None, count=PIN_REVIEW_MAX_PINS, rng=None):
    """
    Build a shuffled list of ``count`` (default 8) distinct candidate points for Morphology Map peer-review:
    1. Include ``consensus_pin`` first when valid and visible (``source="consensus"``).
    2. Add distinct ``existing_pins`` from other players, deduplicating within ``PIN_REVIEW_DEDUP_DIST`` (0.06).
    3. Pad remaining slots up to ``count`` with well-spaced synthetic points inside ``[0.14, 0.86]``
       using rejection sampling (minimum separation ``PIN_REVIEW_SYNTH_MIN_DIST``, relaxing gradually
       if needed so cold-start and crowded specimens always yield ``count`` distinct points cleanly).
    4. Shuffle and assign ``slot = 0..count-1`` and ``label = "1".."count"``.
    """
    rand = rng if rng is not None else random
    target_count = max(1, int(count))
    chosen = []

    def _far_enough(px, py, min_dist):
        return all(math.hypot(px - c["x"], py - c["y"]) >= min_dist - 1e-9 for c in chosen)

    cons_extracted = _extract_review_pin(consensus_pin)
    if cons_extracted is not None:
        cx, cy, cid = cons_extracted
        chosen.append({"x": cx, "y": cy, "source": "consensus", "answer_id": cid})

    for raw in existing_pins or ():
        if len(chosen) >= target_count:
            break
        extracted = _extract_review_pin(raw)
        if extracted is None:
            continue
        px, py, aid = extracted
        if _far_enough(px, py, PIN_REVIEW_DEDUP_DIST):
            chosen.append({"x": px, "y": py, "source": "player", "answer_id": aid})

    # Pad with well-spaced synthetic points inside [PIN_REVIEW_SYNTH_MIN, PIN_REVIEW_SYNTH_MAX]
    thresholds = (PIN_REVIEW_SYNTH_MIN_DIST, 0.12, 0.08, PIN_REVIEW_DEDUP_DIST, 0.0)
    while len(chosen) < target_count:
        placed = False
        for min_dist in thresholds:
            for _ in range(40):
                sx = round(rand.uniform(PIN_REVIEW_SYNTH_MIN, PIN_REVIEW_SYNTH_MAX), 4)
                sy = round(rand.uniform(PIN_REVIEW_SYNTH_MIN, PIN_REVIEW_SYNTH_MAX), 4)
                if _far_enough(sx, sy, min_dist):
                    chosen.append({"x": sx, "y": sy, "source": "random", "answer_id": None})
                    placed = True
                    break
            if placed:
                break
        if not placed:
            # Deterministic grid fallback maximizing minimum distance to existing candidates
            best_pt = (0.5, 0.5)
            best_d = -1.0
            span = PIN_REVIEW_SYNTH_MAX - PIN_REVIEW_SYNTH_MIN
            for gx in range(7):
                for gy in range(7):
                    cand_x = round(PIN_REVIEW_SYNTH_MIN + span * gx / 6.0, 4)
                    cand_y = round(PIN_REVIEW_SYNTH_MIN + span * gy / 6.0, 4)
                    d = min((math.hypot(cand_x - c["x"], cand_y - c["y"]) for c in chosen), default=1.0)
                    if d > best_d:
                        best_d = d
                        best_pt = (cand_x, cand_y)
            chosen.append({"x": best_pt[0], "y": best_pt[1], "source": "random", "answer_id": None})

    rand.shuffle(chosen)
    return [
        {
            "slot": idx,
            "label": str(idx + 1),
            "x": item["x"],
            "y": item["y"],
            "source": item["source"],
            "answer_id": item["answer_id"],
        }
        for idx, item in enumerate(chosen)
    ]


def roi_to_image(pin_x, pin_y, bbox_x, bbox_y, bbox_w, bbox_h):
    """Convert ROI-normalized pin coordinates to whole-image normalized [0..1] coordinates."""
    if any(v is None for v in (pin_x, pin_y, bbox_x, bbox_y, bbox_w, bbox_h)):
        return None, None
    return (
        round(float(bbox_x) + float(pin_x) * float(bbox_w), 6),
        round(float(bbox_y) + float(pin_y) * float(bbox_h), 6),
    )


def geometric_median(points, max_iter=25, eps=1e-6):
    """
    2D geometric median via Modified Weiszfeld's algorithm (Vardi & Zhang, pure Python, zero numpy dependency).
    Returns ``(mx, my, median_dist)`` or ``(None, None, None)`` when ``points`` is empty.
    """
    pts = [(float(x), float(y)) for x, y in points]
    n = len(pts)
    if n == 0:
        return None, None, None
    if n == 1:
        return round(pts[0][0], 6), round(pts[0][1], 6), 0.0
    if n == 2:
        mx = 0.5 * (pts[0][0] + pts[1][0])
        my = 0.5 * (pts[0][1] + pts[1][1])
        dist = 0.5 * math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
        return round(mx, 6), round(my, 6), round(dist, 6)

    # Coordinate-wise median initial guess is robust against outliers
    xs = sorted(p[0] for p in pts)
    ys = sorted(p[1] for p in pts)
    mx = xs[n // 2] if n % 2 else 0.5 * (xs[n // 2 - 1] + xs[n // 2])
    my = ys[n // 2] if n % 2 else 0.5 * (ys[n // 2 - 1] + ys[n // 2])

    for _ in range(max_iter):
        w_sum = 0.0
        wx_sum = 0.0
        wy_sum = 0.0
        rx = 0.0
        ry = 0.0
        coincident = 0
        for px, py in pts:
            d = math.hypot(px - mx, py - my)
            if d < 1e-12:
                coincident += 1
            else:
                inv = 1.0 / d
                w_sum += inv
                wx_sum += px * inv
                wy_sum += py * inv
                rx += (px - mx) * inv
                ry += (py - my) * inv
        if w_sum == 0.0:
            break
        tx = wx_sum / w_sum
        ty = wy_sum / w_sum
        if coincident:
            r_norm = math.hypot(rx, ry)
            if r_norm < 1e-12 or coincident >= r_norm:
                break
            gamma = min(1.0, coincident / r_norm)
            nx = (1.0 - gamma) * tx + gamma * mx
            ny = (1.0 - gamma) * ty + gamma * my
        else:
            nx, ny = tx, ty
        step = math.hypot(nx - mx, ny - my)
        mx, my = nx, ny
        if step < eps:
            break

    dists = sorted(math.hypot(px - mx, py - my) for px, py in pts)
    spread = dists[n // 2] if n % 2 else 0.5 * (dists[n // 2 - 1] + dists[n // 2])
    return round(mx, 6), round(my, 6), round(spread, 6)


def settle_pins(pin_points, not_visible_count, radius, min_players=CONSENSUS_MIN_PLAYERS, share=CONSENSUS_SHARE):
    """
    Decide whether distinct reliable players' annotations settle a ``(beetle_id, body_part)`` landmark.

    - If at least ``min_players`` called ``not_visible`` and their share is ``>= share``: settled as ``not_visible=True``.
    - Else if at least ``min_players`` placed pins, compute the geometric median and count inliers within ``radius``;
      if ``inliers >= min_players`` and ``inliers / total >= share``: settled at ``(mx, my)`` with ``not_visible=False``.
    """
    pts = [(float(x), float(y)) for x, y in pin_points]
    nv = max(0, int(not_visible_count))
    total = len(pts) + nv
    if total == 0:
        return ConsensusResult(False, False, None, None, None, 0, 0)
    if nv >= min_players and nv + 1e-9 >= share * total:
        return ConsensusResult(True, True, None, None, None, nv, total)
    if pts:
        mx, my, spread = geometric_median(pts)
        inliers = sum(1 for px, py in pts if math.hypot(px - mx, py - my) <= float(radius) + 1e-9)
        settled = len(pts) >= min_players and inliers >= min_players and inliers + 1e-9 >= share * total
        return ConsensusResult(settled, False, mx, my, spread, inliers, total)
    return ConsensusResult(False, False, None, None, None, 0, total)


def part_difficulty_multiplier(radius):
    """
    Scale Morphology Map pin points by anatomical landmark size:
    - Large easy parts (``radius >= RADIUS_LARGE``, e.g. pronotum, elytra, thorax, abdomen): 0.7x
    - Medium parts (``RADIUS_FINE < radius < RADIUS_LARGE``, e.g. head, frons, declivity, legs): 1.0x
    - Fine hard parts (``radius <= RADIUS_FINE``, e.g. scutellum, antennal club, teeth, striae): 1.5x
    """
    r = float(radius)
    if r >= RADIUS_LARGE - 1e-9:
        return PART_DIFFICULTY_LARGE
    if r <= RADIUS_FINE + 1e-9:
        return PART_DIFFICULTY_FINE
    return PART_DIFFICULTY_MEDIUM


def scale_part_points(base_points, radius):
    """Scale ``base_points`` by ``part_difficulty_multiplier(radius)``, rounded half-away-from-zero to nearest 0.5."""
    scaled = float(base_points) * part_difficulty_multiplier(radius)
    if abs(scaled) < 1e-12:
        return 0.0
    return math.copysign(math.floor(abs(scaled) * 2.0 + 0.5 + 1e-9) / 2.0, scaled)


def pin_peer_agreement(choice, pin_x, pin_y, peer_annotations, radius):
    """
    Compute weighted ``(agree, disagree)`` for a Morphology Map answer against other distinct
    players' annotations ``(kind, x, y, weight)`` on the same ``(beetle_id, body_part)``.
    - For ``NOT_VISIBLE``: agrees with other ``not_visible`` calls, disagrees with visible pins.
    - For visible pins: agrees with other visible pins within ``radius``, disagrees with
      distant pins or ``not_visible`` calls.
    """
    if choice not in JUDGED:
        return 0.0, 0.0
    agree = 0.0
    disagree = 0.0
    rad = float(radius)
    if choice == NOT_VISIBLE:
        for kind, _ox, _oy, weight in peer_annotations or ():
            w = max(0.0, float(weight or 0.0))
            if w <= 1e-12:
                continue
            if kind == "not_visible":
                agree += w
            elif kind == "pin":
                disagree += w
        return agree, disagree
    if pin_x is None or pin_y is None or not in_roi_bounds(pin_x, pin_y):
        return 0.0, 0.0
    px, py = float(pin_x), float(pin_y)
    for kind, ox, oy, weight in peer_annotations or ():
        w = max(0.0, float(weight or 0.0))
        if w <= 1e-12:
            continue
        if kind == "pin" and ox is not None and oy is not None:
            if math.hypot(px - float(ox), py - float(oy)) <= rad + 1e-9:
                agree += w
            else:
                disagree += w
        elif kind == "not_visible":
            disagree += w
    return agree, disagree


def score_check_photo(
    choice,
    kind,
    *,
    pin_check=False,
    pin_only=False,
    pin_x=None,
    pin_y=None,
    consensus=None,
    radius=RADIUS_MEDIUM,
    paid=True,
    work=WORK_POINTS,
    open_work=OPEN_PIN_POINTS,
    bonus=CONSENSUS_BONUS_POINTS,
    not_visible_pts=NOT_VISIBLE_POINTS,
    wrong_penalty=WRONG_PENALTY_POINTS,
    scale_by_part=True,
    peer_agree=0.0,
    peer_disagree=0.0,
    consensus_cap=game_agreement.DEFAULT_AGREEMENT_CAP,
):
    """
    Score a ``check_photo`` answer against the current consensus state (for initial scoring and rescoring alike).

    ``consensus`` is a ``ConsensusState(x, y, not_visible, curator_verified, settled)`` or None.
    When ``scale_by_part=True`` (all pin-placement questions), ``work``, ``open_work``, and ``bonus`` are scaled
    by ``part_difficulty_multiplier(radius)`` rounded to the nearest 0.5 pt (large 0.7x, medium 1.0x, fine 1.5x).
    When ``pin_only=True`` and ``pin_check=False`` (an open single-step anatomy pin on an unsettled photo),
    this NEVER grants ``right=True`` or ``proof=True``; it pays scaled ``open_work`` upfront plus scaled ``bonus``
    if consensus later settles in agreement.
    Choosing ``NOT_VISIBLE`` earns flat ``not_visible_pts`` (0.5 default, never scaled by part size) on open or
    agreed ``not_visible`` photos when ``paid=True``, and ``0.0`` (with ``proof=False`` on pin checks) when the
    part is settled as visible.
    Returns ``ScoreOutcome(right, pin_hit, points, proof)``.
    """
    raw_work = float(work)
    raw_open_work = float(open_work)
    raw_bonus = float(bonus)
    work = scale_part_points(raw_work, radius) if scale_by_part else round(raw_work, 2)
    open_work = scale_part_points(raw_open_work, radius) if scale_by_part else round(raw_open_work, 2)
    bonus = scale_part_points(raw_bonus, radius) if scale_by_part else round(raw_bonus, 2)
    not_visible_pts = round(max(0.0, float(not_visible_pts)), 2)
    wrong_penalty = float(wrong_penalty)
    if choice == SKIP or choice not in JUDGED:
        return ScoreOutcome(None, None, 0.0, None)

    has_settled = consensus is not None and bool(consensus.settled)
    settled_nv = has_settled and bool(consensus.not_visible)
    settled_xy = has_settled and not settled_nv and consensus.x is not None and consensus.y is not None

    if choice == NOT_VISIBLE:
        if settled_nv:
            pts = not_visible_pts if paid else 0.0
            return ScoreOutcome(True, True, pts, True if pin_check else None)
        if settled_xy:
            # Never reward or harshly punish an unsure angle call when the part is demonstrably visible
            is_curator = bool(consensus.curator_verified)
            return ScoreOutcome(False, False if (is_curator or pin_check) else None, 0.0, False if pin_check else None)
        pts = not_visible_pts if paid else 0.0
        return ScoreOutcome(None, None, pts, None)

    # Evaluate spatial pin against settled visible consensus (either served as pin_check or settled later)
    pin_hit = None
    has_pin = pin_x is not None and pin_y is not None
    if settled_xy and has_pin:
        pin_hit = in_roi_bounds(pin_x, pin_y) and (
            math.hypot(float(pin_x) - float(consensus.x), float(pin_y) - float(consensus.y)) <= float(radius) + 1e-9
        )
    elif pin_check and not has_pin:
        pin_hit = False

    # A failed gold/settled pin check costs -1.0 * work (-15.0 default) and fails proof
    if pin_check and pin_hit is False:
        return ScoreOutcome(False, False, -round(work, 2), False)

    # Retroactive bonus when an unsettled pin settles in agreement, or progressive peer-agreement credit before settlement
    if not pin_check and has_pin:
        if settled_xy and pin_hit is True:
            retro_bonus = bonus
        elif not has_settled:
            retro_bonus = game_agreement.agreement_credit(
                bonus,
                peer_agree,
                peer_disagree,
                cap=consensus_cap,
            )
        else:
            retro_bonus = 0.0
    else:
        retro_bonus = 0.0

    if choice == WRONG_OPT:
        checked = bool(pin_check or kind in (SETTLED, SURE))
        proof = False if checked else None
        pts = -round(wrong_penalty, 2) if checked else 0.0
        return ScoreOutcome(False, pin_hit, pts, proof)

    if choice == MATCH:
        if pin_only and not pin_check:
            # Open anatomy annotation: never grant proof=True or right=True until verified by a real pin_check
            pts = round(open_work + retro_bonus, 2) if paid else 0.0
            return ScoreOutcome(None, pin_hit, pts, None)
        proof = True if (pin_check or kind in (SETTLED, SURE)) else None
        if not paid:
            return ScoreOutcome(True, pin_hit, 0.0, proof)
        return ScoreOutcome(True, pin_hit, round(work + retro_bonus, 2), proof)

    if choice == MISMATCH:
        if kind == SETTLED:
            return ScoreOutcome(False, pin_hit, 0.0, False)
        # On REAL or SURE, never punish honest mismatch flags
        proof = True if (pin_check and pin_hit is True) else None
        base_work = open_work if (pin_only and not pin_check) else work
        if not paid:
            return ScoreOutcome(None, pin_hit, 0.0, proof)
        return ScoreOutcome(None, pin_hit, round(base_work + retro_bonus, 2), proof)

    return ScoreOutcome(None, pin_hit, 0.0, None)


def score_pin_review(
    chosen_slot,
    review_pins,
    body_part,
    consensus,
    *,
    body_region="",
    pin_check=None,
    paid=True,
    work_pts=WORK_POINTS,
    open_pin_pts=OPEN_PIN_POINTS,
    consensus_bonus_pts=CONSENSUS_BONUS_POINTS,
    not_visible_pts=NOT_VISIBLE_POINTS,
    is_not_visible=False,
    peer_agree=0.0,
    peer_disagree=0.0,
    consensus_cap=game_agreement.DEFAULT_AGREEMENT_CAP,
):
    """
    Score a Morphology Map peer-review (``pin_review``) point-selection answer (1 or up to 2 chosen points).

    - ``chosen_slot`` may be a single slot ``int``, an iterable of slot ``int``s, or a ``"pin_slot:0,2"`` string.
    - ``is_not_visible=True`` behaves identically to ``score_check_photo`` for ``NOT_VISIBLE``:
      earns flat ``not_visible_pts`` on open or settled ``not_visible`` photos when ``paid=True``,
      and ``0.0`` when consensus is settled visible.
    - When ``consensus`` is settled and visible:
      - Target slots are all candidate pins within ``pin_radius(body_part, body_region)`` of
        ``(consensus.x, consensus.y)`` when any fall inside; otherwise the closest candidate pin(s)
        within ``1e-4`` tie tolerance.
      - Let ``share = hits / len(chosen_pins)`` (1.0 for 1/1 or 2/2 hits, 0.5 for 1/2 hits, 0.0 for 0 hits).
      - Verified checks (``pin_check`` True or None): any hit earns ``round(work_scaled * share, 2)``
        with ``right=True, pin_hit=True, proof=True``; 0 hits earns ``0.0`` with ``right=False, pin_hit=False, proof=False``.
      - Originally open reviews rescored retroactively (``pin_check=False``): earns scaled
        ``open_pin_pts + round(consensus_bonus_pts * share, 2)`` with ``right=any_hit, pin_hit=any_hit, proof=None``.
    - When ``consensus`` is not settled:
      - Earns scaled ``open_pin_pts`` upfront when ``paid=True`` (``0.0`` when ``paid=False``)
        with ``right=None, pin_hit=None, proof=None``.
    Returns ``ScoreOutcome(right, pin_hit, points, proof)``.
    """
    radius = pin_radius(body_part, body_region)
    work_scaled = scale_part_points(work_pts, radius)
    open_scaled = scale_part_points(open_pin_pts, radius)
    bonus_scaled = scale_part_points(consensus_bonus_pts, radius)
    nv_pts = round(max(0.0, float(not_visible_pts)), 2)

    has_settled = consensus is not None and bool(consensus.settled)
    settled_nv = has_settled and bool(consensus.not_visible)
    settled_xy = has_settled and not settled_nv and consensus.x is not None and consensus.y is not None

    if is_not_visible:
        if settled_nv:
            pts = nv_pts if paid else 0.0
            return ScoreOutcome(True, True, pts, True if pin_check else None)
        if settled_xy:
            is_curator = bool(consensus.curator_verified)
            return ScoreOutcome(False, False if (is_curator or pin_check) else None, 0.0, False if pin_check else None)
        pts = nv_pts if paid else 0.0
        return ScoreOutcome(None, None, pts, None)

    chosen_slots = parse_review_slot_picks(chosen_slot)
    if not chosen_slots:
        return ScoreOutcome(None, None, 0.0, None)

    valid_pins = []
    pin_by_slot = {}
    for idx, pin in enumerate(review_pins or ()):
        if not isinstance(pin, dict) or pin.get("x") is None or pin.get("y") is None:
            continue
        try:
            px = float(pin["x"])
            py = float(pin["y"])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(px) and math.isfinite(py)):
            continue
        slot = int(pin["slot"]) if pin.get("slot") is not None else idx
        entry = {"slot": slot, "x": px, "y": py}
        valid_pins.append(entry)
        pin_by_slot[slot] = entry

    chosen_pins = [pin_by_slot[s] for s in chosen_slots if s in pin_by_slot]
    if not chosen_pins:
        return ScoreOutcome(None, None, 0.0, None)

    if settled_xy:
        cx = float(consensus.x)
        cy = float(consensus.y)
        dists = [(math.hypot(p["x"] - cx, p["y"] - cy), p) for p in valid_pins]
        in_radius = {
            p["slot"]
            for _, p in dists
            if pin_within_radius(p["x"], p["y"], cx, cy, body_part, body_region)
        }
        if in_radius:
            target_slots = in_radius
        else:
            min_dist = min(d for d, _ in dists)
            target_slots = {p["slot"] for d, p in dists if d <= min_dist + 1e-4}

        hits = sum(1 for p in chosen_pins if p["slot"] in target_slots)
        any_hit = hits > 0
        share = hits / len(chosen_pins)

        if pin_check is False:
            # Originally served open, now rescored against settled consensus
            pts = round(open_scaled + round(bonus_scaled * share, 2), 2) if paid else 0.0
            return ScoreOutcome(any_hit, any_hit, pts, None)

        if any_hit:
            pts = round(work_scaled * share, 2) if paid else 0.0
            return ScoreOutcome(True, True, pts, True)
        return ScoreOutcome(False, False, 0.0, False)

    # Unsettled (open community peer-review or cold-start bootstrap): progressive peer-agreement credit
    early = game_agreement.agreement_credit(
        bonus_scaled,
        peer_agree,
        peer_disagree,
        cap=consensus_cap,
    )
    return ScoreOutcome(None, None, round(open_scaled + early, 2) if paid else 0.0, None)


def score_match_beetle(choice, kind, *, paid=True, match_pts=MATCH_POINTS):
    """
    Score a legacy single-pick ``match_beetle`` answer.
    Returns ``ScoreOutcome(right, pin_hit, points, proof)``.
    """
    match_pts = float(match_pts)
    if choice == SKIP:
        return ScoreOutcome(None, None, 0.0, None)
    if choice == MATCH:
        return ScoreOutcome(True, None, round(match_pts, 2) if paid else 0.0, True)
    if choice == WRONG_OPT:
        penalty = -round(0.5 * match_pts, 2)
        return ScoreOutcome(False, None, penalty, False)
    return ScoreOutcome(None, None, 0.0, None)


def score_match_beetle_multi(
    picked_slots,
    target_slots,
    *,
    not_visible_slots=(),
    consensus_not_visible_slots=(),
    none_match=False,
    paid=True,
    match_pts=20.0,
):
    """
    Option 1 fair multi-select scoring for Morphology Picker (``match_beetle``).

    - Target slots marked ``not_visible`` by the player (or settled ``not_visible=True`` by
      ``MorphPartConsensus``) are never penalized as missed.
    - Selecting ``"None of the visible beetles match"`` (``none_match=True``):
      - When every target slot is hidden (marked ``not_visible`` or consensus ``not_visible``, or empty):
        zero penalty and fair positive credit (``0.2 * match_pts``, i.e. +4.0 pts at default 20.0, when paid).
      - When at least one target slot remained visible: normal miss penalty (``-0.5 * match_pts``),
        which automatically reverses retroactively if consensus later settles those targets ``not_visible``.
    - Selecting one or more beetle tiles:
      - Each right pick earns proportional credit ``match_pts / max(1, len(visible_targets | right_picks))``.
      - Each wrong pick deducts ``0.5 * match_pts`` (capped cleanly at ``-match_pts``).
    Returns ``ScoreOutcome(right, pin_hit, points, proof)``.
    """
    match_pts = float(match_pts)
    targets = {int(s) for s in (target_slots or ())}
    nv = {int(s) for s in (not_visible_slots or ())}
    cons_nv = {int(s) for s in (consensus_not_visible_slots or ())}
    hidden = nv | cons_nv
    visible_targets = targets - hidden
    picked = {int(s) for s in (picked_slots or ())} - nv

    if none_match:
        if not visible_targets:
            credit = round(0.2 * match_pts, 2)
            pts = credit if paid else 0.0
            confirmed_by_cons = bool(targets and targets <= cons_nv)
            return ScoreOutcome(True if confirmed_by_cons else None, None, pts, None)
        penalty = -round(0.5 * match_pts, 2)
        return ScoreOutcome(False, None, penalty, False)

    if not picked:
        return ScoreOutcome(None, None, 0.0, None)

    right_picks = picked & targets
    wrong_picks = picked - targets
    denom = max(1, len(visible_targets | right_picks))
    gain = match_pts * (len(right_picks) / denom)
    loss = 0.5 * match_pts * len(wrong_picks)
    raw_pts = max(-match_pts, gain - loss)
    pts = round(raw_pts, 2) if (paid or raw_pts < 0.0) else 0.0

    if not wrong_picks and right_picks:
        return ScoreOutcome(True, None, pts, True)
    if raw_pts <= 1e-9:
        return ScoreOutcome(False, None, pts, False)
    return ScoreOutcome(None, None, pts, None)


def picker_grid_outcome(
    picked_slots,
    target_slots,
    *,
    not_visible_slots=(),
    consensus_not_visible_slots=(),
    none_match=False,
    good_share=0.75,
):
    """
    Classify one answered Morphology Picker grid as ``"good"``, ``"poor"``, or ``None`` (neutral)
    for adaptive grid-size scaling (4 -> 6 -> 9), mirroring ``game_grid_ladder.outcome``.
    """
    targets = {int(s) for s in (target_slots or ())}
    nv = {int(s) for s in (not_visible_slots or ())}
    cons_nv = {int(s) for s in (consensus_not_visible_slots or ())}
    visible_targets = targets - (nv | cons_nv)
    picked = {int(s) for s in (picked_slots or ())} - nv

    if none_match:
        return None if not visible_targets else "poor"
    if not picked:
        return None

    right = len(picked & targets)
    wrong = len(picked - targets)
    denom = max(1, len(visible_targets | (picked & targets)))
    net = (right / denom) - 0.5 * wrong
    if wrong == 0 and right > 0 and right + 1e-9 >= float(good_share) * denom:
        return "good"
    if right == 0 or (wrong > 0 and net <= 1e-9):
        return "poor"
    return None


def compute_picker_step(outcomes, *, up_after=2, start_step=1):
    """
    Compute the player's current 1-based Morphology Picker difficulty step (1=4 tiles, 2=6 tiles, 3=9 tiles)
    from a chronological sequence of ``picker_grid_outcome`` values. Steps up after ``up_after`` good grids
    in a row and down 1 step on a poor grid, strictly capped at ``PICKER_MAX_STEP`` (9 tiles).
    """
    need = max(1, int(up_after))
    step = max(1, min(PICKER_MAX_STEP, int(start_step)))
    good_run = 0
    for out in outcomes or ():
        if out == "poor":
            step = max(1, step - 1)
            good_run = 0
        elif out == "good":
            good_run += 1
            if good_run >= need:
                good_run = 0
                step = min(PICKER_MAX_STEP, step + 1)
    return step


def reliable(recent, grace, share):
    """Whether a Morphology player's answers earn points and their flags are sent immediately."""
    return len(recent) < grace or sum(1 for one in recent if one) + 1e-9 >= share * len(recent)


def proven(checks, right, least, accuracy):
    """Whether a player has proven enough accuracy for their pins to promote consensus."""
    return checks >= least and right + 1e-9 >= accuracy * checks
