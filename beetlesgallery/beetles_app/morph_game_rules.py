"""
Pure rules for the Morphology game (docs/morph_game.md): visible-anatomy filtering, aspect preferences,
part-scaled pin tolerance radii, Weiszfeld geometric-median pin consensus, and scoring.

No database imports here so every rule is fast, deterministic, and unit-testable in isolation.
"""
import math
import re
from collections import namedtuple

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
REAL, SETTLED, SURE = "real", "settled", "sure"
MATCH, MISMATCH, WRONG_OPT, NOT_VISIBLE, SKIP = "match", "mismatch", "wrong_opt", "not_visible", "skip"
JUDGED = (MATCH, MISMATCH, WRONG_OPT, NOT_VISIBLE)
PINNED_CHOICES = (MATCH, MISMATCH, WRONG_OPT)

# Tolerance radii in ROI-normalized coordinates [0..1]
RADIUS_LARGE = 0.18
RADIUS_MEDIUM = 0.14
RADIUS_FINE = 0.10

_LARGE_PARTS = frozenset({"body", "whole body", "elytra", "elytron", "pronotum", "thorax", "abdomen"})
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

ConsensusResult = namedtuple("ConsensusResult", "settled not_visible x y spread inliers total")
ConsensusState = namedtuple("ConsensusState", "x y not_visible curator_verified settled", defaults=(None, None, False, False, False))
ScoreOutcome = namedtuple("ScoreOutcome", "right pin_hit points proof")


def canonical_part(body_part):
    """Canonical lowercase body part name with normalized whitespace."""
    return " ".join(str(body_part or "").strip().lower().split())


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


def preferred_aspects(region, group=""):
    """
    Ordered tuple of preferred Beetles.aspect tokens for photographing a given anatomical region/body part.
    First entries are preferred most strongly.
    """
    reg = canonical_part(region)
    grp = canonical_part(group)
    if "decliv" in grp:
        return ("posterior", "lateral", "dorsal")
    if reg in ("head", "antenna") or any(w in grp for w in ("frons", "head", "antenn", "epistom", "eye", "mandib", "clype")):
        return ("frontal", "anterior", "lateral", "dorsal")
    if reg in ("legs", "abdomen") or any(w in grp for w in ("leg", "tibia", "tars", "femur", "coxa", "abdom", "sternit", "ventrit")):
        return ("ventral", "lateral")
    return ("dorsal", "lateral")


def aspect_score(photo_aspect, region, group=""):
    """
    Higher score = better camera angle match for this trait. Returns 0 for unrecognised/blank aspects so they
    remain usable fallbacks after explicitly angle-matched photos.
    """
    asp = canonical_part(photo_aspect)
    if not asp:
        return 0
    prefs = preferred_aspects(region, group)
    for idx, token in enumerate(prefs):
        if token in asp:
            return len(prefs) - idx + 1
    return 0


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
    if not part and reg in ("body", "elytra", "thorax", "abdomen"):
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
    work=15.0,
    open_work=10.0,
    bonus=8.0,
    wrong_penalty=10.0,
):
    """
    Score a ``check_photo`` answer against the current consensus state (for initial scoring and rescoring alike).

    ``consensus`` is a ``ConsensusState(x, y, not_visible, curator_verified, settled)`` or None.
    When ``pin_only=True`` and ``pin_check=False`` (an open single-step anatomy pin on an unsettled photo),
    this NEVER grants ``right=True`` or ``proof=True``; it pays ``open_work`` upfront plus ``bonus`` if consensus
    later settles in agreement.
    Returns ``ScoreOutcome(right, pin_hit, points, proof)``.
    """
    work = float(work)
    open_work = float(open_work)
    bonus = float(bonus)
    wrong_penalty = float(wrong_penalty)
    if choice == SKIP or choice not in JUDGED:
        return ScoreOutcome(None, None, 0.0, None)

    has_settled = consensus is not None and bool(consensus.settled)
    settled_nv = has_settled and bool(consensus.not_visible)
    settled_xy = has_settled and not settled_nv and consensus.x is not None and consensus.y is not None

    if choice == NOT_VISIBLE:
        if settled_nv:
            pts = round(bonus, 2) if paid else 0.0
            return ScoreOutcome(True, True, pts, True if pin_check else None)
        if settled_xy:
            # Never harshly punish an unsure angle call even on a curator-verified gold photo
            is_curator = bool(consensus.curator_verified)
            return ScoreOutcome(False, False if (is_curator or pin_check) else None, 0.0, False if pin_check else None)
        return ScoreOutcome(None, None, 0.0, None)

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


def score_match_beetle(choice, kind, *, paid=True, match_pts=20.0):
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
