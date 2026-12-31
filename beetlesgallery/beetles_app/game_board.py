"""
The leaderboard and player profiles for the Beetle ID game.

The main board ranks by score, accuracy or beetles seen, this week (the default), this month or all time, and can
be searched by name. Only the board's points start again each week or month: levels, accuracy, expertise,
badges and streaks never reset. Past weeks' winners are kept on players' profiles (weekly_wins).
The expertise board ranks players inside one part of the tree (a subfamily, tribe or genus) by how well they
identify what is in it, which is where people specialise and compete.
"""
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Avg, Count, F, Q, Sum
from django.db.models.functions import Floor, TruncWeek
from django.utils import timezone

from . import game, game_levels, game_rewards, game_trust
from .game_scale import value_step
from .models import AnswerPoints, GameAnswer, PlayerScore, PlayerSkill, SpeciesDiscovery
from .player_names import shown_name

SORTS = {"score": "Score", "identification": "Naming accuracy", "similarity": "Similarity accuracy",
         "odd": "Odd One Out accuracy", "select": "Find Them All accuracy", "viewed": "Beetles seen"}
READING_SORTS = {"score": "Reading score", "sources": "Sources checked", "check_accuracy": "Check accuracy",
                 "recall_accuracy": "Recall accuracy", "flags": "Flags leading to updates"}
TABS = {"all": "All", "images": "Images", "reading": "Reading"}
PERIODS = {"week": "This week", "month": "This month", "year": "This year", "all": "All time"}
GAMES = ("classify", "pair", "odd", "select")   # Identification, Similarity, Odd One Out, Select all
# each game's accuracy column on the board, and the sort that ranks by it (#543)
ACCURACY_COLUMNS = {"classify": ("id_accuracy", "identification"), "pair": ("sim_accuracy", "similarity"),
                    "odd": ("odd_accuracy", "odd"), "select": ("select_accuracy", "select")}
# a branch of the tree -> the skill that measures it (see game_trust.BRANCH_OF)
BRANCH_SKILL = {"subfamily": "tribe", "tribe": "genus", "genus": "species"}
BOARD_CACHE_VERSION_KEY = "game:board:version:v1"
PODIUM_CACHE_VERSION_KEY = "game:podium:version:v1"
HOME_AGG_USER_VERSION_PREFIX = "game:home_agg:ver:v1:"
_HOME_SIGNALS_REGISTERED = False
_ONCE = threading.local()


def _board_cache_ttl():
    """Short Redis TTL for leaderboard queries; off under manage.py test unless overridden in settings."""
    default = 0 if "test" in sys.argv[1:2] else 60
    return max(0, int(game.game_setting("GAME_BOARD_CACHE_SECONDS", default)))


def _board_cache_version():
    ver = cache.get(BOARD_CACHE_VERSION_KEY)
    if ver is None:
        ver = 1
        cache.set(BOARD_CACHE_VERSION_KEY, ver, 60 * 60 * 24 * 7)
    return ver


def podium_cache_version():
    ver = cache.get(PODIUM_CACHE_VERSION_KEY)
    if ver is None:
        ver = 1
        cache.set(PODIUM_CACHE_VERSION_KEY, ver, 60 * 60 * 24 * 7)
    return ver


def forget_podium_cache():
    """Invalidate cached finished-period podium standings."""
    ver = (cache.get(PODIUM_CACHE_VERSION_KEY) or 0) + 1
    cache.set(PODIUM_CACHE_VERSION_KEY, ver, 60 * 60 * 24 * 7)


def home_agg_version(player_id):
    """Per-player version stamp for cached Play home aggregates (day counts, mode stats, morph breakdown)."""
    key = f"{HOME_AGG_USER_VERSION_PREFIX}{player_id}"
    ver = cache.get(key)
    if ver is None:
        ver = 1
        cache.set(key, ver, 60 * 60 * 24)
    return ver


def forget_home_agg_cache(player_ids=None):
    """Invalidate cached Play home aggregates for specific players (or globally via board version when None)."""
    if player_ids is None:
        forget_board_cache()
        return
    if isinstance(player_ids, int):
        ids = [player_ids]
    else:
        ids = [pid for pid in player_ids if pid is not None]
    for pid in ids:
        key = f"{HOME_AGG_USER_VERSION_PREFIX}{pid}"
        ver = (cache.get(key) or 0) + 1
        cache.set(key, ver, 60 * 60 * 24)


def forget_board_cache():
    """Invalidate all cached leaderboard, podium, and Play home aggregate views."""
    ver = (cache.get(BOARD_CACHE_VERSION_KEY) or 0) + 1
    cache.set(BOARD_CACHE_VERSION_KEY, ver, 60 * 60 * 24 * 7)
    forget_podium_cache()


@contextmanager
def forget_once():
    """
    For work that gives many answers new points (game_scoring.recompute): the boards are forgotten once, at the end, and not again for
    each answer. That took most of the worker's time after every batch. Put it around the transaction, so the end is after the commit.
    """
    from django.db import transaction

    before, _ONCE.on = getattr(_ONCE, "on", False), True
    try:
        yield
    finally:
        _ONCE.on = before
        forget_board_cache()
        transaction.on_commit(forget_board_cache)   # when all of it is part of a longer transaction


def _bump_player_home_agg(pid):
    from django.db import transaction

    if pid is not None:
        forget_home_agg_cache(pid)
        transaction.on_commit(lambda pid=pid: forget_home_agg_cache(pid))


def _on_game_answer_changed(sender, instance, **kwargs):
    from django.db import transaction

    _bump_player_home_agg(getattr(instance, "player_id", None))
    forget_podium_cache()
    transaction.on_commit(forget_podium_cache)


def _on_answer_points_changed(sender, instance, **kwargs):
    from django.db import transaction

    if getattr(_ONCE, "on", False):
        return
    cached_ans = instance._state.fields_cache.get("answer")
    pid = getattr(cached_ans, "player_id", None) if cached_ans is not None else None
    if pid is not None:
        _bump_player_home_agg(pid)
        forget_podium_cache()
        transaction.on_commit(forget_podium_cache)
    else:
        forget_board_cache()
        transaction.on_commit(forget_board_cache)


def _on_extra_answer_changed(sender, instance, **kwargs):
    _bump_player_home_agg(getattr(instance, "player_id", None))


def _on_player_score_changed(sender, instance, **kwargs):
    from django.db import transaction

    from .views import clear_account_game_player_cache

    pid = getattr(instance, "player_id", None)
    _bump_player_home_agg(pid)
    if pid is not None:
        clear_account_game_player_cache(pid)
        transaction.on_commit(lambda pid=pid: clear_account_game_player_cache(pid))


def register_signals():
    """Register post_save/post_delete invalidation hooks for Play home aggregates, podiums, and Account game summary."""
    global _HOME_SIGNALS_REGISTERED
    if _HOME_SIGNALS_REGISTERED:
        return
    _HOME_SIGNALS_REGISTERED = True

    from django.db.models.signals import post_delete, post_save

    from .fact_game_models import FactGameAnswer
    from .morph_game_models import MorphGameAnswer
    from .orient_game_models import OrientGameAnswer

    post_save.connect(_on_game_answer_changed, sender=GameAnswer, dispatch_uid="game_board_gameanswer_save")
    post_delete.connect(_on_game_answer_changed, sender=GameAnswer, dispatch_uid="game_board_gameanswer_delete")
    post_save.connect(_on_answer_points_changed, sender=AnswerPoints, dispatch_uid="game_board_answerpoints_save")
    post_delete.connect(_on_answer_points_changed, sender=AnswerPoints, dispatch_uid="game_board_answerpoints_delete")
    for model in (FactGameAnswer, MorphGameAnswer, OrientGameAnswer):
        label = model.__name__.lower()
        post_save.connect(_on_extra_answer_changed, sender=model, dispatch_uid=f"game_board_{label}_save")
        post_delete.connect(_on_extra_answer_changed, sender=model, dispatch_uid=f"game_board_{label}_delete")
    post_save.connect(_on_player_score_changed, sender=PlayerScore, dispatch_uid="game_board_playerscore_save")
    post_delete.connect(_on_player_score_changed, sender=PlayerScore, dispatch_uid="game_board_playerscore_delete")


def _normalize_taxon(taxon):
    """Return (rank, value) when ``taxon`` names a valid branch rank and value, else None."""
    if not taxon:
        return None
    rank, value = taxon
    value = (value or "").strip()
    return (rank, value) if rank in BRANCH_SKILL and value else None


def _taxon_answer_q(rank, value, prefix=""):
    """Match GameAnswers (or AnswerPoints via prefix='answer__') belonging to a subfamily, tribe, or genus."""
    return Q(**{f"{prefix}roi__taxon__{rank}__iexact": value}) | Q(**{f"{prefix}ref_{rank}__iexact": value})


def _taxon_fact_subjects(rank, value):
    """FactGameAnswer.subject strings ('species:<valid_species_id>') inside a subfamily, tribe, or genus."""
    from .models import Taxon

    ids = Taxon.objects.filter(**{f"{rank}__iexact": value}).values_list("valid_species_id", flat=True)
    return [f"species:{sid}" for sid in ids if sid]


def _reading_by_kind_bulk(player_ids, since=None, subjects=None):
    """Batched accuracy_by_kind for every player on a reading leaderboard page (1 query instead of N)."""
    from . import fact_game
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED

    ids = list(player_ids)
    if not ids:
        return {}
    by_player = {}
    if subjects is None or subjects:
        qs = FactGameAnswer.objects.filter(player_id__in=ids, choice__in=JUDGED)
        if since is not None:
            qs = qs.filter(answered_at__gte=since)
        if subjects is not None:
            qs = qs.filter(subject__in=subjects)
        for r in qs.values("player_id", "section").annotate(
            sources=Count("id", filter=Q(source_shown=True)),
            reading_n=Count("id", filter=Q(source_shown=True, proof__isnull=False)),
            reading_ok=Count("id", filter=Q(source_shown=True, proof=True)),
            recall_n=Count("id", filter=Q(source_shown=False, right__isnull=False)),
            recall_ok=Count("id", filter=Q(source_shown=False, right=True)),
        ):
            by_player.setdefault(r["player_id"], {})[r["section"]] = r
    out = {}
    for pid in ids:
        rows = by_player.get(pid, {})
        kinds = []
        for key, label in fact_game.FOCUS:
            r = rows.get(key) or {}
            rn, ro = r.get("reading_n", 0), r.get("reading_ok", 0)
            mn, mo = r.get("recall_n", 0), r.get("recall_ok", 0)
            kinds.append({
                "section": key,
                "label": label,
                "sources_checked": r.get("sources", 0),
                "reading_ok": ro,
                "reading_n": rn,
                "reading_accuracy": ro / rn if rn else None,
                "recall_ok": mo,
                "recall_n": mn,
                "recall_accuracy": mo / mn if mn else None,
            })
        out[pid] = kinds
    return out


def mode_stats(player_ids=None, since=None, taxon=None):
    """
    Each game kept apart: {player_id: {"classify": {...}, "pair": {...}, "odd": {...}, "select": {...}}}, each with
    ``accuracy`` (None until GAME_MIN_JUDGED_FOR_ACCURACY ranks were judged), ``judged``, ``correct`` and ``points``.
    Accuracy is counted as for the overall rating (game_scoring.ratings): the first time a player saw a validated
    beetle, rank by rank, and a Find Them All grid once, right when perfect. With ``since`` and/or ``taxon``, only
    matching answers are counted (leaderboard filters).
    """
    from collections import defaultdict

    taxon = _normalize_taxon(taxon)
    min_judged = game.game_setting("GAME_MIN_JUDGED_FOR_ACCURACY", 10)
    out = defaultdict(lambda: {m: {"correct": 0, "judged": 0, "points": 0.0, "accuracy": None} for m in GAMES})
    # a beetle seen before (#541) earns its points but stays out of accuracy, as in the overall rating
    answers = GameAnswer.objects.filter(Q(is_check=True) | Q(validated_later=True), is_retry=False, seen_before=False,
                                        skipped=False, score_hold=False)
    points = AnswerPoints.objects.all()
    if since is not None:
        answers = answers.filter(answered_at__gte=since)
        points = points.filter(answer__answered_at__gte=since)
    if taxon is not None:
        answers = answers.filter(_taxon_answer_q(*taxon))
        points = points.filter(_taxon_answer_q(*taxon, prefix="answer__"))
    if player_ids is not None:
        answers = answers.filter(player_id__in=list(player_ids))
        points = points.filter(answer__player_id__in=list(player_ids))
    first = set()
    rows = answers.order_by("answered_at").values_list("player_id", "mode", "roi_id", "roi_b_id",
                                                       *[f"correct_{r}" for r in game.RANKS])
    for pid, mode, a, b, *oks in rows:
        if mode not in GAMES or (pid, mode, a, b) in first:
            continue
        first.add((pid, mode, a, b))
        for ok in oks:
            if ok is not None:
                out[pid][mode]["correct"] += int(ok)
                out[pid][mode]["judged"] += 1
    for pid, mode, total in points.values_list("answer__player", "answer__mode").annotate(s=Sum("points")).values_list(
            "answer__player", "answer__mode", "s"):
        if mode in GAMES:
            out[pid][mode]["points"] = round(total or 0.0)
    for stats in out.values():
        for s in stats.values():
            if s["judged"] >= min_judged:
                s["accuracy"] = s["correct"] / s["judged"]
    return out


def _accuracy(score, games, since, min_judged, filtered=False):
    """All time (unfiltered): the overall rating's accuracy. For a period or taxon filter: judged ranks in that slice."""
    if since is None and not filtered and score is not None:
        return score.accuracy if score.judged >= min_judged else None
    correct = sum(g["correct"] for g in games.values())
    judged = sum(g["judged"] for g in games.values())
    return correct / judged if judged >= min_judged else None


def period_start(period, now=None):
    """When the board's period began: Monday 00:00 for "week", the 1st for "month" (server time), None for all time."""
    if period == "week":
        return game.week_start(now)
    if period in ("month", "year"):
        today = (now or timezone.now()).astimezone(timezone.get_current_timezone()).date()
        return timezone.make_aware(datetime(today.year, today.month if period == "month" else 1, 1))
    return None


def period_end(period, now=None):
    """When the period's points start again (None for all time)."""
    start = period_start(period, now)
    if period == "week":
        return start + timedelta(days=7)
    if period == "month":
        return timezone.make_aware(datetime(start.year + start.month // 12, start.month % 12 + 1, 1))
    if period == "year":
        return timezone.make_aware(datetime(start.year + 1, 1, 1))
    return None


def weekly_wins(player_id=None, top=3, now=None):
    """
    The top players of every finished week, best first: [{"week": Monday, "places": [(player_id, points), ...]}],
    newest week first. Worked out from all four games' answers' points, so it follows the same rules as the board
    (and moves with it if a beetle is re-scored later). With player_id, only the weeks where they placed.
    """
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import JUDGED as ORIENT_JUDGED

    this_week = game.week_start(now)
    tz = timezone.get_current_timezone()
    totals = {}

    def _add(week, pid, pts):
        if week is None or not pts:
            return
        bucket = totals.setdefault(week, {})
        bucket[pid] = bucket.get(pid, 0.0) + float(pts)

    for r in (
        AnswerPoints.objects.filter(answer__answered_at__lt=this_week)
        .annotate(week=TruncWeek("answer__answered_at", tzinfo=tz))
        .values("week", "answer__player")
        .annotate(points=Sum("points"))
    ):
        _add(r["week"], r["answer__player"], r["points"])

    for model, choices in (
        (FactGameAnswer, FACT_JUDGED),
        (MorphGameAnswer, MORPH_JUDGED),
        (OrientGameAnswer, ORIENT_JUDGED),
    ):
        for r in (
            model.objects.filter(choice__in=choices, answered_at__lt=this_week, answered_at__isnull=False)
            .annotate(week=TruncWeek("answered_at", tzinfo=tz))
            .values("week", "player_id")
            .annotate(points=Sum("points"))
        ):
            _add(r["week"], r["player_id"], r["points"])

    out = []
    for week in sorted(totals, reverse=True):
        positive = [(pid, pts) for pid, pts in totals[week].items() if pts > 0]
        if not positive:
            continue
        places = sorted(positive, key=lambda pp: (-pp[1], pp[0]))[:top]
        if player_id is None or player_id in [p for p, _ in places]:
            out.append({"week": week, "places": places})
    return out


def last_week_top(top=3, now=None):
    """
    Last week's top players, placed as weekly_wins places them: [{"position", "player_id", "username", "points"}],
    best first, or [] if nobody scored. Reads that one week only, so it is cheap enough for the game home.
    """
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import JUDGED as ORIENT_JUDGED

    ttl = _board_cache_ttl() if now is None else 0
    cache_key = f"game:board:v{_board_cache_version()}:last_week:{top}" if ttl else None
    if cache_key:
        cached = cache.get(cache_key)
        if cached is not None:
            return [dict(r) for r in cached]
    end = game.week_start(now)
    start = game.week_start(end - timedelta(days=1))
    totals = {}
    for pid, total in (
        AnswerPoints.objects.filter(answer__answered_at__gte=start, answer__answered_at__lt=end)
        .values("answer__player")
        .annotate(total=Sum("points"))
        .values_list("answer__player", "total")
    ):
        if total:
            totals[pid] = totals.get(pid, 0.0) + float(total)
    for model, choices in (
        (FactGameAnswer, FACT_JUDGED),
        (MorphGameAnswer, MORPH_JUDGED),
        (OrientGameAnswer, ORIENT_JUDGED),
    ):
        for pid, total in (
            model.objects.filter(choice__in=choices, answered_at__gte=start, answered_at__lt=end)
            .values("player_id")
            .annotate(total=Sum("points"))
            .values_list("player_id", "total")
        ):
            if total:
                totals[pid] = totals.get(pid, 0.0) + float(total)
    places = sorted(((pid, pts) for pid, pts in totals.items() if pts > 0), key=lambda pp: (-pp[1], pp[0]))[:top]
    names = dict(get_user_model().objects.filter(id__in=[p for p, _ in places]).values_list("id", "username"))
    rows = [{"position": i, "player_id": p, "username": names.get(p, ""), "points": round(total)}
            for i, (p, total) in enumerate(places, start=1)]
    if cache_key:
        cache.set(cache_key, rows, ttl)
    return [dict(r) for r in rows]


def reading_board(sort="score", period="week", q="", limit=50, taxon=None):
    """
    G3/G4/G6: Leaderboard Reading tab: sources checked, reading check accuracy, recall accuracy, accuracy by kind
    of fact, flags that led to an editor update, and Literature expert / proven reader marks. Optionally filtered
    to one taxon branch ``(rank, value)``.
    """
    from . import fact_game
    from .fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
    from .fact_game_rules import JUDGED

    taxon = _normalize_taxon(taxon)
    ttl = _board_cache_ttl() if not q else 0
    taxon_key = f":{taxon[0]}:{taxon[1].lower()}" if taxon else ""
    cache_key = f"game:board:v{_board_cache_version()}:reading:{sort}:{period}:{limit}{taxon_key}" if ttl else None
    if cache_key:
        cached = cache.get(cache_key)
        if cached is not None:
            return [dict(r) for r in cached]

    since = period_start(period)
    subjects = _taxon_fact_subjects(*taxon) if taxon else None
    if subjects is not None and not subjects:
        if cache_key:
            cache.set(cache_key, [], ttl)
        return []
    qs = FactGameAnswer.objects.filter(choice__in=JUDGED)
    if since is not None:
        qs = qs.filter(answered_at__gte=since)
    if subjects is not None:
        qs = qs.filter(subject__in=subjects)
    agg_rows = list(qs.values("player_id").annotate(
        sources=Count("id", filter=Q(source_shown=True)),
        checks=Count("id", filter=Q(source_shown=True, proof__isnull=False)),
        checks_right=Count("id", filter=Q(source_shown=True, proof=True)),
        recall=Count("id", filter=Q(source_shown=False, right__isnull=False)),
        recall_right=Count("id", filter=Q(source_shown=False, right=True)),
        pts=Sum("points"),
    ))
    if not agg_rows:
        if cache_key:
            cache.set(cache_key, [], ttl)
        return []
    pids = [r["player_id"] for r in agg_rows]
    names = dict(get_user_model().objects.filter(id__in=pids).values_list("id", "username"))
    scores_map = {s.player_id: s for s in PlayerScore.objects.filter(player_id__in=pids)}
    proven_readers = set(FactGameReader.objects.filter(pk__in=pids, proven=True).values_list("player_id", flat=True))
    extra_checks = game_levels.level_checks_for(pids)
    lit_qs = PlayerFactSkill.objects.filter(player_id__in=pids, proven=True)
    if taxon is not None:
        lit_qs = lit_qs.filter(rank=taxon[0], branch__iexact=taxon[1])
    lit_counts = dict(lit_qs.values("player_id").annotate(n=Count("id")).values_list("player_id", "n"))
    flag_counts = fact_game.flags_that_led_to_update(pids, since=since, subjects=subjects)

    rows = []
    for r in agg_rows:
        pid = r["player_id"]
        if pid not in names:
            continue
        if q and q.lower() not in str(shown_name(names[pid])).lower():
            continue
        s = scores_map.get(pid)
        er, ec = extra_checks.get(pid, (0, 0))
        acc, total_checks = game_levels.combine_accuracy(
            s.accuracy if s else None, s.judged if s else 0, er, ec,
        )
        level = game_levels.describe(s.score if s else 0.0, acc, checks=total_checks)
        checks, checks_right = r["checks"] or 0, r["checks_right"] or 0
        recall, recall_right = r["recall"] or 0, r["recall_right"] or 0
        rows.append({
            "player_id": pid,
            "username": names[pid],
            "level": level["level"],
            "level_name": level["name"],
            "score": round(max(0.0, r["pts"] or 0.0)),
            "sources_checked": r["sources"] or 0,
            "checks": checks,
            "checks_right": checks_right,
            "check_accuracy": checks_right / checks if checks else None,
            "recall": recall,
            "recall_right": recall_right,
            "recall_accuracy": recall_right / recall if recall else None,
            "flags_updated": flag_counts.get(pid, 0),
            "is_proven_reader": pid in proven_readers,
            "lit_experts": lit_counts.get(pid, 0),
        })

    if sort == "sources":
        rows.sort(key=lambda r: (-r["sources_checked"], -r["score"], r["username"]))
    elif sort == "check_accuracy":
        rows.sort(key=lambda r: (r["check_accuracy"] is None, -(r["check_accuracy"] or 0), -r["score"]))
    elif sort == "recall_accuracy":
        rows.sort(key=lambda r: (r["recall_accuracy"] is None, -(r["recall_accuracy"] or 0), -r["score"]))
    elif sort == "flags":
        rows.sort(key=lambda r: (-r["flags_updated"], -r["score"], r["username"]))
    else:
        rows.sort(key=lambda r: (-r["score"], -r["sources_checked"], r["username"]))

    for i, row in enumerate(rows, start=1):
        row["position"] = i
    rows = rows[:limit] if limit else rows
    by_kind = _reading_by_kind_bulk([r["player_id"] for r in rows], since=since, subjects=subjects)
    for row in rows:
        row["by_kind"] = by_kind.get(row["player_id"], [])
    if cache_key:
        cache.set(cache_key, rows, ttl)
    return [dict(r) for r in rows]


def board(sort="score", period="week", q="", limit=50, tab="all", taxon=None):
    """
    Rows: position, player_id, username, level, level_name, score, accuracy, id_accuracy, sim_accuracy, odd_accuracy,
    select_accuracy, viewed, is_expert, discoveries, sources_checked, is_proven_reader, lit_experts.
    ``tab``: "all" (unified score, default), "images" (image games only), or "reading" (Fact Check).
    ``taxon``: optional ``(rank, value)`` tuple (subfamily, tribe, or genus) filtering scores, views, and accuracy
    to that branch of the tree.
    """
    taxon = _normalize_taxon(taxon)
    if tab == "reading":
        return reading_board(sort=sort, period=period, q=q, limit=limit, taxon=taxon)
    from .fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
    from .fact_game_rules import JUDGED
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import JUDGED as ORIENT_JUDGED

    ttl = _board_cache_ttl() if not q else 0
    taxon_key = f":{taxon[0]}:{taxon[1].lower()}" if taxon else ""
    cache_key = f"game:board:v2:{_board_cache_version()}:{tab}:{sort}:{period}:{limit}{taxon_key}" if ttl else None
    if cache_key:
        cached = cache.get(cache_key)
        if cached is not None:
            return [dict(r) for r in cached]

    scores = {s.player_id: s for s in PlayerScore.objects.all()}
    if taxon is not None:
        experts = set(PlayerSkill.objects.filter(
            rank=BRANCH_SKILL[taxon[0]], branch__iexact=taxon[1], proven=True,
        ).values_list("player_id", flat=True))
    else:
        experts = set(PlayerSkill.objects.filter(proven=True).values_list("player_id", flat=True))
    proven_readers = set(FactGameReader.objects.filter(proven=True).values_list("player_id", flat=True))
    lit_qs = PlayerFactSkill.objects.filter(proven=True)
    if taxon is not None:
        lit_qs = lit_qs.filter(rank=taxon[0], branch__iexact=taxon[1])
    lit_counts = dict(lit_qs.values("player_id").annotate(n=Count("id")).values_list("player_id", "n"))
    since = period_start(period)
    found = SpeciesDiscovery.objects.all() if since is None else SpeciesDiscovery.objects.filter(created_at__gte=since)
    if taxon is not None:
        found = found.filter(**{f"roi__taxon__{taxon[0]}__iexact": taxon[1]})
    finds = dict(found.values("player").annotate(n=Count("id")).values_list("player", "n"))

    subjects = _taxon_fact_subjects(*taxon) if taxon else None
    if subjects is not None and not subjects:
        fact_agg = {}
    else:
        fact_qs = FactGameAnswer.objects.filter(choice__in=JUDGED)
        if since is not None:
            fact_qs = fact_qs.filter(answered_at__gte=since)
        if subjects is not None:
            fact_qs = fact_qs.filter(subject__in=subjects)
        fact_agg = {
            r["player_id"]: (r["pts"] or 0.0, r["sources"] or 0)
            for r in fact_qs.values("player_id").annotate(
                pts=Sum("points"), sources=Count("id", filter=Q(source_shown=True))
            )
        }

    filtered = since is not None or taxon is not None
    morph_agg = {}
    orient_agg = {}
    if filtered:
        pts_qs = AnswerPoints.objects.all()
        ans_qs = GameAnswer.objects.all()
        if since is not None:
            pts_qs = pts_qs.filter(answer__answered_at__gte=since)
            ans_qs = ans_qs.filter(answered_at__gte=since)
        if taxon is not None:
            pts_qs = pts_qs.filter(_taxon_answer_q(*taxon, prefix="answer__"))
            ans_qs = ans_qs.filter(_taxon_answer_q(*taxon))
        slice_points = dict(
            pts_qs.values("answer__player").annotate(s=Sum("points")).values_list("answer__player", "s")
        )
        slice_viewed = dict(
            ans_qs.values("player").annotate(n=Count("id")).values_list("player", "n")
        )
        if tab == "all":
            morph_qs = MorphGameAnswer.objects.filter(choice__in=MORPH_JUDGED, answered_at__isnull=False)
            orient_qs = OrientGameAnswer.objects.filter(choice__in=ORIENT_JUDGED, answered_at__isnull=False)
            if since is not None:
                morph_qs = morph_qs.filter(answered_at__gte=since)
                orient_qs = orient_qs.filter(answered_at__gte=since)
            if taxon is not None:
                morph_qs = morph_qs.filter(subject__in=subjects) if subjects else morph_qs.none()
                orient_qs = orient_qs.filter(**{f"beetle__taxon__{taxon[0]}__iexact": taxon[1]})
            morph_agg = {
                r["player_id"]: (r["pts"] or 0.0, r["n"] or 0)
                for r in morph_qs.values("player_id").annotate(pts=Sum("points"), n=Count("id"))
            }
            orient_agg = {
                r["player_id"]: (r["pts"] or 0.0, r["n"] or 0)
                for r in orient_qs.values("player_id").annotate(pts=Sum("points"), n=Count("id"))
            }
    elif tab == "images":
        all_image_points = dict(
            AnswerPoints.objects.values("answer__player").annotate(s=Sum("points")).values_list("answer__player", "s")
        )
    candidate_ids = (
        (set(scores) | set(slice_viewed) | set(fact_agg) | set(morph_agg) | set(orient_agg))
        if filtered
        else set(scores)
    )
    extra_checks = game_levels.level_checks_for(candidate_ids)
    names = dict(get_user_model().objects.filter(id__in=candidate_ids).values_list("id", "username"))
    by_game = mode_stats(since=since, taxon=taxon)
    min_judged = game.game_setting("GAME_MIN_JUDGED_FOR_ACCURACY", 10)
    rows = []
    for pid in candidate_ids:
        if pid not in names:
            continue
        s = scores.get(pid)
        f_pts, f_sources = fact_agg.get(pid, (0.0, 0))
        m_pts, m_n = morph_agg.get(pid, (0.0, 0))
        o_pts, o_n = orient_agg.get(pid, (0.0, 0))
        if not filtered:
            if tab == "images" and (s is None or s.viewed == 0):
                continue
            if tab == "all" and (s is None or (s.viewed == 0 and s.score <= 0)) and f_sources == 0 and f_pts == 0:
                continue
        # what other players see: a guessed email address finds nobody (player_names)
        if q and q.lower() not in str(shown_name(names[pid])).lower():
            continue
        er, ec = extra_checks.get(pid, (0, 0))
        acc, total_checks = game_levels.combine_accuracy(
            s.accuracy if s else None, s.judged if s else 0, er, ec,
        )
        level = game_levels.describe(
            s.score if s else 0.0,
            acc,
            checks=total_checks,
        )
        if filtered:
            img_pts, viewed = max(0.0, slice_points.get(pid, 0.0)), slice_viewed.get(pid, 0)
            if tab == "images":
                if not viewed:
                    continue
                score = img_pts
            else:
                if not viewed and not f_sources and f_pts == 0 and not m_n and not o_n:
                    continue
                score = max(0.0, img_pts + f_pts + m_pts + o_pts)
        else:
            viewed = s.viewed if s else 0
            score = max(0.0, all_image_points.get(pid, 0.0)) if tab == "images" else (s.score if s else 0.0)
        rows.append({
            "player_id": pid, "username": names[pid], "level": level["level"], "level_name": level["name"],
            "score": round(score), "accuracy": _accuracy(s, by_game[pid], since, min_judged, filtered=bool(taxon)),
            "viewed": viewed, "sources_checked": f_sources,
            "is_expert": pid in experts, "is_proven_reader": pid in proven_readers,
            "lit_experts": lit_counts.get(pid, 0), "discoveries": finds.get(pid, 0),
            **{column: by_game[pid].get(mode, {}).get("accuracy") for mode, (column, _) in ACCURACY_COLUMNS.items()},
        })
    by_sort = {sort_key: column for column, sort_key in ACCURACY_COLUMNS.values()}
    if sort in by_sort or sort == "accuracy":
        key = by_sort.get(sort, "id_accuracy")
        rows.sort(key=lambda r: (r[key] is None, -(r[key] or 0), -r["score"]))
    elif sort == "viewed":
        rows.sort(key=lambda r: (-r["viewed"], -r["score"]))
    else:
        rows.sort(key=lambda r: (-r["score"], r["username"]))
    for i, row in enumerate(rows, start=1):
        row["position"] = i
    rows = rows[:limit] if limit else rows
    # each shown player's brief summary across all 8 game modes (constant batched queries, no taxon rank table)
    briefs = board_mode_briefs([row["player_id"] for row in rows], since=since, taxon=taxon, by_game=by_game)
    for row in rows:
        row["mode_brief"] = briefs.get(row["player_id"], [])
    if cache_key:
        cache.set(cache_key, rows, ttl)
    return [dict(r) for r in rows]


_BRIEF_MODE_META = {
    "orient": ("Aspect", "orient-accuracy"),
    "pair": ("Sim.", "sim-accuracy"),
    "morph_locate": ("Morph Map", "morph-locate-accuracy"),
    "odd": ("Odd", "odd-accuracy"),
    "source": ("Fact Check", "source-accuracy"),
    "select": ("Find", "select-accuracy"),
    "morph_pair": ("Morph Pick", "morph-pair-accuracy"),
    "classify": ("Name", "id-accuracy"),
}


def board_mode_briefs(player_ids, since=None, taxon=None, by_game=None):
    """
    Compact per-game summary across all 8 game modes (game_levels.ALL_GAME_MODES) for each player on a
    leaderboard page. Constant batched SQL queries regardless of player count:
      - Classic 4 modes: judged/correct from ``by_game`` (or mode_stats) + 1 grouped played count query.
      - Aspect: 1 grouped OrientGameAnswer query.
      - Morphology Map & Picker: 1 grouped MorphGameAnswer query.
      - Fact Check: 1 grouped FactGameAnswer query.
    """
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import CHECK_PHOTO, MATCH, MATCH_BEETLE
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import JUDGED as ORIENT_JUDGED

    ids = list(player_ids)
    if not ids:
        return {}
    taxon = _normalize_taxon(taxon)
    if by_game is None:
        by_game = mode_stats(player_ids=ids, since=since, taxon=taxon)

    classic_played = {}
    classic_qs = GameAnswer.objects.filter(player_id__in=ids, mode__in=GAMES, skipped=False)
    if since is not None:
        classic_qs = classic_qs.filter(answered_at__gte=since)
    if taxon is not None:
        classic_qs = classic_qs.filter(_taxon_answer_q(*taxon))
    for r in classic_qs.values("player_id", "mode").annotate(played=Count("id")):
        classic_played[(r["player_id"], r["mode"])] = int(r["played"] or 0)

    orient_qs = OrientGameAnswer.objects.filter(player_id__in=ids, choice__in=ORIENT_JUDGED, answered_at__isnull=False)
    if since is not None:
        orient_qs = orient_qs.filter(answered_at__gte=since)
    if taxon is not None:
        orient_qs = orient_qs.filter(**{f"beetle__taxon__{taxon[0]}__iexact": taxon[1]})
    orient_map = {
        r["player_id"]: (int(r["played"] or 0), int(r["checked"] or 0), int(r["ok"] or 0))
        for r in orient_qs.values("player_id").annotate(
            played=Count("id"),
            checked=Count("id", filter=Q(correct__isnull=False)),
            ok=Count("id", filter=Q(correct=True)),
        )
    }

    subjects = _taxon_fact_subjects(*taxon) if taxon else None
    morph_map = {}
    fact_map = {}
    if subjects is None or subjects:
        morph_qs = MorphGameAnswer.objects.filter(player_id__in=ids, choice__in=MORPH_JUDGED, answered_at__isnull=False)
        if since is not None:
            morph_qs = morph_qs.filter(answered_at__gte=since)
        if subjects is not None:
            morph_qs = morph_qs.filter(subject__in=subjects)
        for r in morph_qs.values("player_id", "format").annotate(
            played=Count("id"),
            checked=Count("id", filter=Q(right__isnull=False)),
            ok=Count("id", filter=Q(right=True)),
        ):
            fmt = r["format"]
            mkey = "morph_locate" if fmt == CHECK_PHOTO else ("morph_pair" if fmt in (MATCH, MATCH_BEETLE) else None)
            if mkey:
                prev = morph_map.get((r["player_id"], mkey), (0, 0, 0))
                morph_map[(r["player_id"], mkey)] = (
                    prev[0] + int(r["played"] or 0),
                    prev[1] + int(r["checked"] or 0),
                    prev[2] + int(r["ok"] or 0),
                )

        fact_qs = FactGameAnswer.objects.filter(player_id__in=ids, choice__in=FACT_JUDGED)
        if since is not None:
            fact_qs = fact_qs.filter(answered_at__gte=since)
        if subjects is not None:
            fact_qs = fact_qs.filter(subject__in=subjects)
        fact_map = {
            r["player_id"]: (int(r["played"] or 0), int(r["checked"] or 0), int(r["ok"] or 0))
            for r in fact_qs.values("player_id").annotate(
                played=Count("id"),
                checked=Count("id", filter=Q(source_shown=True, proof__isnull=False) | Q(source_shown=False, right__isnull=False)),
                ok=Count("id", filter=Q(source_shown=True, proof=True) | Q(source_shown=False, right=True)),
            )
        }

    out = {}
    for pid in ids:
        classic_for_pid = by_game[pid] if pid in by_game else {}
        items = []
        for key, name, _lvl, _perk, icon in game_levels.ALL_GAME_MODES:
            short, testid = _BRIEF_MODE_META.get(key, (name, f"{key}-accuracy"))
            if key in GAMES:
                cs = classic_for_pid.get(key) or {}
                played = classic_played.get((pid, key), 0)
                checked = int(cs.get("judged") or 0)
                ok = int(cs.get("correct") or 0)
            elif key == "orient":
                played, checked, ok = orient_map.get(pid, (0, 0, 0))
            elif key in ("morph_locate", "morph_pair"):
                played, checked, ok = morph_map.get((pid, key), (0, 0, 0))
            elif key == "source":
                played, checked, ok = fact_map.get(pid, (0, 0, 0))
            else:
                played, checked, ok = (0, 0, 0)
            acc = (ok / checked) if checked > 0 else None
            items.append({
                "key": key,
                "name": name,
                "short": short,
                "icon": icon,
                "testid": testid,
                "played": played,
                "checked": checked,
                "correct": ok,
                "accuracy": acc,
                "step": value_step(acc),
            })
        out[pid] = items
    return out


def branch_board(rank, value, limit=50):
    """
    Players ranked inside one part of the tree: for a genus, how well they name its species; for a tribe, its
    genera; for a subfamily, its tribes. Proven experts first, then by the cautious estimate of their accuracy.
    """
    skill_rank = BRANCH_SKILL.get(rank)
    if not skill_rank or not value:
        return []
    min_shown = game.game_setting("GAME_REPORT_MIN_JUDGED", 5)
    skills = PlayerSkill.objects.filter(rank=skill_rank, branch__iexact=value, judged__gte=min_shown).select_related("player")
    rows = [{
        "player_id": s.player_id, "username": s.player.username, "correct": s.correct, "judged": s.judged,
        "accuracy": s.correct / s.judged if s.judged else None, "lower_bound": s.lower_bound, "is_expert": s.proven,
    } for s in skills]
    rows.sort(key=lambda r: (not r["is_expert"], -r["lower_bound"], -r["judged"]))
    for i, row in enumerate(rows, start=1):
        row["position"] = i
    return rows[:limit]


def profile(player):
    """What anyone signed in can see about a player."""
    from . import fact_game
    from .game_scoring import score_for

    s = score_for(player)
    proven = list(PlayerSkill.objects.filter(player=player, proven=True).order_by("rank", "branch"))
    what = {"tribe": "tribes of", "genus": "genera of", "species": "species of", "subfamily": "subfamilies"}
    fact_summary = fact_game.reading_summary(player)
    return {
        "score": s, "level": game_levels.for_player(player), "badges": game_rewards.badge_cards(player),
        "streak": game_rewards.streak_days(game_rewards.goal_days(player)),
        "accuracy": s.accuracy if s.judged >= game.game_setting("GAME_MIN_JUDGED_FOR_ACCURACY", 10) else None,
        "expert_in": [{"what": what[k.rank], "branch": k.branch} for k in proven],   # Naming experts
        "distinction_in": [{"what": what[rank], "branch": branch}
                           for rank, branch in game_trust.distinction_experts(player)],   # #498
        "literature_in": fact_summary["lit_experts"],
        "complete_in": fact_summary["complete_experts"],
        "fact_summary": fact_summary,
        "discoveries": list(player.species_discoveries.order_by("genus", "species")),
        "modes": dict(GameAnswer.objects.filter(player=player, skipped=False).values_list("mode").annotate(n=Count("id"))),
        "games": mode_stats([player.id])[player.id],
        "weekly": _player_weeks(player.id),
    }


def _player_weeks(player_id):
    """A player's past weekly places: how often 1st and in the top 3, and the weeks themselves (newest first)."""
    weeks = []
    for w in weekly_wins(player_id):
        place = [p for p, _ in w["places"]].index(player_id) + 1
        weeks.append({"week": w["week"], "place": place, "points": round(dict(w["places"])[player_id])})
    return {"wins": sum(1 for w in weeks if w["place"] == 1), "podiums": len(weeks), "weeks": weeks[:10]}


def accuracy_standing(player, bins=20):
    """
    Where a player's accuracy sits among everyone's: a histogram of players' accuracy (players with enough judged
    answers only) in ``bins`` steps (20: 5% each), the average, the player's percentile and their rank. ``me`` is None
    until they have enough. The database counts and averages; nothing per player comes into Python (a few queries).
    One number, one colour (#site-meaning-85): ``step`` is the accuracy's own step on the site's scale
    (game_scale.value_step), the colour it has everywhere else; the comparison with other players is only a grey
    rank ("Top 20%"), never a colour.
    """
    min_judged = game.game_setting("GAME_MIN_JUDGED_FOR_ACCURACY", 10)
    rated = PlayerScore.objects.filter(judged__gte=min_judged, accuracy__isnull=False)
    counts = [0] * bins
    per_bin = rated.annotate(b=Floor(F("accuracy") * float(bins))).values("b").annotate(n=Count("pk")).order_by()
    for row in per_bin:
        counts[max(0, min(bins - 1, int(row["b"])))] += row["n"]
    totals = rated.aggregate(players=Count("pk"), average=Avg("accuracy"))
    players = totals["players"] or 0
    top = max(counts) or 1
    mine = rated.filter(player=player).values_list("accuracy", flat=True).first()
    out = {
        "players": players, "bins": [{"from": i / bins, "count": c, "height": round(100 * c / top)} for i, c in enumerate(counts)],
        "average": totals["average"] if players else None, "me": None,
    }
    if mine is not None and players >= 2:
        around = rated.aggregate(lower=Count("pk", filter=Q(accuracy__lt=mine)), same=Count("pk", filter=Q(accuracy=mine)))
        below = around["lower"] + 0.5 * (around["same"] - 1)
        pct = round(100 * below / (players - 1))
        out["me"] = {"accuracy": mine, "percentile": pct, "rank": f"Top {max(1, 100 - pct)}%", "step": value_step(mine),
                     "bin": min(bins - 1, int(mine * bins))}
    elif mine is not None:
        out["me"] = {"accuracy": mine, "percentile": None, "rank": None, "step": value_step(mine),
                     "bin": min(bins - 1, int(mine * bins))}
    else:
        judged = PlayerScore.objects.filter(player=player).values_list("judged", flat=True).first() or 0
        out["needed"] = max(0, min_judged - judged)
    return out


# ---------------------------------------------------------------------------
# Accuracy rank by rank (subfamily, tribe, genus, species)
# ---------------------------------------------------------------------------
RANK_TITLES = {"subfamily": "Subfamily", "tribe": "Tribe", "genus": "Genus", "species": "Species"}
# Naming is recognising a named group: the Naming game, and Find Them All, whose grid names a group and asks for its
# members (as the player report counts it, #543). Telling apart is comparing beetles: Similarity and Odd One Out.
NAMING_GAMES = ("classify", "select")
TELLING_APART_GAMES = ("pair", "odd")
RANK_POPULATION_CACHE = "game:board:rank-accuracy:v1"


def _judged_answers():
    """Answers that count towards accuracy, as in mode_stats and the overall rating: checked beetles, first sight."""
    return GameAnswer.objects.filter(Q(is_check=True) | Q(validated_later=True), mode__in=GAMES, is_retry=False,
                                     seen_before=False, skipped=False, score_hold=False)


def _rank_counts(games=None, prefix=""):
    """Aggregates ``<prefix><rank>_ok`` and ``<prefix><rank>_n``: the correct and the judged ranks (of ``games`` only)."""
    only = Q(mode__in=games) if games else Q()
    out = {}
    for r in game.RANKS:
        out[f"{prefix}{r}_ok"] = Count("pk", filter=only & Q(**{f"correct_{r}": True}))
        out[f"{prefix}{r}_n"] = Count("pk", filter=only & Q(**{f"correct_{r}__isnull": False}))
    return out


def _rank_population():
    """
    {rank: {player_id: accuracy}} for the players with GAME_MIN_JUDGED_FOR_ACCURACY judged answers at that rank.
    One grouped query over the judged answers, kept for GAME_RANK_STANDING_CACHE_SECONDS: everyone else's numbers
    may be a few minutes old, the player's own never are (rank_standing works theirs out fresh).
    """
    table = cache.get(RANK_POPULATION_CACHE)
    if table is not None:
        return table
    min_judged = game.game_setting("GAME_MIN_JUDGED_FOR_ACCURACY", 10)
    table = {r: {} for r in game.RANKS}
    for row in _judged_answers().values("player").annotate(**_rank_counts()).order_by():
        for r in game.RANKS:
            if row[f"{r}_n"] >= min_judged:
                table[r][row["player"]] = row[f"{r}_ok"] / row[f"{r}_n"]
    cache.set(RANK_POPULATION_CACHE, table, game.game_setting("GAME_RANK_STANDING_CACHE_SECONDS", 300))
    return table


def forget_rank_population():
    cache.delete(RANK_POPULATION_CACHE)


def rank_standing(player, bins=20):
    """
    The game home's accuracy plot, once per rank (subfamily, tribe, genus, species): [{"rank", "title", "judged",
    "empty", and what accuracy_standing gives}], every game together, counted as for the overall accuracy.
    A rank the player has no answers at is ``empty`` (no You line, never a misleading 0%); with fewer than
    GAME_MIN_JUDGED_FOR_ACCURACY there, ``needed`` says how many more. Two queries at most: the player's own counts,
    and everyone's (cached, _rank_population).
    """
    min_judged = game.game_setting("GAME_MIN_JUDGED_FOR_ACCURACY", 10)
    population = _rank_population()
    own = _judged_answers().filter(player=player).aggregate(**_rank_counts())
    out = []
    for r in game.RANKS:
        ok, n = own[f"{r}_ok"] or 0, own[f"{r}_n"] or 0
        mine = ok / n if n >= min_judged else None
        others = [a for pid, a in population[r].items() if pid != player.id]
        values = others + ([mine] if mine is not None else [])
        counts = [0] * bins
        for a in values:
            counts[max(0, min(bins - 1, int(a * bins)))] += 1
        top = max(counts) or 1
        s = {
            "rank": r, "title": RANK_TITLES[r], "judged": n, "empty": n == 0, "players": len(values),
            "bins": [{"from": i / bins, "count": c, "height": round(100 * c / top)} for i, c in enumerate(counts)],
            "average": sum(values) / len(values) if values else None, "me": None,
        }
        if mine is not None:
            s["me"] = {"accuracy": mine, "percentile": None, "rank": None, "step": value_step(mine),
                       "bin": min(bins - 1, int(mine * bins))}
            if others:   # as accuracy_standing: the players below, half of those level with them
                below = sum(1 for a in others if a < mine) + 0.5 * sum(1 for a in others if a == mine)
                pct = round(100 * below / len(others))
                s["me"].update(percentile=pct, rank=f"Top {max(1, 100 - pct)}%")
        else:
            s["needed"] = max(0, min_judged - n)
        out.append(s)
    return out


def rank_accuracy(player_ids, since=None, taxon=None):
    """
    {player_id: [{"rank", "title", "naming", "apart"}]}, a row per rank, each cell {"ok", "n", "accuracy", "step"}
    (accuracy None when nothing was judged there). Naming is the Naming game; apart is telling beetles apart
    (Similarity, Odd One Out). One query for every player on the page; ``since`` / ``taxon``: leaderboard filters.
    """
    taxon = _normalize_taxon(taxon)
    ids = list(player_ids)
    if not ids:
        return {}
    answers = _judged_answers().filter(player_id__in=ids)
    if since is not None:
        answers = answers.filter(answered_at__gte=since)
    if taxon is not None:
        answers = answers.filter(_taxon_answer_q(*taxon))
    rows = {row["player"]: row for row in answers.values("player").annotate(
        **_rank_counts(NAMING_GAMES, "naming_"), **_rank_counts(TELLING_APART_GAMES, "apart_")).order_by()}

    def cell(row, kind, r):
        ok, n = (row[f"{kind}_{r}_ok"], row[f"{kind}_{r}_n"]) if row else (0, 0)
        accuracy = ok / n if n else None
        return {"ok": ok, "n": n, "accuracy": accuracy, "step": value_step(accuracy)}

    return {pid: [{"rank": r, "title": RANK_TITLES[r], "naming": cell(rows.get(pid), "naming", r),
                   "apart": cell(rows.get(pid), "apart", r)} for r in game.RANKS] for pid in ids}
