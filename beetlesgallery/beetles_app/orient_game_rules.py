"""
Pure rules for the Orientation game (beetle view-angle classification).

No database imports here so every normalization, scoring, reliability, and consensus rule
is fast, deterministic, and unit-testable in isolation.
"""
import re
from collections import Counter, namedtuple
from itertools import combinations

from . import game_agreement

# Five cardinal photography angles in natural display order.
CARDINAL_KEYS = ("dorsal", "lateral", "ventral", "frontal", "posterior")
CARDINAL_SET = frozenset(CARDINAL_KEYS)
CARDINAL_ORDER = {key: idx for idx, key in enumerate(CARDINAL_KEYS)}

# Physically incompatible opposite views (cannot both be seen from a single camera angle).
OPPOSITE_PAIRS = frozenset((
    frozenset(("dorsal", "ventral")),
    frozenset(("frontal", "posterior")),
))


def _build_tilted_combinations():
    pairs = []
    triples = []
    for size, bucket in ((2, pairs), (3, triples)):
        for combo in combinations(CARDINAL_KEYS, size):
            subset = frozenset(combo)
            if any(opp <= subset for opp in OPPOSITE_PAIRS):
                continue
            bucket.append("+".join(sorted(combo)))
    return tuple(sorted(pairs) + sorted(triples))


# All 12 canonical tilted combinations (8 non-opposite pairs + 4 non-opposite triples),
# stored as alphabetically sorted "+"-joined cardinal keys.
TILTED_COMBINATIONS = _build_tilted_combinations()
TILTED_SET = frozenset(TILTED_COMBINATIONS)

# Legacy single-key fallback kept for backward compatibility with existing DB rows and unspecified free text.
LEGACY_KEYS = ("oblique",)
TILTED_UI_KEY = "tilted"
TILTED_LABEL = "Tilted"
TILTED_HINT = "Angled view between 2 or 3 views"

# Selectable orientation options in display order: (key, label, short_hint).
# Keyboard shortcuts 1-6 map directly to this order; 1 to 3 non-opposite cardinal angles can be ticked directly.
ORIENTATIONS = (
    ("dorsal", "Dorsal", "Top view (back of the beetle)"),
    ("lateral", "Lateral", "Side profile view"),
    ("ventral", "Ventral", "Underside / belly view"),
    ("frontal", "Frontal", "Head-on / face view"),
    ("posterior", "Posterior", "Rear / declivity view"),
    ("unclear", "Unclear", ""),
)

# Historical non-beetle keys removed from active Aspect play (players use Flag instead),
# retained for rendering legacy DB rows and curator metadata without crashing.
NON_BEETLE_KEYS = frozenset(("label", "not_a_beetle"))

ORIENTATION_KEYS = tuple(key for key, _, _ in ORIENTATIONS)
ORIENTATION_LABELS = {
    **{key: label for key, label, _ in ORIENTATIONS},
    "label": "Not a beetle",
    "not_a_beetle": "Not a beetle",
    TILTED_UI_KEY: TILTED_LABEL,
}
ORIENTATION_HINTS = {
    **{key: hint for key, _, hint in ORIENTATIONS},
    "label": "",
    "not_a_beetle": "",
    TILTED_UI_KEY: TILTED_HINT,
}

UNCLEAR = "unclear"
SKIP = "skip"

# Orientations that can be proposed to curators or written to Beetles.aspect (excludes "unclear" and bare UI "tilted").
PROPAGATABLE_ORIENTATIONS = CARDINAL_KEYS + TILTED_COMBINATIONS + LEGACY_KEYS + ("label",)
_PROPAGATABLE_SET = frozenset(PROPAGATABLE_ORIENTATIONS)

JUDGED = PROPAGATABLE_ORIENTATIONS + (UNCLEAR,)
_JUDGED_SET = frozenset(JUDGED)
VALID_CHOICES = _JUDGED_SET | {SKIP}
PLAYABLE_CHOICES = VALID_CHOICES - NON_BEETLE_KEYS

# Question kinds (mirrored with OrientGameAnswer.Kind)
KIND_CHECK = "check"
KIND_SETTLED = "settled"
KIND_OPEN = "open"

# Scoring constants (default values; tunable via GAME_POINTS_ORIENT_* settings)
# Calibrated for the easiest L1 game (~2 to 4 s/click) with the 70% confidence rule so blind clicking loses points.
CHECK_CORRECT_POINTS = 2.0
CHECK_WRONG_POINTS = -4.5
OPEN_VOTE_POINTS = 1.0
CONSENSUS_BONUS_POINTS = 1.5
UNCLEAR_POINTS = 0.0
SKIP_POINTS = 0.0

# Reliability, proven-expert, consensus, and beginner-only thresholds
PROVEN_MIN_CHECKS = 8
PROVEN_ACCURACY = 0.85
RELIABLE_GRACE = 5
RELIABLE_ACCURACY = 0.75
MIN_AGREE = 3
MIN_SUPPORT = 0.75
AUTO_APPLY_MIN_EXPERTS = 2
AUTO_APPLY_SUPPORT = 1.0
BEGINNER_MAX_LEVEL = 4

# Compound anatomical prefixes & single-plane regexes for canonical_orientation().
_AXIS_MORPHEME_MAP = {
    "dorso": "dorsal",
    "dorsal": "dorsal",
    "ventro": "ventral",
    "ventral": "ventral",
    "latero": "lateral",
    "lateral": "lateral",
    "antero": "frontal",
    "fronto": "frontal",
    "frontal": "frontal",
    "anterior": "frontal",
    "postero": "posterior",
    "caudo": "posterior",
    "posterior": "posterior",
    "caudal": "posterior",
}
_COMPOUND_AXIS_RE = re.compile(
    r"\b((?:dorso|ventro|latero|antero|fronto|postero|caudo)[\s\-/+]*"
    r"(?:(?:dorso|ventro|latero|antero|fronto|postero|caudo)[\s\-/+]*)?"
    r"(?:dorsal|ventral|lateral|frontal|anterior|posterior|caudal))\b",
    re.I,
)
_AXIS_MORPHEME_RE = re.compile(
    r"(dorso|dorsal|ventro|ventral|latero|lateral|antero|fronto|frontal|anterior|postero|caudo|posterior|caudal)",
    re.I,
)
_GENERIC_OBLIQUE_RE = re.compile(r"(?:\b(?:oblique|tilted|three[\s\-]*quarter|angled)\b|3\s*/\s*4)", re.I)
_LABEL_RE = re.compile(r"\b(?:labels?|not[\s_]+a[\s_]+beetle)\b", re.I)
_DORSAL_RE = re.compile(r"\b(?:dorsal|top|above)\b", re.I)
_LATERAL_RE = re.compile(r"\b(?:lateral|side|profile)\b", re.I)
_VENTRAL_RE = re.compile(r"\b(?:ventral|underside|bottom|belly)\b", re.I)
_FRONTAL_RE = re.compile(r"\b(?:frontal|front|anterior|face|head[\s\-]*on)\b", re.I)
_POSTERIOR_RE = re.compile(r"\b(?:posterior|caudal|rear|declivity)\b", re.I)

ScoreOutcome = namedtuple("ScoreOutcome", ["correct", "points"])
ConsensusVerdict = namedtuple(
    "ConsensusVerdict",
    [
        "aspect",
        "label",
        "support",
        "answers",
        "reliable_answers",
        "agree_reliable",
        "expert_answers",
        "proven",
        "settled",
        "auto_apply",
    ],
)


def is_valid_tilted_combo(views):
    """True iff ``views`` consists of 2 or 3 unique cardinal views containing no opposite pair."""
    if not views or isinstance(views, (str, bytes)):
        return False
    clean = [str(v or "").strip().lower() for v in views]
    if any(v not in CARDINAL_SET for v in clean):
        return False
    unique = frozenset(clean)
    if len(unique) not in (2, 3) or len(unique) != len(clean):
        return False
    return not any(opp <= unique for opp in OPPOSITE_PAIRS)


def make_tilted_key(views):
    """Build the canonical alphabetically sorted '+'-joined tilted key, or '' if invalid."""
    if not views or isinstance(views, (str, bytes)):
        return ""
    clean = [str(v or "").strip().lower() for v in views]
    if not is_valid_tilted_combo(clean):
        return ""
    return "+".join(sorted(clean))


def view_set(key):
    """Return the frozenset of cardinal views represented by ``key`` (empty for label, unclear, oblique, etc.)."""
    clean = str(key or "").strip().lower()
    if not clean:
        return frozenset()
    if clean in CARDINAL_SET:
        return frozenset((clean,))
    if clean in TILTED_SET:
        return frozenset(clean.split("+"))
    if "+" in clean:
        canon = make_tilted_key([p.strip() for p in clean.split("+")])
        if canon:
            return frozenset(canon.split("+"))
    return frozenset()


def is_tilted_key(key):
    """True for any of the 12 canonical compound tilted keys or legacy ``'oblique'``."""
    clean = str(key or "").strip().lower()
    if not clean:
        return False
    if clean in TILTED_SET or clean == "oblique":
        return True
    if "+" in clean:
        return bool(make_tilted_key([p.strip() for p in clean.split("+")]))
    return False


def normalize_choice(raw_choice):
    """Normalize a submitted game or curator orientation choice into a canonical VALID_CHOICES key, or ''."""
    clean = str(raw_choice or "").strip().lower()
    if not clean:
        return ""
    if clean == "not_a_beetle":
        return "label"
    if clean in VALID_CHOICES:
        return clean
    if "+" in clean:
        parts = [p.strip() for p in clean.split("+") if p.strip()]
        tilted = make_tilted_key(parts)
        if tilted:
            return tilted
    return ""


def canonical_orientation(raw_aspect):
    """
    Normalize a free-text ``Beetles.aspect`` string into a canonical propagatable orientation key,
    or ``""`` when blank or unrecognized.

    Specific compound angles such as "dorso-lateral", "dorsolateral", "ventro-lateral",
    "dorsal / lateral", or "dorsal + lateral + posterior" map to their exact canonical compound key
    (e.g. ``"dorsal+lateral"``). Generic unspecified terms ("oblique", "tilted", "3/4", "angled")
    and impossible opposite-pair combinations fall back to legacy ``"oblique"``.
    """
    if not raw_aspect:
        return ""
    text = re.sub(r"\s+", " ", str(raw_aspect).strip().lower())
    if not text:
        return ""
    if text in _PROPAGATABLE_SET:
        return text
    if "+" in text and not _LABEL_RE.search(text):
        direct_parts = [p.strip() for p in text.replace("tilted:", "").split("+") if p.strip()]
        if len(direct_parts) >= 2 and all(p in CARDINAL_SET for p in direct_parts):
            return make_tilted_key(direct_parts) or "oblique"

    hits = set()
    for match in _COMPOUND_AXIS_RE.finditer(text):
        for token in _AXIS_MORPHEME_RE.findall(match.group(1)):
            mapped = _AXIS_MORPHEME_MAP.get(token.lower())
            if mapped:
                hits.add(mapped)

    for key, pattern in (
        ("dorsal", _DORSAL_RE),
        ("lateral", _LATERAL_RE),
        ("ventral", _VENTRAL_RE),
        ("frontal", _FRONTAL_RE),
        ("posterior", _POSTERIOR_RE),
    ):
        if pattern.search(text):
            hits.add(key)

    if len(hits) >= 2:
        return make_tilted_key(sorted(hits)) or "oblique"
    if _GENERIC_OBLIQUE_RE.search(text):
        return "oblique"
    if _LABEL_RE.search(text):
        return "label"
    if len(hits) == 1:
        return next(iter(hits))
    return ""


def orientation_label(key):
    """Human-readable label for a canonical orientation key (displaying tilted axes in natural order)."""
    clean = str(key or "").strip().lower()
    if not clean:
        return ""
    if clean in ORIENTATION_LABELS:
        return ORIENTATION_LABELS[clean]
    if clean == "oblique":
        return "Tilted (unspecified)"
    views = view_set(clean)
    if len(views) >= 2:
        ordered = sorted(views, key=lambda v: CARDINAL_ORDER[v])
        return "Tilted: " + " + ".join(ORIENTATION_LABELS[v] for v in ordered)
    return key or ""


def orientation_hint(key):
    """Short hint for a canonical orientation key."""
    return ORIENTATION_HINTS.get(key, "")


def is_propagatable(key):
    """True if ``key`` is a concrete orientation that can be proposed or saved to Beetles.aspect."""
    return key in _PROPAGATABLE_SET


def is_proven(checks, checks_right, min_checks=PROVEN_MIN_CHECKS, min_accuracy=PROVEN_ACCURACY):
    """Whether a player has proven reliable enough on known-orientation checks to be an Orientation expert."""
    return checks >= min_checks and checks_right + 1e-9 >= min_accuracy * checks


def is_reliable(checks, checks_right, grace=RELIABLE_GRACE, min_accuracy=RELIABLE_ACCURACY):
    """
    Whether a player's orientation votes count toward community consensus.
    New players start trusted during their first ``grace`` checks so consensus can build immediately,
    then must maintain at least ``min_accuracy`` on checks.
    """
    if checks < grace:
        return True
    return checks_right + 1e-9 >= min_accuracy * checks


def angle_overlap(choice, target):
    """
    Fractional view overlap in [0.0, 1.0] between a player's ``choice`` and the ``target`` orientation.

    - Exact match: 1.0
    - Legacy ``"oblique"`` target vs any specific compound tilted choice: 1.0 (never penalize specificity)
    - Legacy ``"oblique"`` choice vs a specific compound tilted target: 0.5 (fair partial credit)
    - Cardinal / compound tilted pairs: Jaccard overlap ``|A & B| / |A | B|``
    - Non-view choices (e.g. ``"label"`` vs cardinal): 0.0
    """
    c = normalize_choice(choice) or str(choice or "").strip().lower()
    t = normalize_choice(target) or str(target or "").strip().lower()
    if not c or not t:
        return 0.0
    if c == t:
        return 1.0
    if t == "oblique" and c in TILTED_SET:
        return 1.0
    if c == "oblique" and t in TILTED_SET:
        return 0.5
    a = view_set(c)
    b = view_set(t)
    if a and b:
        return len(a & b) / len(a | b)
    return 0.0


def answer_verdict(choice, target, kind=KIND_CHECK):
    """Return ``'right'``, ``'partly'``, ``'wrong'``, ``'open'``, ``'unclear'``, or ``'skip'``."""
    c = normalize_choice(choice) or str(choice or "").strip().lower()
    if not c or c == SKIP:
        return "skip"
    if c == UNCLEAR:
        return "unclear"
    t = normalize_choice(target) or str(target or "").strip().lower()
    if not t:
        return "open"
    overlap = angle_overlap(c, t)
    if overlap >= 1.0:
        return "right"
    if overlap > 0.0:
        return "partly"
    return "wrong"


def partly_verdict_color(overlap):
    """Green-grey gradient HSL color interpolated by ``overlap`` in (0, 1); never orange."""
    frac = max(0.0, min(1.0, float(overlap or 0.0)))
    sat = round(10 + 61 * frac)
    light = round(54 - 9 * frac)
    return f"hsl(142, {sat}%, {light}%)"


def peer_agreement_weights(choice, peer_votes):
    """
    Compute weighted ``(agree, disagree)`` for ``choice`` against an iterable of
    ``(other_choice, weight)`` tuples from other distinct players.
    Uses ``angle_overlap`` so tilted compound angles earn proportional agreement.
    """
    clean = normalize_choice(choice)
    if not clean or clean not in _PROPAGATABLE_SET:
        return 0.0, 0.0
    agree = 0.0
    disagree = 0.0
    for other_choice, weight in peer_votes or ():
        w = max(0.0, float(weight or 0.0))
        if w <= 1e-12:
            continue
        other = normalize_choice(other_choice)
        if not other or other not in _PROPAGATABLE_SET:
            continue
        ov = angle_overlap(clean, other)
        agree += w * ov
        disagree += w * (1.0 - ov)
    return agree, disagree


def score_answer(
    kind,
    expected,
    choice,
    *,
    settled_aspect="",
    check_correct=CHECK_CORRECT_POINTS,
    check_wrong=CHECK_WRONG_POINTS,
    open_vote=OPEN_VOTE_POINTS,
    consensus_bonus=CONSENSUS_BONUS_POINTS,
    peer_agree=0.0,
    peer_disagree=0.0,
    consensus_cap=game_agreement.DEFAULT_AGREEMENT_CAP,
):
    """
    Score one Orientation answer deterministically, with proportional partial credit for overlapping views.

    Rules:
    - Skip or blank: (None, 0.0)
    - Unclear: (None, 0.0), never penalizes cautious calls
    - Gold check (``kind == "check"``):
      - full overlap (1.0): (True, +check_correct)
      - partial overlap (0 < overlap < 1): (True if overlap >= 0.5 else None, round(check_correct * overlap, 2))
      - zero overlap (0.0): (False, check_wrong)
    - Settled check (``kind == "settled"``):
      - full overlap (1.0): (True, +check_correct)
      - partial overlap: (True if overlap >= 0.5 else None, round(check_correct * overlap, 2))
      - zero overlap: (False, 0.0)
    - Open vote (``kind == "open"``):
      - +open_vote base, plus consensus_bonus * overlap once settled
    """
    clean_choice = normalize_choice(choice)
    if not clean_choice or clean_choice == SKIP:
        return ScoreOutcome(None, SKIP_POINTS)
    if clean_choice == UNCLEAR:
        return ScoreOutcome(None, UNCLEAR_POINTS)

    if kind == KIND_CHECK:
        target = expected or settled_aspect
        if target:
            overlap = angle_overlap(clean_choice, target)
            if overlap >= 1.0:
                return ScoreOutcome(True, round(float(check_correct), 2))
            if overlap > 0.0:
                return ScoreOutcome(True if overlap >= 0.5 else None, round(float(check_correct) * overlap, 2))
            return ScoreOutcome(False, round(float(check_wrong), 2))
        return ScoreOutcome(None, round(float(open_vote), 2))

    if kind == KIND_SETTLED:
        target = expected or settled_aspect
        if target:
            overlap = angle_overlap(clean_choice, target)
            if overlap >= 1.0:
                return ScoreOutcome(True, round(float(check_correct), 2))
            if overlap > 0.0:
                return ScoreOutcome(True if overlap >= 0.5 else None, round(float(check_correct) * overlap, 2))
            return ScoreOutcome(False, 0.0)
        return ScoreOutcome(None, round(float(open_vote), 2))

    # KIND_OPEN
    base = float(open_vote)
    if settled_aspect and settled_aspect in _PROPAGATABLE_SET:
        overlap = angle_overlap(clean_choice, settled_aspect)
        if overlap >= 1.0:
            return ScoreOutcome(True, round(base + float(consensus_bonus), 2))
        if overlap > 0.0:
            return ScoreOutcome(True if overlap >= 0.5 else None, round(base + float(consensus_bonus) * overlap, 2))
        return ScoreOutcome(False, round(base, 2))
    early = game_agreement.agreement_credit(
        consensus_bonus,
        peer_agree,
        peer_disagree,
        cap=consensus_cap,
    )
    return ScoreOutcome(None, round(base + early, 2))


def evaluate_consensus(
    votes,
    *,
    min_agree=MIN_AGREE,
    min_support=MIN_SUPPORT,
    auto_min_experts=AUTO_APPLY_MIN_EXPERTS,
):
    """
    Evaluate consensus for one ROI from an iterable of ``(player_id, choice, reliable, proven)`` tuples
    (ordered chronologically; the latest judged choice per player wins).

    Returns ``ConsensusVerdict`` or ``None`` if there are no judged votes.
    Settling paths:
    1. Proven-expert unanimous path: at least ``auto_min_experts`` (2) proven players voted and 100% of
       proven players chose the same propagatable orientation (sets ``proven=True``, ``settled=True``, ``auto_apply=True``).
    2. Reliable-player consensus path: among reliable players, the top propagatable orientation has at
       least ``min_agree`` (3) agreeing votes and at least ``min_support`` (75%) share of reliable votes
       (sets ``settled=True``).
    """
    latest = {}
    for pid, choice, reliable_flag, proven_flag in votes:
        norm = normalize_choice(choice)
        if norm in _JUDGED_SET:
            latest[pid] = (norm, bool(reliable_flag), bool(proven_flag))
    if not latest:
        return None

    total_answers = len(latest)
    reliable_choices = [choice for choice, rel, prov in latest.values() if rel or prov]
    expert_choices = [choice for choice, _, prov in latest.values() if prov]

    expert_answers = len(expert_choices)
    expert_unanimous = (
        expert_answers >= auto_min_experts
        and len(set(expert_choices)) == 1
        and expert_choices[0] in _PROPAGATABLE_SET
    )

    if expert_unanimous:
        aspect = expert_choices[0]
        rel_total = len(reliable_choices)
        rel_agree = sum(1 for c in reliable_choices if c == aspect)
        support = round(rel_agree / rel_total, 4) if rel_total else 1.0
        return ConsensusVerdict(
            aspect=aspect,
            label=orientation_label(aspect),
            support=support,
            answers=total_answers,
            reliable_answers=rel_total,
            agree_reliable=rel_agree,
            expert_answers=expert_answers,
            proven=True,
            settled=True,
            auto_apply=True,
        )

    if not reliable_choices:
        return None

    rel_counts = Counter(c for c in reliable_choices if c in _PROPAGATABLE_SET)
    if not rel_counts:
        return None

    # Pick top propagatable choice; break ties only when clearly uncontested (a tie cannot pass 75% anyway).
    top_aspect, top_agree = rel_counts.most_common(1)[0]
    rel_total = len(reliable_choices)
    support = round(top_agree / rel_total, 4)
    settled = top_agree >= min_agree and (top_agree + 1e-9 >= min_support * rel_total)
    # Mark proven if at least one proven player agrees and no proven player disagrees.
    expert_backing = (
        expert_answers >= 1
        and all(c == top_aspect for c in expert_choices)
    )
    return ConsensusVerdict(
        aspect=top_aspect,
        label=orientation_label(top_aspect),
        support=support,
        answers=total_answers,
        reliable_answers=rel_total,
        agree_reliable=top_agree,
        expert_answers=expert_answers,
        proven=expert_backing,
        settled=settled,
        auto_apply=False,
    )
