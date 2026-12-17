"""
Pure rules for the Orientation game (beetle view-angle classification).

No database imports here so every normalization, scoring, reliability, and consensus rule
is fast, deterministic, and unit-testable in isolation.
"""
import re
from collections import Counter, namedtuple

# Canonical orientation choices in display order: (key, label, short_hint).
# Keyboard shortcuts 1-8 map directly to this order.
ORIENTATIONS = (
    ("dorsal", "Dorsal", "Top view (back of the beetle)"),
    ("lateral", "Lateral", "Side profile view"),
    ("ventral", "Ventral", "Underside / belly view"),
    ("frontal", "Frontal", "Head-on / face view"),
    ("posterior", "Posterior", "Rear / declivity view"),
    ("oblique", "Oblique", "Angled 3/4 view"),
    ("label", "Specimen label", "Pinned paper label, not a beetle"),
    ("unclear", "Unclear", "Too blurry, partial, or cannot tell"),
)

ORIENTATION_KEYS = tuple(key for key, _, _ in ORIENTATIONS)
ORIENTATION_LABELS = {key: label for key, label, _ in ORIENTATIONS}
ORIENTATION_HINTS = {key: hint for key, _, hint in ORIENTATIONS}

UNCLEAR = "unclear"
SKIP = "skip"

# Orientations that can be proposed to curators or written to Beetles.aspect (excludes "unclear").
PROPAGATABLE_ORIENTATIONS = tuple(key for key in ORIENTATION_KEYS if key != UNCLEAR)
_PROPAGATABLE_SET = frozenset(PROPAGATABLE_ORIENTATIONS)

JUDGED = ORIENTATION_KEYS
VALID_CHOICES = frozenset(ORIENTATION_KEYS) | {SKIP}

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

# Regex patterns for canonical_orientation(), evaluated from most specific to most general
# so compound angles ("dorso-lateral", "3/4") map to "oblique" rather than "dorsal" or "lateral".
_OBLIQUE_RE = re.compile(
    r"(?:dorso[\s\-/]*lateral|ventro[\s\-/]*lateral|antero[\s\-/]*lateral|postero[\s\-/]*lateral"
    r"|latero[\s\-/]*dorsal|latero[\s\-/]*ventral|oblique|three[\s\-]*quarter|3\s*/\s*4|angled)",
    re.I,
)
_LABEL_RE = re.compile(r"\blabels?\b", re.I)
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


def canonical_orientation(raw_aspect):
    """
    Normalize a free-text ``Beetles.aspect`` string into a canonical orientation key,
    or ``""`` when blank or unrecognized.

    Compound angles such as "dorso-lateral", "dorsolateral", "oblique", or "3/4" map to
    ``"oblique"`` before single-plane terms are checked.
    """
    if not raw_aspect:
        return ""
    text = re.sub(r"\s+", " ", str(raw_aspect).strip().lower())
    if not text:
        return ""
    if text in _PROPAGATABLE_SET:
        return text
    if _OBLIQUE_RE.search(text):
        return "oblique"
    if _LABEL_RE.search(text):
        return "label"
    # Multiple distinct cardinal planes in one string (e.g. "dorsal / lateral") are angled/ambiguous.
    hits = []
    for key, pattern in (
        ("dorsal", _DORSAL_RE),
        ("lateral", _LATERAL_RE),
        ("ventral", _VENTRAL_RE),
        ("frontal", _FRONTAL_RE),
        ("posterior", _POSTERIOR_RE),
    ):
        if pattern.search(text):
            hits.append(key)
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        return "oblique"
    return ""


def orientation_label(key):
    """Human-readable label for a canonical orientation key."""
    return ORIENTATION_LABELS.get(key, key or "")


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
):
    """
    Score one Orientation answer deterministically.

    Rules:
    - Skip or blank: (None, 0.0)
    - Unclear: (None, 0.0), never penalizes cautious calls
    - Gold check (``kind == "check"``): +2.0 on match, -4.5 on miss (tunable)
    - Settled check (``kind == "settled"``): +2.0 on match, 0 on miss (tunable)
    - Open vote (``kind == "open"``): +1.0 base, plus +1.5 consensus bonus once settled in agreement (tunable)
    """
    if not choice or choice == SKIP or choice not in VALID_CHOICES:
        return ScoreOutcome(None, SKIP_POINTS)
    if choice == UNCLEAR:
        return ScoreOutcome(None, UNCLEAR_POINTS)

    if kind == KIND_CHECK:
        target = expected or settled_aspect
        if target:
            ok = choice == target
            return ScoreOutcome(ok, round(float(check_correct) if ok else float(check_wrong), 2))
        return ScoreOutcome(None, round(float(open_vote), 2))

    if kind == KIND_SETTLED:
        target = expected or settled_aspect
        if target:
            ok = choice == target
            return ScoreOutcome(ok, round(float(check_correct) if ok else 0.0, 2))
        return ScoreOutcome(None, round(float(open_vote), 2))

    # KIND_OPEN
    base = float(open_vote)
    if settled_aspect and settled_aspect in _PROPAGATABLE_SET:
        ok = choice == settled_aspect
        pts = base + (float(consensus_bonus) if ok else 0.0)
        return ScoreOutcome(ok, round(pts, 2))
    return ScoreOutcome(None, round(base, 2))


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
        if choice in JUDGED:
            latest[pid] = (choice, bool(reliable_flag), bool(proven_flag))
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
