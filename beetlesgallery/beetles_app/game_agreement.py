"""
Shared agreement-based crediting and smooth red-to-grey-to-green verdict gradient
for all 8 game modes (zero database imports, deterministic, unit-testable in isolation).

Conventions:
- Signed peer agreement balance ``c = (agree - disagree) / (agree + disagree + prior)`` in ``(-1, 1)``,
  matching ``game_scoring.agreement()`` and ``game_scoring._grid_agreement()``.
- Normalized agreement / quality score in ``[0.0, 1.0]``:
  - ``0.0`` = full disagreement or fully wrong -> vibrant red ``hsl(0, 84%, 60%)``
  - ``0.5`` = balanced / neutral / split -> pure neutral grey ``hsl(142, 0%, 53%)``
  - ``1.0`` = full agreement or fully right -> vibrant green ``hsl(142, 71%, 45%)``
  - ``None`` = no peers / not scored yet -> empty string (CSS neutral grey ``#9ca3af``)
- Never orange (hues strictly limited to ``0`` and ``142``).
- Unchecked / unsettled agreement credit is always ``>= 0.0`` (never penalizes unverified items)
  and strictly capped at ``cap * bonus`` (default ``0.6``, matching ``GAME_POINTS_CONSENSUS_CAP``).
"""
import math

DEFAULT_AGREEMENT_CAP = 0.6
RED_HUE = 0
GREEN_HUE = 142

VIBRANT_GREEN = "hsl(142, 71%, 45%)"
VIBRANT_RED = "hsl(0, 84%, 60%)"
NEUTRAL_GREY = "hsl(142, 0%, 53%)"

# Exact Naming depth saturation tables (mirroring game_play.html NAMING_GREEN_BY_DEPTH / NAMING_RED_BY_DEPTH).
NAMING_GREEN_BY_DEPTH = (
    "hsl(142, 13%, 51%)",  # 0: subfamily (most grey-green)
    "hsl(142, 26%, 47%)",  # 1: tribe (muted grey-green)
    "hsl(142, 46%, 43%)",  # 2: genus (medium-vibrant green)
    "hsl(142, 76%, 38%)",  # 3: species (most vibrant green)
)
NAMING_RED_BY_DEPTH = (
    "hsl(0, 82%, 52%)",    # 0: wrong at subfamily (fully vibrant red)
    "hsl(0, 56%, 50%)",    # 1: wrong at tribe (strong red)
    "hsl(0, 32%, 51%)",    # 2: wrong at genus (muted red)
    "hsl(0, 16%, 53%)",    # 3: wrong only at species (most grey-reddish)
)
_RANK_ORDER = ("subfamily", "tribe", "genus", "species")
_RANK_WEIGHTS = {"subfamily": 1.0, "tribe": 2.0, "genus": 4.0, "species": 8.0}


def agreement_balance(agree, disagree, prior=1.0):
    """
    Laplace-smoothed signed agreement balance ``c`` in ``(-1.0, 1.0)``:
    ``(agree - disagree) / (agree + disagree + prior)``.
    Returns ``0.0`` when there are no peer votes.
    """
    pos = max(0.0, float(agree or 0.0))
    neg = max(0.0, float(disagree or 0.0))
    total = pos + neg
    if total <= 1e-12:
        return 0.0
    p = max(0.0, float(prior))
    denom = total + p
    if denom <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, (pos - neg) / denom))


def agreement_score_from_balance(balance):
    """Map signed balance ``c`` in ``[-1.0, 1.0]`` to a normalized score in ``[0.0, 1.0]``."""
    if balance is None:
        return None
    clamped = max(-1.0, min(1.0, float(balance)))
    return round(0.5 + 0.5 * clamped, 4)


def agreement_score(agree, disagree, prior=1.0):
    """
    Normalized agreement score in ``[0.0, 1.0]`` from weighted peer agreement/disagreement,
    or ``None`` when no peers have weighed in yet.
    """
    pos = max(0.0, float(agree or 0.0))
    neg = max(0.0, float(disagree or 0.0))
    if pos + neg <= 1e-12:
        return None
    return agreement_score_from_balance(agreement_balance(pos, neg, prior=prior))


def agreement_credit(bonus, agree, disagree, *, cap=DEFAULT_AGREEMENT_CAP, prior=1.0):
    """
    Progressive agreement credit for an unchecked or unsettled item:
    ``round(bonus * cap * max(0, balance), 2)``.
    Always non-negative and bounded above by ``cap * bonus``.
    """
    b = max(0.0, float(bonus or 0.0))
    c_cap = max(0.0, min(1.0, float(cap)))
    if b <= 1e-12 or c_cap <= 1e-12:
        return 0.0
    bal = agreement_balance(agree, disagree, prior=prior)
    if bal <= 0.0:
        return 0.0
    return round(b * c_cap * bal, 2)


def _round_pct(value):
    """Round half up to match JavaScript Math.round for identical Python and browser HSL output."""
    return int(math.floor(float(value) + 0.5))


def gradient_color(score):
    """
    Smooth red-to-grey-to-green HSL color for a normalized ``score`` in ``[0.0, 1.0]``.
    - ``0.0`` -> ``hsl(0, 84%, 60%)`` (vibrant red)
    - ``0.5`` -> ``hsl(142, 0%, 53%)`` (pure neutral grey, continuous across 0.5)
    - ``1.0`` -> ``hsl(142, 71%, 45%)`` (vibrant green)
    - ``None`` -> ``""`` (caller falls back to CSS neutral grey)
    """
    if score is None:
        return ""
    s = max(0.0, min(1.0, float(score)))
    if s >= 1.0 - 1e-9:
        return VIBRANT_GREEN
    if s <= 1e-9:
        return VIBRANT_RED
    if s >= 0.5:
        t = (s - 0.5) * 2.0
        sat = _round_pct(71 * t)
        light = _round_pct(53 - 8 * t)
        return f"hsl({GREEN_HUE}, {sat}%, {light}%)"
    t = (0.5 - s) * 2.0
    sat = _round_pct(84 * t)
    light = _round_pct(53 + 7 * t)
    return f"hsl({RED_HUE}, {sat}%, {light}%)"


def green_partial_color(fraction):
    """
    Smooth grey-green to vibrant green HSL color for zero-error partial matches
    (``fraction`` in ``[0.0, 1.0]``). Never orange.
    """
    frac = max(0.0, min(1.0, float(fraction or 0.0)))
    if frac >= 1.0 - 1e-9:
        return VIBRANT_GREEN
    sat = _round_pct(14 + 57 * frac)
    light = _round_pct(52 - 7 * frac)
    return f"hsl({GREEN_HUE}, {sat}%, {light}%)"


def grid_verdict_color(right, members, wrong=0):
    """
    Shared smooth red-to-grey-to-green HSL color for multi-select grids
    (Find Them All, multi-target Odd One Out, and Morphology Picker).
    Returns ``""`` when ``members <= 0``.
    """
    try:
        r = int(right)
        m = int(members)
        w = int(wrong or 0)
    except (TypeError, ValueError):
        return ""
    if m <= 0:
        return ""
    if r >= m and w == 0:
        return VIBRANT_GREEN
    if r <= 0:
        return VIBRANT_RED
    if w == 0 and r < m:
        return green_partial_color(r / m)
    missed = max(0, m - r)
    denom = 2 * r + w + missed
    f1 = (2 * r) / denom if denom > 0 else 0.0
    return gradient_color(f1)


def grid_f1_score(right, members, wrong=0):
    """Normalized F1-based accuracy score in ``[0.0, 1.0]`` for a multi-select grid, or ``None``."""
    try:
        r = int(right)
        m = int(members)
        w = int(wrong or 0)
    except (TypeError, ValueError):
        return None
    if m <= 0:
        return None
    if r >= m and w == 0:
        return 1.0
    if r <= 0:
        return 0.0
    missed = max(0, m - r)
    denom = 2 * r + w + missed
    return round((2 * r) / denom, 4) if denom > 0 else 0.0


def naming_truth_color(ranks):
    """
    Depth-based green/red HSL color for a validated Naming answer, matching ``namingVerdictColor``
    in ``game_play.html``. ``ranks`` may be a dict ``{rank: True/False/None}`` or a sequence of
    per-rank dicts with ``rank`` and ``state``/``status``/``correct``.
    """
    shallowest_wrong = -1
    deepest_right = -1
    if isinstance(ranks, dict):
        for idx, r in enumerate(_RANK_ORDER):
            val = ranks.get(r)
            if isinstance(val, dict):
                st = val.get("state", val.get("status"))
                is_wrong = st in ("wrong", "after") or val.get("correct") is False or val.get("wrong") is True
                is_right = st == "right" or val.get("correct") is True or val.get("right") is True
            else:
                is_wrong = val is False
                is_right = val is True
            if is_wrong:
                if shallowest_wrong == -1 or idx < shallowest_wrong:
                    shallowest_wrong = idx
            elif is_right:
                if idx > deepest_right:
                    deepest_right = idx
    elif ranks:
        for i, entry in enumerate(ranks):
            if not isinstance(entry, dict):
                continue
            r = entry.get("rank")
            idx = _RANK_ORDER.index(r) if r in _RANK_ORDER else i
            if idx < 0 or idx >= len(_RANK_ORDER):
                continue
            st = entry.get("state", entry.get("status"))
            is_wrong = st in ("wrong", "after") or entry.get("correct") is False or entry.get("wrong") is True
            is_right = st == "right" or entry.get("correct") is True or entry.get("right") is True
            if is_wrong:
                if shallowest_wrong == -1 or idx < shallowest_wrong:
                    shallowest_wrong = idx
            elif is_right:
                if idx > deepest_right:
                    deepest_right = idx
    if shallowest_wrong >= 0:
        return NAMING_RED_BY_DEPTH[shallowest_wrong]
    if deepest_right >= 0:
        return NAMING_GREEN_BY_DEPTH[deepest_right]
    return ""


def pair_truth_color(given_depth, truth_depth):
    """
    Smooth red-to-grey-to-green HSL color for a validated Similarity answer from
    ``given_depth`` and ``truth_depth`` in ``{-1, 0, 1, 2, 3}``
    (-1 = different subfamilies, 0 = same subfamily, 1 = same tribe, 2 = same genus, 3 = same species).
    """
    if given_depth is None or truth_depth is None:
        return ""
    g = int(given_depth)
    t = int(truth_depth)
    if g == t:
        return VIBRANT_GREEN
    if 0 <= g < t:
        # Cautious but true as far as it goes: green-grey scaling up by how close to the true rung
        return green_partial_color((g + 1) / (t + 1))
    if 0 <= t < g:
        # Claimed too close a relation: 1 step off = soft red-grey, 3 steps off = vibrant red
        steps = g - t
        score = max(0.0, 0.5 - 0.5 * (steps / 3.0))
        return gradient_color(score)
    # Opposite side of "different subfamilies" vs related: deeper miss -> stronger red
    steps = abs(g - t)
    score = max(0.0, 0.35 - 0.175 * (steps - 1))
    return gradient_color(score)


def morph_pin_truth_color(pin_x, pin_y, target_x, target_y, radius, pin_hit):
    """
    Smooth proximity-based red-to-grey-to-green HSL color for a settled Morphology Map pin.
    - Inside ``radius`` (hit): center -> vibrant green, rim -> medium-bright green.
    - Outside ``radius`` (miss): near miss -> muted red-grey, >=3x radius -> vibrant red.
    """
    if pin_hit is None:
        return ""
    if None not in (pin_x, pin_y, target_x, target_y) and radius and float(radius) > 0:
        try:
            dist = math.hypot(float(pin_x) - float(target_x), float(pin_y) - float(target_y))
            rad = float(radius)
        except (TypeError, ValueError):
            dist = None
            rad = None
        if dist is not None and rad:
            if pin_hit:
                closeness = max(0.0, min(1.0, 1.0 - dist / rad))
                return gradient_color(0.75 + 0.25 * closeness)
            overshoot = max(0.0, min(1.0, (dist - rad) / (2.0 * rad)))
            return gradient_color(0.35 * (1.0 - overshoot))
    return VIBRANT_GREEN if pin_hit else VIBRANT_RED


def _rank_entry_balance(agreement_map, reference_map):
    """
    Weighted signed agreement balance ``c`` in ``[-1.0, 1.0]`` from a single item's
    ``agreement`` ({rank: c}) and ``reference`` ({rank: {"match": bool, "weight": w}}) dicts,
    or ``None`` when neither carries any signal.
    """
    agr = agreement_map if isinstance(agreement_map, dict) else {}
    ref = reference_map if isinstance(reference_map, dict) else {}
    ranks = [r for r in _RANK_ORDER if r in agr or r in ref]
    if not ranks:
        ranks = sorted(set(agr) | set(ref))
    num = 0.0
    den = 0.0
    for r in ranks:
        c_raw = agr.get(r)
        has_c = isinstance(c_raw, (int, float)) and abs(float(c_raw)) > 1e-9
        c_val = max(-1.0, min(1.0, float(c_raw))) if has_c else 0.0
        r_info = ref.get(r) if isinstance(ref.get(r), dict) else None
        has_ref = False
        if r_info and isinstance(r_info.get("match"), bool):
            w = float(r_info.get("weight", 1.0) or 0.0)
            if w > 1e-9:
                has_ref = True
                ref_c = (w if r_info["match"] else -w) / (w + 1.0)
                if has_c:
                    c_val = max(c_val, ref_c) if r_info["match"] else min(c_val, ref_c)
                else:
                    c_val = ref_c
        if not has_c and not has_ref:
            continue
        rw = _RANK_WEIGHTS.get(r, 1.0)
        num += rw * c_val
        den += rw
    if den <= 1e-12:
        return None
    return max(-1.0, min(1.0, num / den))


def classic_agreement_score(detail, fallback_balance=None):
    """
    Compute the normalized agreement score in ``[0.0, 1.0]`` for an unvalidated Classic
    ``AnswerPoints.detail`` dict (covering Naming, Similarity, Odd One Out, and Find Them All),
    falling back to ``fallback_balance`` in ``[-1.0, 1.0]`` when qualified judges have not
    weighed in yet. Returns ``None`` when there is no peer or AI signal at all.
    """
    det = detail if isinstance(detail, dict) else {}
    votes = det.get("votes")
    if isinstance(votes, dict) and votes:
        balances = []
        for entry in votes.values():
            if not isinstance(entry, dict):
                continue
            bal = _rank_entry_balance(entry.get("agreement"), entry.get("reference"))
            if bal is not None:
                balances.append(bal)
        if balances:
            return agreement_score_from_balance(sum(balances) / len(balances))
    bal = _rank_entry_balance(det.get("agreement"), det.get("reference"))
    if bal is not None:
        return agreement_score_from_balance(bal)
    if fallback_balance is not None:
        return agreement_score_from_balance(fallback_balance)
    return None
