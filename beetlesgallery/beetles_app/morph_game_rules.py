"""
Pure rules for the Morphology game (docs/morph_game.md): visible-anatomy filtering, aspect preferences,
part-scaled pin tolerance radii, Weiszfeld geometric-median pin consensus, and scoring.

No database imports here so every rule is fast, deterministic, and unit-testable in isolation.
"""
import math
import re
from collections import namedtuple

from .orient_game_rules import canonical_orientation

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
    MATCH_BEETLE: "Morpho Pair",
}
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
    Accepts ``"pair"`` and ``"match_beetle"`` as aliases for Morpho Pair (``"match"``),
    and ``"check_photo"`` as an alias for Morphology Map (``"locate"``).
    """
    clean = canonical_part(raw_submode)
    if clean in ("locate", CHECK_PHOTO):
        return "locate"
    if clean in ("match", "pair", MATCH_BEETLE):
        return "match"
    return ""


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
    if orient in preferred_aspects(region, body_part):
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
    for idx, token in enumerate(prefs):
        if orient == token:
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

    # Retroactive bonus when an unsettled pin later settles in agreement with this player's pin
    retro_bonus = bonus if (not pin_check and has_pin and pin_hit is True) else 0.0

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


def score_match_beetle(choice, kind, *, paid=True, match_pts=MATCH_POINTS):
    """
    Score a ``match_beetle`` answer.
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


def reliable(recent, grace, share):
    """Whether a Morphology player's answers earn points and their flags are sent immediately."""
    return len(recent) < grace or sum(1 for one in recent if one) + 1e-9 >= share * len(recent)


def proven(checks, right, least, accuracy):
    """Whether a player has proven enough accuracy for their pins to promote consensus."""
    return checks >= least and right + 1e-9 >= accuracy * checks
