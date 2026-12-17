"""
How hard a beetle is compared with the others (#492), for points that follow it (game_scoring) and for the Scoring
page's distributions.

A beetle's difficulty (RoiDifficulty.value: 1 - IBBI-AI's confidence, else how often players get it wrong) becomes a
percentile among all playable beetles: 0 the easiest, 1 the hardest, 0.5 while it isn't known. The table behind it is
one grouped query (difficulty to 0.001, validated and not), kept for a few minutes.
"""
import math
import random
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Avg, Count, F, IntegerField, Q, Sum
from django.db.models.functions import Cast, Coalesce, Floor
from django.utils import timezone

from . import game
from .models import AnswerPoints, GameAnswer, PlayerScore

BINS = 1000   # difficulty is grouped to 0.001: plenty for a percentile, and a small table to keep
CACHE_KEY = "game:difficulty:histogram:v1"
UNKNOWN_PERCENTILE = 0.5


def _bin(value):
    return min(BINS, max(0, math.floor(value * BINS)))


def histogram():
    """
    {"validated": {bin: n}, "open": {bin: n}, "unknown": {"validated": n, "open": n}} over playable beetles, where
    bin is the difficulty times BINS, rounded down. Cached for GAME_DIFFICULTY_CACHE_SECONDS.
    """
    table = cache.get(CACHE_KEY)
    if table is not None:
        return table
    rows = (
        game.playable_rois()
        .annotate(v=Coalesce("difficulty__model_difficulty", "difficulty__game_difficulty"))
        .annotate(bin=Cast(Floor(F("v") * BINS), IntegerField()))
        .values("bbox_is_validated", "bin").annotate(n=Count("id"))
    )
    table = {"validated": {}, "open": {}, "unknown": {"validated": 0, "open": 0}}
    for row in rows:
        side = "validated" if row["bbox_is_validated"] else "open"
        if row["bin"] is None:
            table["unknown"][side] += row["n"]
        else:
            b = min(BINS, max(0, row["bin"]))
            table[side][b] = table[side].get(b, 0) + row["n"]
    cache.set(CACHE_KEY, table, game.game_setting("GAME_DIFFICULTY_CACHE_SECONDS", 600))
    return table


def forget():
    cache.delete(CACHE_KEY)


def _combined(table):
    counts = dict(table["validated"])
    for b, n in table["open"].items():
        counts[b] = counts.get(b, 0) + n
    return counts


def bin_percentile(b, counts, total):
    """The percentile of a difficulty bin: the share of beetles below it plus half of those in it (ties sit in the middle)."""
    if not total:
        return UNKNOWN_PERCENTILE
    below = sum(n for k, n in counts.items() if k < b)
    return (below + 0.5 * counts.get(b, 0)) / total


def percentile_of(value, table=None):
    """Where a difficulty value sits among the playable beetles' (0 to 1); 0.5 when unknown or nothing is known."""
    if value is None:
        return UNKNOWN_PERCENTILE
    counts = _combined(table or histogram())
    return bin_percentile(_bin(value), counts, sum(counts.values()))


def percentile(roi_id):
    """How hard this beetle is right now, as a percentile of the playable beetles (0.5 when unknown), to 3 places."""
    from .models import RoiDifficulty

    found = RoiDifficulty.objects.filter(roi_id=roi_id).first()
    return round(percentile_of(found.value if found else None), 3)


# ---------------------------------------------------------------------------
# The Scoring page's distributions: grouped in SQL, a handful of rows each
# ---------------------------------------------------------------------------
POINT_BINS = [(-10, "below −10"), (-2, "−10 to −2"), (2, "−2 to 2"), (10, "2 to 10"), (30, "10 to 30"), (None, "30 and up")]


def _bars(counts):
    """[{"count", "height"}] with heights in % of the tallest bar."""
    top = max(counts) if counts and max(counts) else 1
    return [{"count": c, "height": round(100 * c / top)} for c in counts]


def beetle_chart(table=None):
    """How hard the playable beetles are, in tenths, validated and not."""
    table = table or histogram()
    out = []
    for side, label in (("validated", "Validated"), ("open", "Not validated")):
        tenths = [0] * 10
        for b, n in table[side].items():
            tenths[min(9, b * 10 // BINS)] += n
        out.append({"label": label, "total": sum(tenths), "unknown": table["unknown"][side], "bars": _bars(tenths)})
    return out


def rating_chart():
    """Players' reliability (rating) in tenths, for players with at least one judged answer."""
    tenths = [0] * 10
    rows = (PlayerScore.objects.filter(judged__gt=0).annotate(t=Cast(Floor(F("rating") * 10), IntegerField()))
            .values("t").annotate(n=Count("pk")))
    for row in rows:
        tenths[min(9, max(0, row["t"] or 0))] += row["n"]
    return {"total": sum(tenths), "bars": _bars(tenths)}


def points_chart(days=30):
    """Points per answer in each game over the last ``days``: how many, the average, and how they spread."""
    from .game_levels import GAME_NAMES, GAMES

    bins, low = {}, None
    for i, (high, _) in enumerate(POINT_BINS):
        q = Q() if low is None else Q(points__gte=low)
        if high is not None:
            q &= Q(points__lt=high)
        bins[f"b{i}"] = Count("pk", filter=q)
        low = high
    since = timezone.now() - timedelta(days=days)
    rows = {
        row["answer__mode"]: row for row in
        AnswerPoints.objects.filter(answer__answered_at__gte=since).values("answer__mode")
        .annotate(n=Count("pk"), avg=Avg("points"), total=Sum("points"), lost=Count("pk", filter=Q(points__lt=0)), **bins)
    }
    out = []
    for key in GAMES:
        row = rows.get(key)
        if row is None:
            continue
        out.append({"game": GAME_NAMES[key], "answers": row["n"], "average": row["avg"], "total": row["total"],
                    "lost_share": row["lost"] / row["n"],
                    "bars": [dict(bar, label=label) for bar, (_, label) in
                             zip(_bars([row[f"b{i}"] for i in range(len(POINT_BINS))]), POINT_BINS)]})
    return out


def right_chart(table=None):
    """
    The share of answers right (Identification and Similarity, validated beetles, first sightings) by the beetle's
    difficulty decile now: falling bars mean the difficulty really predicts mistakes. Each decile also shows the
    points multiplier there (game_scoring.difficulty_multiplier at its middle).
    """
    from .game_scoring import SCALED_MODES, difficulty_multiplier

    table = table or histogram()
    counts = _combined(table)
    total = sum(counts.values())
    rows = (
        GameAnswer.objects.filter(mode__in=SCALED_MODES, is_retry=False, score_hold=False)
        .filter(Q(is_check=True) | Q(validated_later=True))
        .annotate(v=Coalesce("roi__difficulty__model_difficulty", "roi__difficulty__game_difficulty"))
        .filter(v__isnull=False)
        .annotate(bin=Cast(Floor(F("v") * BINS), IntegerField()))
        .values("bin").annotate(n=Count("id"), right=Count("id", filter=game.ANSWERED_RIGHT))
    )
    n, right = [0] * 10, [0] * 10
    for row in rows:
        d = min(9, int(10 * bin_percentile(min(BINS, max(0, row["bin"])), counts, total)))
        n[d] += row["n"]
        right[d] += row["right"]
    return {"answers": sum(n), "deciles": [
        {"answers": n[d], "share": (right[d] / n[d]) if n[d] else None,
         "height": round(100 * right[d] / n[d]) if n[d] else 0, "multiplier": round(difficulty_multiplier((d + 0.5) / 10), 2)}
        for d in range(10)]}


def distributions():
    table = histogram()
    return {"beetles": beetle_chart(table), "ratings": rating_chart(), "points": points_chart(), "right": right_chart(table)}


# ---------------------------------------------------------------------------
# Unified cross-game check ratio & specimen difficulty scaling ecosystem
# ---------------------------------------------------------------------------
DEFAULT_CALIBRATION_CHECKS = 20
DEFAULT_CHECK_RATIO_NEW = 0.6
DEFAULT_CHECK_RATIO_KNOWN = 0.2
DEFAULT_CHECK_RATIO_EXPERT = 0.1
DEFAULT_LOW_ACCURACY_FLOOR = 0.65


def dynamic_check_ratio(
    checks_done,
    accuracy=None,
    is_proven=False,
    is_expert=False,
    *,
    is_reliable=True,
    calibration_checks=None,
    new_ratio=None,
    known_ratio=None,
    expert_ratio=None,
    low_accuracy_floor=DEFAULT_LOW_ACCURACY_FLOOR,
):
    """
    Unified check-item share (testable known data vs real open scientific work) across all games:
      - Calibrating / beginner (checks_done < calibration_checks) or low reliability:
        GAME_CHECK_RATIO_NEW (default 0.60) so newcomers learn quickly and calibrate reliability.
      - Calibrated / reliable (checks_done >= calibration_checks, not yet proven/expert):
        GAME_CHECK_RATIO_KNOWN (default 0.20, giving 80% real open work).
      - Proven / expert (is_proven or is_expert, while staying reliable):
        GAME_CHECK_RATIO_EXPERT (default 0.10, giving 90% real open work and 10% spot-checks).
    """
    cal_n = (
        int(game.game_setting("GAME_CALIBRATION_CHECKS", DEFAULT_CALIBRATION_CHECKS))
        if calibration_checks is None
        else int(calibration_checks)
    )
    r_new = (
        float(game.game_setting("GAME_CHECK_RATIO_NEW", DEFAULT_CHECK_RATIO_NEW))
        if new_ratio is None
        else float(new_ratio)
    )
    r_known = (
        float(game.game_setting("GAME_CHECK_RATIO_KNOWN", DEFAULT_CHECK_RATIO_KNOWN))
        if known_ratio is None
        else float(known_ratio)
    )
    r_expert = (
        float(game.game_setting("GAME_CHECK_RATIO_EXPERT", DEFAULT_CHECK_RATIO_EXPERT))
        if expert_ratio is None
        else float(expert_ratio)
    )

    checks = max(0, int(checks_done or 0))
    low_acc = (not is_reliable) or (
        accuracy is not None and checks >= 5 and float(accuracy) < float(low_accuracy_floor)
    )
    if low_acc:
        return max(0.0, min(1.0, r_new))
    if is_proven or is_expert:
        return max(0.0, min(1.0, r_expert))
    if checks < cal_n:
        return max(0.0, min(1.0, r_new))
    return max(0.0, min(1.0, r_known))


def ecosystem_target_difficulty(
    player,
    *,
    mode=None,
    level=None,
    is_proven=False,
    checks_done=0,
    accuracy=None,
):
    """
    Target specimen/question difficulty (0.0 easy to 1.0 hard) shared across every game mode.

    Blends the player's classic target_difficulty (rating + finished batches) with their unified
    cross-game level so progress in any mode smoothly scales specimen difficulty everywhere, then
    adjusts for proven expertise (+0.15) and mode-specific check accuracy (easing down if struggling
    or pushing up if excelling).
    """
    from . import game_levels

    start = float(game.game_setting("GAME_DIFFICULTY_START", 0.15))
    top = float(game.game_setting("GAME_DIFFICULTY_MAX", 0.9))
    floor = game.DIFFICULTY_FLOOR

    classic_mode = mode if mode in game.BUILDERS else None
    classic_target = float(game.target_difficulty(player, mode=classic_mode))

    if level is None:
        level = int(game_levels.for_player(player).get("level", 1))
    else:
        level = max(1, int(level))
    span = max(1, len(game_levels.LEVELS) - 1)
    level_frac = max(0.0, min(1.0, (level - 1) / span))
    level_baseline = start + (top - start) * 0.65 * level_frac

    target = max(classic_target, level_baseline)
    if is_proven:
        target = min(top, target + 0.15)

    checks = max(0, int(checks_done or 0))
    if accuracy is not None and checks >= 5:
        ease_below = float(game.game_setting("GAME_DIFFICULTY_EASE_BELOW", 0.6))
        push_above = float(game.game_setting("GAME_DIFFICULTY_PUSH_ABOVE", 0.85))
        if float(accuracy) < ease_below:
            target = max(min(target, floor), target - float(game.game_setting("GAME_DIFFICULTY_EASE", 0.15)))
        elif float(accuracy) > push_above:
            target = min(top, target + float(game.game_setting("GAME_DIFFICULTY_PUSH", 0.05)))

    return max(floor, min(top, target))


def roi_difficulties(roi_ids):
    """Bulk lookup {roi_id: float difficulty} from RoiDifficulty, defaulting unknown ROIs to UNKNOWN_DIFFICULTY."""
    ids = [i for i in dict.fromkeys(roi_ids) if i is not None]
    if not ids:
        return {}
    return game._difficulties(ids)


def difficulty_weight(item_difficulty, target, sigma=0.22, floor=0.01):
    """Gaussian proximity weight favoring items whose difficulty sits close to ``target``."""
    d = game.UNKNOWN_DIFFICULTY if item_difficulty is None else float(item_difficulty)
    return math.exp(-((d - float(target)) / float(sigma)) ** 2) + float(floor)


def pick_by_difficulty(candidates, target, *, roi_id_fn=None, difficulty_fn=None, diff_map=None, sigma=0.22):
    """
    Pick one item from ``candidates`` weighted toward ``target`` difficulty (0 easy to 1 hard).
    Works cleanly on empty or tiny pools without failing when RoiDifficulty rows are absent.
    """
    items = list(candidates)
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    if diff_map is None and roi_id_fn is not None:
        diff_map = roi_difficulties([roi_id_fn(item) for item in items])
    weights = []
    for item in items:
        if difficulty_fn is not None:
            val = difficulty_fn(item, diff_map)
        elif roi_id_fn is not None and diff_map is not None:
            val = diff_map.get(roi_id_fn(item), game.UNKNOWN_DIFFICULTY)
        else:
            val = game.UNKNOWN_DIFFICULTY
        weights.append(difficulty_weight(val, target, sigma=sigma))
    return random.choices(items, weights=weights, k=1)[0]


def order_by_difficulty(candidates, target, *, roi_id_fn=None, difficulty_fn=None, diff_map=None, sigma=0.22):
    """
    Return all items from ``candidates`` ordered by weighted sampling without replacement around ``target``
    difficulty, so callers can iterate through candidates with natural fallback.
    """
    pool = list(candidates)
    if len(pool) <= 1:
        return pool
    if diff_map is None and roi_id_fn is not None:
        diff_map = roi_difficulties([roi_id_fn(item) for item in pool])
    scored = []
    for item in pool:
        if difficulty_fn is not None:
            val = difficulty_fn(item, diff_map)
        elif roi_id_fn is not None and diff_map is not None:
            val = diff_map.get(roi_id_fn(item), game.UNKNOWN_DIFFICULTY)
        else:
            val = game.UNKNOWN_DIFFICULTY
        scored.append((item, difficulty_weight(val, target, sigma=sigma)))
    ordered = []
    while scored:
        pick_idx = random.choices(range(len(scored)), weights=[w for _, w in scored], k=1)[0]
        ordered.append(scored.pop(pick_idx)[0])
    return ordered
