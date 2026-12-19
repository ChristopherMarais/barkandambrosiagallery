"""
Rewards that keep the Beetle ID game fun: a daily goal, a streak of days and badges (levels are in game_levels.py).

Everything is worked out from the player's answers (nothing new is stored), and nothing here says how
*accurate* they are. A count, a streak or a level can be shown while they play; accuracy-based badges are only
shown once they leave (see recap) so the score stays out of sight during play.
"""
from collections import Counter, OrderedDict
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.conf import settings
from django.db.models import Count, F, Q
from django.db.models.functions import ExtractHour, TruncDate
from django.utils import timezone

from .game_scale import HEX, level_classes, level_hex, level_step, value_step
from .models import GameAnswer

SOURCE_BEETLE_WEIGHT = 5   # G5: 1 checked source in Fact Check counts as 5 beetles toward daily goal & streak
MORPH_BEETLE_WEIGHT = 1    # 1 judged Morphology answer counts as 1 beetle toward daily goal & streak
ORIENT_BEETLE_WEIGHT = 1   # 1 judged Orientation answer counts as 1 beetle toward daily goal & streak

def daily_goal():
    """The lowest a daily goal can be (GAME_DAILY_GOAL, 20): every new player starts there."""
    return getattr(settings, "GAME_DAILY_GOAL", 20)


# ---------------------------------------------------------------------------
# The daily goal adapts, like a fitness watch's step goal
# ---------------------------------------------------------------------------
def goal_history(counts, until):
    """
    {day: goal} for every day from the first day played up to ``until`` (inclusive), given ``counts`` =
    {day: beetles labelled that day}. Each day's goal comes from the days before it only, so it never moves
    during the day:

    * goal met: the next goal rises halfway towards what was done (at most 25% more);
    * played but fell short: it eases a quarter of the way down (at most 15% less);
    * a day off: it eases 5%;
    * never below GAME_DAILY_GOAL (20) nor above GAME_DAILY_GOAL_MAX (300), in steps of 5.
    """
    from datetime import timedelta

    low = daily_goal()
    high = getattr(settings, "GAME_DAILY_GOAL_MAX", 300)
    played = sorted(d for d, n in counts.items() if n)
    if not played or played[0] > until:
        return {until: low}
    goals, goal, day = {}, float(low), played[0]
    while day <= until:
        # the exact goal is carried from day to day; only what players see is rounded to 5
        goals[day] = low if goal < low + 2.5 else int(max(low, min(high, 5 * round(goal / 5))))
        done = counts.get(day, 0)
        if done >= goals[day]:
            goal = min(goal + 0.5 * (done - goal), goal * 1.25)
        elif done:
            goal = max(goal - 0.25 * (goal - done), goal * 0.85)
        else:
            goal *= 0.95
        goal = max(low, min(high, goal))
        day += timedelta(days=1)
    return goals


def _source_day_counts(player, since=None, before=None):
    """{day: 5 * sources_checked} for judged Fact Check reading answers (source_shown=True)."""
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED

    rows = FactGameAnswer.objects.filter(player=player, source_shown=True, choice__in=JUDGED, answered_at__isnull=False)
    if since is not None:
        rows = rows.filter(answered_at__date__gte=since)
    if before is not None:
        rows = rows.filter(answered_at__lt=before)
    rows = rows.annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone())).values("day").annotate(n=Count("id"))
    return {r["day"]: r["n"] * SOURCE_BEETLE_WEIGHT for r in rows}


def _morph_day_counts(player, since=None, before=None):
    """{day: MORPH_BEETLE_WEIGHT * judged_answers} for judged Morphology answers."""
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED

    rows = MorphGameAnswer.objects.filter(player=player, choice__in=MORPH_JUDGED, answered_at__isnull=False)
    if since is not None:
        rows = rows.filter(answered_at__date__gte=since)
    if before is not None:
        rows = rows.filter(answered_at__lt=before)
    rows = rows.annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone())).values("day").annotate(n=Count("id"))
    return {r["day"]: r["n"] * MORPH_BEETLE_WEIGHT for r in rows}


def _orient_day_counts(player, since=None, before=None):
    """{day: ORIENT_BEETLE_WEIGHT * propagatable_answers} for classified Orientation answers (excludes Unclear)."""
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import PROPAGATABLE_ORIENTATIONS

    rows = OrientGameAnswer.objects.filter(
        player=player, choice__in=PROPAGATABLE_ORIENTATIONS, answered_at__isnull=False
    )
    if since is not None:
        rows = rows.filter(answered_at__date__gte=since)
    if before is not None:
        rows = rows.filter(answered_at__lt=before)
    rows = rows.annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone())).values("day").annotate(n=Count("id"))
    return {r["day"]: r["n"] * ORIENT_BEETLE_WEIGHT for r in rows}


def _image_day_counts(player, since=None, before=None):
    rows = labelled(player)
    if since is not None:
        rows = rows.filter(answered_at__date__gte=since)
    if before is not None:
        rows = rows.filter(answered_at__lt=before)
    rows = rows.annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone())).values("day").annotate(n=Count("id"))
    return {r["day"]: r["n"] for r in rows}


def _day_counts(player, since=None, before=None):
    out = _image_day_counts(player, since=since, before=before)
    for day, weighted in _source_day_counts(player, since=since, before=before).items():
        out[day] = out.get(day, 0) + weighted
    for day, weighted in _morph_day_counts(player, since=since, before=before).items():
        out[day] = out.get(day, 0) + weighted
    for day, weighted in _orient_day_counts(player, since=since, before=before).items():
        out[day] = out.get(day, 0) + weighted
    return out


def player_goal(player, day=None):
    """Today's daily goal for this player (from the last 60 days of play)."""
    from datetime import timedelta

    day = day or timezone.localdate()
    counts = _day_counts(player, since=day - timedelta(days=60))
    return goal_history(counts, day)[day]


def labelled(player, **filters):
    return GameAnswer.objects.filter(player=player, skipped=False, **filters)


def active_days(player):
    """The set of calendar days (server time) on which the player answered something."""
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import PROPAGATABLE_ORIENTATIONS

    days = set(
        GameAnswer.objects.filter(player=player, skipped=False)
        .annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone()))
        .values_list("day", flat=True).distinct()
    )
    source_days = (
        FactGameAnswer.objects.filter(player=player, source_shown=True, choice__in=JUDGED, answered_at__isnull=False)
        .annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone()))
        .values_list("day", flat=True).distinct()
    )
    morph_days = (
        MorphGameAnswer.objects.filter(player=player, choice__in=MORPH_JUDGED, answered_at__isnull=False)
        .annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone()))
        .values_list("day", flat=True).distinct()
    )
    orient_days = (
        OrientGameAnswer.objects.filter(
            player=player, choice__in=PROPAGATABLE_ORIENTATIONS, answered_at__isnull=False
        )
        .annotate(day=TruncDate("answered_at", tzinfo=timezone.get_current_timezone()))
        .values_list("day", flat=True).distinct()
    )
    return days | set(source_days) | set(morph_days) | set(orient_days)


def goal_days(player):
    """
    The days on which the player reached that day's daily goal (each day against its own goal, see goal_history).
    Only these days make a streak (issue #423): playing a few beetles doesn't keep it going, reaching the goal does.
    """
    counts = _day_counts(player)
    if not counts:
        return set()
    goals = goal_history(counts, max(counts))
    return {day for day, n in counts.items() if n >= goals.get(day, daily_goal())}


def streak_days(days, today=None):
    """Consecutive days ending today (or yesterday: the streak is still alive until the day is over)."""
    today = today or timezone.localdate()
    day = today if today in days else today - timedelta(days=1)
    n = 0
    while day in days:
        n += 1
        day -= timedelta(days=1)
    return n


def progress(player, info=None, day_counts=None):
    """What the home page and the feed's little chip show."""
    from . import game_levels

    today_date = timezone.localdate()
    if day_counts is None:
        image_counts = _image_day_counts(player)
        source_counts = _source_day_counts(player)
        morph_counts = _morph_day_counts(player)
        orient_counts = _orient_day_counts(player)
    else:
        image_counts, source_counts, morph_counts, orient_counts = day_counts
    total = sum(image_counts.values())
    counts = dict(image_counts)
    for day, weighted in source_counts.items():
        counts[day] = counts.get(day, 0) + weighted
    for day, weighted in morph_counts.items():
        counts[day] = counts.get(day, 0) + weighted
    for day, weighted in orient_counts.items():
        counts[day] = counts.get(day, 0) + weighted
    today = counts.get(today_date, 0)
    since_60 = today_date - timedelta(days=60)
    counts_60 = {day: n for day, n in counts.items() if day >= since_60}
    goal = goal_history(counts_60, today_date)[today_date]
    if counts:
        goals = goal_history(counts, max(counts))
        achieved_days = {day for day, n in counts.items() if n >= goals.get(day, daily_goal())}
    else:
        achieved_days = set()
    level = game_levels.for_player(player) if info is None else info
    ranks = game_levels.rank_for(player, info=level, answered=total)
    return {
        "rank": ranks["rank"], "rank_next": ranks["next"],
        "total": total, "today": today, "goal": goal, "goal_met": today >= goal,
        "streak": streak_days(achieved_days, today=today_date),
        "level": level["level"], "level_name": level["name"], "proposals": level["proposals"],
        "perks": sorted(level["perks"]),
        "accuracy": level["accuracy"],
        "checks": level["checks"],
        "to_next": level["next"]["points_needed"] if level["next"] else None,
        "next": level["next"],
        "level_progress": round(level["progress"], 3),
        "score": round(level["score"]),
        "next_at": level["next"]["points"] if level["next"] else None,
    }


# ---------------------------------------------------------------------------
# Badges
# ---------------------------------------------------------------------------
BADGES = OrderedDict([
    # key: (name, how to get it, icon, shown_during_play)
    ("first", ("First steps", "Label your first beetle", "fi-rr-flag", True)),
    ("ten", ("Warming up", "Label 10 beetles", "fi-rr-fire-flame-curved", True)),
    ("hundred", ("Centurion", "Label 100 beetles", "fi-rr-medal", True)),
    ("thousand", ("Thousand eyes", "Label 1,000 beetles", "fi-rr-eye", True)),
    ("streak3", ("On a roll", "Reach your daily goal 3 days in a row", "fi-rr-calendar", True)),
    ("streak7", ("Week warrior", "Reach your daily goal 7 days in a row", "fi-rr-calendar-check", True)),
    ("streak30", ("Habitat regular", "Reach your daily goal 30 days in a row", "fi-rr-trophy", True)),
    ("goal", ("Goal getter", "Reach the daily goal", "fi-rr-bullseye-arrow", True)),
    ("both", ("All-rounder", "Play more than one game", "fi-rr-apps", True)),
    ("species1", ("Species spotter", "Name a species we know the answer to", "fi-rr-search", False)),
    ("species25", ("Sharp eyes", "Name 25 species we know the answer to", "fi-rr-star", False)),
    ("expert", ("Trusted expert", "Become a Naming expert in a taxon", "fi-rr-shield-check", False)),
    # harder, and some very specific
    ("fivehundred", ("Field season", "Label 500 beetles", "fi-rr-leaf", True)),
    ("tenthousand", ("Ten thousand eyes", "Label 10,000 beetles", "fi-rr-binoculars", True)),
    ("streak100", ("Centennial", "Reach your daily goal 100 days in a row", "fi-rr-calendar-star", True)),
    ("streak365", ("Year of the beetle", "Reach your daily goal 365 days in a row", "fi-rr-sun", True)),
    ("marathon", ("Marathon", "Label 200 beetles in one day", "fi-rr-running", True)),
    ("goal7", ("Creature of habit", "Reach the daily goal on 7 days", "fi-rr-calendar-check", True)),
    ("nightowl", ("Night owl", "Play between midnight and 4 am", "fi-rr-moon", True)),
    ("earlybird", ("Early bird", "Play between 5 and 6 am", "fi-rr-sunrise", True)),
    ("species100", ("Eagle eye", "Name 100 species we know the answer to", "fi-rr-eye", False)),
    ("flawless", ("Flawless", "20 checked beetles in a row, every rank correct", "fi-rr-diamond", False)),
    ("genera10", ("Genus hopper", "Name the correct species in 10 different genera", "fi-rr-shuffle", False)),
    ("genera50", ("Taxonomic tourist", "Name the correct species in 50 different genera", "fi-rr-globe", False)),
    ("platypod", ("Pinhole borer", "Name 25 Platypodinae species correctly", "fi-rr-bullseye", False)),
    ("similar50", ("Family resemblance", "50 Similarity answers exactly correct", "fi-rr-link", False)),
    ("twins", ("Doppelganger", "Spot 10 pairs of the very same species", "fi-rr-copy", False)),
    ("comeback", ("Comeback", "Get a beetle correct the second time", "fi-rr-refresh", False)),
    ("ahead", ("Ahead of the curators", "10 answers proven correct after curators reviewed them", "fi-rr-time-forward", False)),
    ("curator", ("Sharp-eyed", "3 of your reports led to a fix", "fi-rr-flag-alt", False)),
    ("discovery3", ("Explorer", "Find 3 new species", "fi-rr-map", False)),
    ("expert5", ("Polymath", "Be a Naming expert in 5 taxa", "fi-rr-graduation-cap", False)),
    ("king", ("Royalty", "Reach the top level", "fi-rr-crown", False)),
    ("discovery", ("New species finder", "Name a species the gallery had never validated, confirmed later by a curator", "fi-rr-sparkles", False)),
    # round 4 (#608): a few more, some of them strange
    ("fullhouse", ("Full house", "A perfect 25-beetle Find Them All grid", "fi-rr-grid", False)),
    ("imposters", ("Odd one hunter", "Find every odd one in 50 Odd One Out grids", "fi-rr-incognito", False)),
    ("splitter", ("Splitter", "Become a Distinction expert in a taxon", "fi-rr-split", False)),
    ("lumpsplit", ("Lumper and splitter", "Naming and Distinction expert in the same taxon", "fi-rr-arrows-repeat", False)),
    ("fungus", ("Fungus farmer", "Name 25 Xyleborini species correctly", "fi-rr-mushroom", False)),
    ("machine", ("Beat the machine", "5 checked beetles right where IBBI-AI was sure and wrong", "fi-rr-robot", False)),
    ("lonewolf", ("Lone wolf", "5 checked beetles right where most players were wrong", "fi-rr-paw", False)),
    ("weekend", ("Weekend naturalist", "Reach the daily goal on a Saturday and the Sunday after", "fi-rr-calendar-day", True)),
    ("leap", ("Leap beetle", "Play on 29 February", "fi-rr-frog", True)),
    ("fullmoon", ("Full moon", "Play on a night of the full moon", "fi-rr-moon-stars", True)),
    # Aspect & Morphology badges
    ("orient1", ("First aspect", "Classify your first beetle aspect", "fi-rr-eye", True)),
    ("orient50", ("Aspect spotter", "Classify 50 beetle aspects", "fi-rr-camera-rotate", True)),
    ("orient_proven", ("Proven aspect", "Become a proven Aspect player", "fi-rr-badge-check", False)),
    ("morph1", ("First trait", "Answer your first Morphology question", "fi-rr-marker", True)),
    ("morph50", ("Body mapper", "Answer 50 Morphology questions", "fi-rr-marker", True)),
    ("morph_proven", ("Anatomy spotter", "Become a proven Morphology player", "fi-rr-badge-check", False)),
    # Fact Check & Literature expertise (G5/G6)
    ("source1", ("First source", "Check your first source in Fact Check", "fi-rr-book-alt", True)),
    ("source10", ("Fact checker", "Check 10 sources in Fact Check", "fi-rr-book-open-cover", True)),
    ("source50", ("Library regular", "Check 50 sources in Fact Check", "fi-rr-bookmark", True)),
    ("source250", ("Archivist", "Check 250 sources in Fact Check", "fi-rr-diploma", True)),
    ("source_proven", ("Proven reader", "Become a proven reader in Fact Check", "fi-rr-badge-check", False)),
    ("source_flag1", ("Sharp reader", "Flag a fact that leads to an editor update", "fi-rr-flag", False)),
    ("source_flag10", ("Editor's ally", "10 flagged facts that led to editor updates", "fi-rr-megaphone", False)),
    ("recall1", ("Good memory", "Get your first memory recall check right without the source", "fi-rr-bulb", False)),
    ("recall25", ("Walking catalogue", "Get 25 memory recall checks right without the source", "fi-rr-lightbulb-on", False)),
    ("recall_streak10", ("Photographic", "Get 10 memory recall checks right in a row", "fi-rr-star", False)),
    ("fact_all_kinds", ("Well-read", "Check sources across all 5 kinds of facts", "fi-rr-layers", True)),
    ("fact_hosts25", ("Botanist", "Check 25 host plant sources", "fi-rr-leaf", True)),
    ("fact_places25", ("Cartographer", "Check 25 geographic distribution sources", "fi-rr-map-marker", True)),
    ("fact_lit_expert", ("Literature expert", "Become a Literature expert in a beetle group", "fi-rr-graduation-cap", False)),
    ("complete_expert", ("Complete expert", "Hold Naming, Distinction, and Literature expertise in the same beetle group", "fi-rr-crown", False)),
])


def _extra_answer_querysets(player, before=None):
    """Non-skipped answer querysets for Orientation, Morphology, and Fact Check up to ``before``."""
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import PROPAGATABLE_ORIENTATIONS

    o_qs = OrientGameAnswer.objects.filter(
        player=player, choice__in=PROPAGATABLE_ORIENTATIONS, answered_at__isnull=False
    )
    m_qs = MorphGameAnswer.objects.filter(player=player, choice__in=MORPH_JUDGED, answered_at__isnull=False)
    f_qs = FactGameAnswer.objects.filter(player=player, choice__in=FACT_JUDGED, answered_at__isnull=False)
    if before is not None:
        o_qs = o_qs.filter(answered_at__lt=before)
        m_qs = m_qs.filter(answered_at__lt=before)
        f_qs = f_qs.filter(answered_at__lt=before)
    return o_qs, m_qs, f_qs


def _day_hour_rows(qs, tz):
    """[(day, hour, count)] grouped by local calendar day and hour in one query."""
    return list(
        qs.annotate(
            day=TruncDate("answered_at", tzinfo=tz),
            h=ExtractHour("answered_at", tzinfo=tz),
        )
        .values("day", "h")
        .annotate(n=Count("id"))
        .values_list("day", "h", "n")
    )


def _orient_badges(player, o_qs, before=None, *, o_count=None, proven=None):
    """Orientation count and proven badges."""
    from .orient_game_models import OrientGamePlayer

    have = set()
    n = o_qs.count() if o_count is None else o_count
    if n >= 1:
        have.add("orient1")
    if n >= 50:
        have.add("orient50")
    if before is None:
        is_proven = (
            OrientGamePlayer.objects.filter(pk=player.pk, proven=True).exists()
            if proven is None
            else bool(proven)
        )
        if is_proven:
            have.add("orient_proven")
    return have


def _morph_badges(player, m_qs, before=None, *, m_count=None, proven=None):
    """Morphology count and proven badges."""
    from .morph_game_models import MorphGamePlayer

    have = set()
    n = m_qs.count() if m_count is None else m_count
    if n >= 1:
        have.add("morph1")
    if n >= 50:
        have.add("morph50")
    if before is None:
        is_proven = (
            MorphGamePlayer.objects.filter(pk=player.pk, proven=True).exists()
            if proven is None
            else bool(proven)
        )
        if is_proven:
            have.add("morph_proven")
    return have


def earned_badges(player, before=None, info=None):
    """The set of badge keys the player has earned, counting only answers before ``before`` if given."""
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED

    tz = timezone.get_current_timezone()
    answers = GameAnswer.objects.filter(player=player)
    if before is not None:
        answers = answers.filter(answered_at__lt=before)
    done = answers.filter(skipped=False)
    o_qs, m_qs, f_qs = _extra_answer_querysets(player, before=before)

    # Batched (day, hour) counts across all four answer tables in 4 single GROUP BY queries
    # (replaces 12+ separate day, hour, full-moon, and count queries).
    img_rows = _day_hour_rows(done, tz)
    o_rows = _day_hour_rows(o_qs, tz)
    m_rows = _day_hour_rows(m_qs, tz)
    f_base = FactGameAnswer.objects.filter(player=player, choice__in=FACT_JUDGED)
    if before is not None:
        f_base = f_base.filter(answered_at__lt=before)
    f_rows = list(
        f_base.annotate(
            day=TruncDate("answered_at", tzinfo=tz),
            h=ExtractHour("answered_at", tzinfo=tz),
        )
        .values("day", "h", "source_shown", "section")
        .annotate(n=Count("id"))
        .values_list("day", "h", "source_shown", "section", "n")
    )

    counts = {}
    hours = set()
    day_hours = set()
    total = 0
    for day, h, n in img_rows:
        total += n
        if day is not None:
            counts[day] = counts.get(day, 0) + n
            if h is not None:
                hours.add(h)
                day_hours.add((day, h))
    o_count = 0
    for day, h, n in o_rows:
        o_count += n
        if day is not None:
            counts[day] = counts.get(day, 0) + n * ORIENT_BEETLE_WEIGHT
            if h is not None:
                hours.add(h)
                day_hours.add((day, h))
    m_count = 0
    for day, h, n in m_rows:
        m_count += n
        if day is not None:
            counts[day] = counts.get(day, 0) + n * MORPH_BEETLE_WEIGHT
            if h is not None:
                hours.add(h)
                day_hours.add((day, h))
    f_any = 0
    f_dated_count = 0
    f_section_counts = Counter()
    f_recall_total = 0
    for day, h, src_shown, sec, n in f_rows:
        f_any += n
        if src_shown:
            f_section_counts[sec] += n
        else:
            f_recall_total += n
        if day is not None:
            f_dated_count += n
            if src_shown:
                counts[day] = counts.get(day, 0) + n * SOURCE_BEETLE_WEIGHT
            if h is not None:
                hours.add(h)
                day_hours.add((day, h))

    # Each day is judged against that day's own goal (it adapts, see goal_history)
    goals = goal_history(counts, max(counts)) if counts else {}
    per_day = [{"day": day, "n": n, "goal": goals.get(day, daily_goal())} for day, n in counts.items()]
    goal_days_any = any(row["n"] >= row["goal"] for row in per_day)
    # The longest run of days with the goal reached, up to the cut-off (only goal days make a streak, #423)
    best = _best_streak({row["day"] for row in per_day if row["n"] >= row["goal"]})

    # One conditional aggregate over GameAnswer replaces 10+ separate count/distinct/exists queries
    # and provides exact short-circuit gates for flawless, fullhouse, imposters, machine, and lonewolf.
    known_q = (Q(is_check=True) | Q(validated_later=True)) & Q(skipped=False, score_hold=False)
    first_q = known_q & Q(is_retry=False)
    right_species_q = first_q & Q(mode="classify", correct_species=True)
    exact_pair_q = (
        first_q
        & Q(mode="pair")
        & (Q(correct_subfamily__isnull=True) | Q(correct_subfamily=True))
        & (Q(correct_tribe__isnull=True) | Q(correct_tribe=True))
        & (Q(correct_genus__isnull=True) | Q(correct_genus=True))
        & (Q(correct_species__isnull=True) | Q(correct_species=True))
    )
    comeback_q = (
        Q(is_retry=True, correct_species=True)
        | Q(is_retry=True, mode="classify", correct_genus=True, species="")
    )
    agg = answers.aggregate(
        distinct_modes=Count("mode", filter=Q(skipped=False), distinct=True),
        species_checks=Count("id", filter=Q(is_check=True, is_retry=False, correct_species=True, score_hold=False)),
        genera=Count("ref_genus", filter=right_species_q, distinct=True),
        platypod=Count("id", filter=right_species_q & Q(ref_subfamily__iexact="Platypodinae")),
        fungus=Count("id", filter=right_species_q & Q(ref_tribe__iexact="Xyleborini")),
        exact_pairs=Count("id", filter=exact_pair_q),
        twins=Count("id", filter=exact_pair_q & Q(pair_answer="species")),
        comeback=Count("id", filter=comeback_q),
        ahead=Count("id", filter=Q(validated_later=True, correct_species=True)),
        classify_first=Count("id", filter=first_q & Q(mode="classify")),
        right_species_n=Count("id", filter=right_species_q),
        select_first=Count("id", filter=first_q & Q(mode="select")),
        odd_first=Count("id", filter=first_q & Q(mode="odd")),
    )

    have = set()
    for key, needed in (("first", 1), ("ten", 10), ("hundred", 100), ("thousand", 1000)):
        if total >= needed:
            have.add(key)
    for key, needed in (("streak3", 3), ("streak7", 7), ("streak30", 30)):
        if best >= needed:
            have.add(key)
    if goal_days_any:
        have.add("goal")
    distinct_modes = (agg["distinct_modes"] or 0) + int(o_count > 0) + int(m_count > 0) + int(f_dated_count > 0)
    if distinct_modes >= 2:
        have.add("both")
    right_species = agg["species_checks"] or 0
    if right_species >= 1:
        have.add("species1")
    if right_species >= 25:
        have.add("species25")
    if right_species >= 100:
        have.add("species100")

    have |= _harder_badges(
        player, answers, done, total, best, per_day, hours=hours, agg=agg,
    )
    have |= _calendar_badges(done, per_day, day_hours=day_hours)

    if before is None:
        from django.contrib.auth import get_user_model

        from .game_levels import for_player
        from .game_trust import distinction_experts, skills_for

        proven_row = (
            get_user_model()
            .objects.filter(pk=player.pk)
            .values_list(
                "orient_game_player__proven",
                "morph_game_player__proven",
                "fact_game_reader__proven",
            )
            .first()
        )
        orient_proven, morph_proven, fact_reader_proven = (
            tuple(bool(v) for v in proven_row) if proven_row else (False, False, False)
        )
        have |= _orient_badges(player, o_qs, before=None, o_count=o_count, proven=orient_proven)
        have |= _morph_badges(player, m_qs, before=None, m_count=m_count, proven=morph_proven)

        proven = {(s.rank, s.branch.lower()) for s in skills_for(player) if s.proven}
        if proven:
            have.add("expert")
        if len(proven) >= 5:
            have.add("expert5")
        apart = {(rank, branch.lower()) for rank, branch in distinction_experts(player)}
        if apart:
            have.add("splitter")
        if apart & proven:
            have.add("lumpsplit")
        have |= _fact_badges(
            player, before=None, f_any=f_any, section_counts=f_section_counts,
            recall_total=f_recall_total, proven_reader=fact_reader_proven, naming=proven, apart=apart,
        )
        finds = player.species_discoveries.count()
        if finds:
            have.add("discovery")
        if finds >= 3:
            have.add("discovery3")
        if player.game_reports.filter(status="corrected").count() >= 3:
            have.add("curator")
        level_info = for_player(player) if info is None else info
        if level_info["next"] is None:
            have.add("king")
    else:
        have |= _orient_badges(player, o_qs, before=before, o_count=o_count)
        have |= _morph_badges(player, m_qs, before=before, m_count=m_count)
        have |= _fact_badges(
            player, before=before, f_any=f_any, section_counts=f_section_counts, recall_total=f_recall_total,
        )
    return have


def _harder_badges(player, answers, done, total, best, per_day, extra_qss=(), *, hours=None, agg=None):
    """The harder badges that come from answers (see BADGES)."""
    have = set()
    for key, needed in (("fivehundred", 500), ("tenthousand", 10000)):
        if total >= needed:
            have.add(key)
    for key, needed in (("streak100", 100), ("streak365", 365)):
        if best >= needed:
            have.add(key)
    day_counts = [row["n"] for row in per_day]
    if any(n >= 200 for n in day_counts):
        have.add("marathon")
    if sum(1 for row in per_day if row["n"] >= row["goal"]) >= 7:
        have.add("goal7")
    if hours is None:
        tz = timezone.get_current_timezone()
        hours = set()
        for qs in (done, *extra_qss):
            hours |= set(qs.annotate(h=ExtractHour("answered_at", tzinfo=tz)).values_list("h", flat=True).distinct())
    if hours & {0, 1, 2, 3}:
        have.add("nightowl")
    if 5 in hours:
        have.add("earlybird")
    known = answers.filter(Q(is_check=True) | Q(validated_later=True), skipped=False, score_hold=False)
    first = known.filter(is_retry=False)
    right_species = first.filter(mode="classify", correct_species=True)

    if agg is not None:
        genera = agg["genera"] or 0
        platypod = agg["platypod"] or 0
        fungus = agg["fungus"] or 0
        exact_pairs_n = agg["exact_pairs"] or 0
        twins_n = agg["twins"] or 0
        comeback_ok = (agg["comeback"] or 0) > 0
        ahead_n = agg["ahead"] or 0
        classify_first_n = agg["classify_first"] or 0
        select_first_n = agg["select_first"] or 0
        odd_first_n = agg["odd_first"] or 0
        right_species_n = agg["right_species_n"] or 0
    else:
        genera = right_species.values("ref_genus").distinct().count()
        platypod = right_species.filter(ref_subfamily__iexact="Platypodinae").count()
        fungus = right_species.filter(ref_tribe__iexact="Xyleborini").count()
        exact_pairs = first.filter(mode="pair").exclude(
            Q(correct_subfamily=False) | Q(correct_tribe=False) | Q(correct_genus=False) | Q(correct_species=False)
        )
        exact_pairs_n = exact_pairs.count()
        twins_n = exact_pairs.filter(pair_answer="species").count()
        comeback_ok = (
            answers.filter(is_retry=True, correct_species=True).exists()
            or answers.filter(is_retry=True, mode="classify", correct_genus=True, species="").exists()
        )
        ahead_n = answers.filter(validated_later=True, correct_species=True).count()
        classify_first_n = select_first_n = odd_first_n = right_species_n = None

    if genera >= 10:
        have.add("genera10")
    if genera >= 50:
        have.add("genera50")
    if platypod >= 25:
        have.add("platypod")
    if fungus >= 25:
        have.add("fungus")
    have |= _skill_badges(
        player, first, right_species,
        select_first=select_first_n, odd_first=odd_first_n, right_species_n=right_species_n,
    )
    if exact_pairs_n >= 50:
        have.add("similar50")
    if twins_n >= 10:
        have.add("twins")
    if comeback_ok:
        have.add("comeback")
    if ahead_n >= 10:
        have.add("ahead")
    if classify_first_n is None or classify_first_n >= 20:
        run = longest = 0
        for oks in first.filter(mode="classify").order_by("answered_at").values_list(
                "correct_subfamily", "correct_tribe", "correct_genus", "correct_species"):
            judged = [ok for ok in oks if ok is not None]
            run = run + 1 if judged and all(judged) else 0
            longest = max(longest, run)
        if longest >= 20:
            have.add("flawless")
    return have


def _skill_badges(player, first, right_species, *, select_first=None, odd_first=None, right_species_n=None):
    """Full house, Odd one hunter, Beat the machine and Lone wolf (#608), from scored answers."""
    from .game import game_setting
    from .models import AnswerPoints, ModelPrediction

    have = set()
    points = AnswerPoints.objects.filter(answer__in=first)
    if select_first is None or select_first > 0:
        full = points.filter(answer__mode="select", detail__perfect=True).values_list("answer__tiles", flat=True)
        if any(len(tiles or []) >= 25 for tiles in full):
            have.add("fullhouse")
    if odd_first is None or odd_first >= 50:
        grids = points.filter(answer__mode="odd", detail__right=True).values_list("detail", flat=True)
        if sum(1 for d in grids if d.get("right") is True and "missed" not in (d.get("tiles") or [])) >= 50:
            have.add("imposters")
    if right_species_n is None or right_species_n >= 5:
        roi_counts = Counter(rid for rid in right_species.values_list("roi_id", flat=True) if rid is not None)
        if sum(roi_counts.values()) >= 5:
            roi_ids = list(roi_counts)
            # IBBI-AI sure of another species than the one the beetle is (GAME_AI_SURE_FROM, as the grids' "sure")
            sure = game_setting("GAME_AI_SURE_FROM", 0.9)
            fooled_rois = set(
                ModelPrediction.objects.filter(roi_id__in=roi_ids, confidence__gte=sure)
                .exclude(valid_species_id=F("roi__depicts_valid_name_id"))
                .values_list("roi_id", flat=True)
                .distinct()
            )
            if sum(roi_counts[rid] for rid in fooled_rois) >= 5:
                have.add("machine")
            # Most of the other players who named the beetle got its species wrong (at least two of them)
            lone_rois = (
                GameAnswer.objects.filter(roi_id__in=roi_ids, mode="classify", skipped=False)
                .exclude(player=player)
                .values("roi_id")
                .annotate(
                    others_wrong=Count("id", filter=Q(correct_species=False)),
                    others_right=Count("id", filter=Q(correct_species=True)),
                )
                .filter(others_wrong__gte=2, others_wrong__gt=F("others_right"))
                .values_list("roi_id", flat=True)
            )
            if sum(roi_counts[rid] for rid in lone_rois) >= 5:
                have.add("lonewolf")
    return have


# The moon (#608): new on 6 January 2000 at 18:14 UTC, and full half a synodic month after each new moon
NEW_MOON = datetime(2000, 1, 6, 18, 14, tzinfo=dt_timezone.utc)
SYNODIC_DAYS = 29.530588853


def moon_age(when):
    """Days since the last new moon at ``when`` (an aware datetime), 0 up to 29.53; the moon is full at about 14.77."""
    return ((when - NEW_MOON).total_seconds() / 86400) % SYNODIC_DAYS


def full_moon_night(when):
    """Whether ``when`` is at night (6 pm to 6 am, local time) within a day of the full moon."""
    local = timezone.localtime(when)
    return (local.hour >= 18 or local.hour < 6) and abs(moon_age(when) - SYNODIC_DAYS / 2) <= 1.0


def _calendar_badges(done, per_day, extra_qss=(), *, day_hours=None):
    """Weekend naturalist, Leap beetle and Full moon (#608), from the days and nights the player played."""
    have = set()
    days = {row["day"] for row in per_day}
    goal_days = {row["day"] for row in per_day if row["n"] >= row["goal"]}
    if any(d.weekday() == 5 and d + timedelta(days=1) in goal_days for d in goal_days):
        have.add("weekend")
    if any((d.month, d.day) == (2, 29) for d in days):
        have.add("leap")
    zone = timezone.get_current_timezone()
    near_full = {d for d in days if abs(moon_age(datetime(d.year, d.month, d.day, 12, tzinfo=zone)) - SYNODIC_DAYS / 2) <= 2}
    if near_full:   # only then is it worth looking at the hours
        if day_hours is not None:
            nights = {(d, h) for d, h in day_hours if d in near_full}
        else:
            nights = set()
            for qs in (done, *extra_qss):
                nights |= set(
                    qs.annotate(day=TruncDate("answered_at", tzinfo=zone), h=ExtractHour("answered_at", tzinfo=zone))
                    .filter(day__in=near_full)
                    .values_list("day", "h")
                    .distinct()
                )
        if any(full_moon_night(datetime(d.year, d.month, d.day, h, 30, tzinfo=zone)) for d, h in nights):
            have.add("fullmoon")
    return have


def _fact_badges(
    player, before=None, *, f_any=None, section_counts=None, recall_total=None,
    proven_reader=None, naming=None, apart=None,
):
    """Fact Check, recall, Literature expert, and Complete expert badges (G5/G6)."""
    from . import fact_game
    from .fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
    from .fact_game_rules import JUDGED, SECTIONS

    if f_any is not None and f_any == 0:
        return set()
    qs = FactGameAnswer.objects.filter(player=player, choice__in=JUDGED)
    if before is not None:
        qs = qs.filter(answered_at__lt=before)
    if f_any is None and not qs.exists():
        return set()
    have = set()
    if section_counts is None:
        section_counts = dict(
            qs.filter(source_shown=True).values("section").annotate(n=Count("id")).values_list("section", "n")
        )
    sources = sum(section_counts.values())
    for key, needed in (("source1", 1), ("source10", 10), ("source50", 50), ("source250", 250)):
        if sources >= needed:
            have.add(key)
    if set(SECTIONS).issubset(sec for sec, n in section_counts.items() if n > 0):
        have.add("fact_all_kinds")
    if section_counts.get("hosts", 0) >= 25:
        have.add("fact_hosts25")
    if section_counts.get("places", 0) >= 25:
        have.add("fact_places25")

    if recall_total is None or recall_total > 0:
        recall_rows = list(
            qs.filter(source_shown=False, right__isnull=False)
            .order_by("answered_at", "pk")
            .values_list("right", flat=True)
        )
        recall_ok = sum(1 for ok in recall_rows if ok)
        if recall_ok >= 1:
            have.add("recall1")
        if recall_ok >= 25:
            have.add("recall25")
        run = best_run = 0
        for ok in recall_rows:
            run = run + 1 if ok else 0
            best_run = max(best_run, run)
        if best_run >= 10:
            have.add("recall_streak10")

    if before is None:
        is_reader_proven = (
            FactGameReader.objects.filter(pk=player.pk, proven=True).exists()
            if proven_reader is None
            else bool(proven_reader)
        )
        if is_reader_proven:
            have.add("source_proven")
        flags = fact_game.flags_that_led_to_update([player.pk]).get(player.pk, 0)
        if flags >= 1:
            have.add("source_flag1")
        if flags >= 10:
            have.add("source_flag10")
        lit_proven = list(PlayerFactSkill.objects.filter(player=player, proven=True).values_list("rank", "branch"))
        if lit_proven:
            have.add("fact_lit_expert")
            if naming is not None and apart is not None:
                branch_to_child = {"subfamily": "tribe", "tribe": "genus", "genus": "species"}
                if any(
                    branch_to_child.get(rank)
                    and (branch_to_child[rank], branch.lower()) in naming
                    and (branch_to_child[rank], branch.lower()) in apart
                    for rank, branch in lit_proven
                ):
                    have.add("complete_expert")
            elif fact_game.complete_experts(player, naming=naming, distinction=apart):
                have.add("complete_expert")
    return have


def _best_streak(days):
    best = run = 0
    previous = None
    for day in sorted(days):
        run = run + 1 if previous is not None and day - previous == timedelta(days=1) else 1
        best = max(best, run)
        previous = day
    return best


# How hard each badge is, on the site's one scale (game_scale.py), like the levels: the easiest red, then orange,
# yellow, green, and the two hardest deep green and glowing like the top level.
# Badges are the one exception to "blue is IBBI-AI, purple the players" (#608): the hardest are blue, and the strange
# or secret ones purple. Royalty stays with the top level's colour.
BADGE_TIERS = {
    "fair": ("first", "ten", "goal", "both", "streak3", "orient1", "morph1", "source1", "recall1"),
    "decent": ("hundred", "streak7", "species1", "comeback", "orient50", "morph50", "source10", "source_flag1"),
    "good": ("thousand", "streak30", "goal7", "species25", "fivehundred", "genera10", "similar50", "weekend",
             "orient_proven", "morph_proven",
             "source50", "fact_all_kinds", "fact_hosts25", "fact_places25", "recall25"),
    "great": ("expert", "species100", "platypod", "ahead", "curator", "marathon", "streak100", "discovery3",
              "genera50", "fullhouse", "imposters", "splitter", "fungus",
              "source250", "source_proven", "source_flag10", "recall_streak10", "fact_lit_expert"),
    "excellent": ("king", "complete_expert"),
    "blue": ("flawless", "expert5", "tenthousand", "streak365", "discovery", "lumpsplit", "machine"),
    "purple": ("nightowl", "earlybird", "twins", "lonewolf", "leap", "fullmoon"),
}
# Each tier as a colour, for drawing (a new badge's confetti)
BADGE_HEX = {**HEX, "blue": "#3b82f6", "purple": "#a855f7"}
BADGE_TIER = {key: tier for tier, keys in BADGE_TIERS.items() for key in keys}


def badge_tier(key):
    return BADGE_TIER.get(key, "fair")


def badge_cards(player, info=None):
    """All badges for display: earned or not, with their step on the scale."""
    have = earned_badges(player, info=info)
    return [
        {"key": key, "name": name, "how": how, "icon": icon, "earned": key in have, "tier": badge_tier(key)}
        for key, (name, how, icon, _) in BADGES.items()
    ]


# ---------------------------------------------------------------------------
# While playing: little celebrations that say nothing about accuracy
# ---------------------------------------------------------------------------
MILESTONES = (10, 25, 50, 100, 250, 500, 1000)


def play_events(player, before, badges=True, now=None, answered_at=None, source="image"):
    """
    What to celebrate after an answer, given ``before`` (the dict progress() returned before it) .
    Returns a list of {"kind", "title", "text"} for the feed to show as a toast. With ``badges``, also one event for
    each badge that answer earned (new_badges): {"kind": "badge", "title": "text", "icon", "tier", "colour"}.
    """
    now = progress(player) if now is None else now
    events = []
    if now["level"] > before["level"]:
        from .game_levels import FACT_CHECK, GAME_PERK, MORPHOLOGY, PERKS, PROPOSALS, level_icon
        gained = [p for p in now["perks"] if p not in before["perks"]]
        games = set(GAME_PERK.values()) | {MORPHOLOGY, FACT_CHECK}   # a game's name keeps its capitals ("Odd One Out")
        unlocked = " Unlocked: " + ", ".join(PERKS[p][0] if p in games else PERKS[p][0].lower() for p in gained) + "." if gained else ""
        # the pop-up and its confetti take the new level's colour on the scale
        events.append({"kind": "level", "title": f"Level {now['level']}", "text": f"You are now a {now['level_name']}.{unlocked}",
                       "level": now["level"], "level_name": now["level_name"],
                       "unlocked": [PERKS[p][0] for p in gained],
                       "icon": level_icon(now["level"]), "step": level_step(now["level"]),
                       "badge": level_classes(now["level"]), "colour": level_hex(now["level"])})
        if PROPOSALS in gained:
            events.append({"kind": "proposals", "title": "Your labels now count", "text": PERKS[PROPOSALS][1]})
    if before.get("rank") and now["rank"] != before["rank"]:
        from .game_levels import RANK_ORDER
        if RANK_ORDER.index(now["rank"]) > RANK_ORDER.index(before["rank"]):
            events.append({"kind": "rank", "title": f"{now['rank'].capitalize()} unlocked",
                           "text": f"You can now name the {now['rank']} too." if now["rank"] != "species"
                           else "You can now name the species: every rank is open."})
    if now["goal_met"] and not before["goal_met"]:
        # reaching the goal is also what grows the streak: one toast for both
        streak = f" {now['streak']}-day streak!" if now["streak"] > 1 else ""
        events.append({"kind": "goal", "title": "Daily goal reached", "text": f"{now['goal']} beetles today.{streak}"})
    for milestone in MILESTONES:
        if before["total"] < milestone <= now["total"]:
            events.append({"kind": "milestone", "title": f"{milestone:,} beetles", "text": "That's a lot of beetles."})
    if badges:
        for key in new_badges(player, before, now, answered_at=answered_at, source=source):
            name, how, icon, _ = BADGES[key]
            tier = badge_tier(key)
            events.append({"kind": "badge", "title": name, "text": how, "icon": icon, "tier": tier,
                           "colour": BADGE_HEX[tier]})
    return events


COUNT_BADGES = (1, 10, 100, 500, 1000, 10000)   # the totals at which a count badge is earned (earned_badges)
HOUR_BADGES = {"nightowl": (0, 1, 2, 3), "earlybird": (5,)}


def _latest_answer_stamp(player, source="image"):
    """Return (answered_at, mode_or_none) for the player's latest non-skipped answer across games."""
    if source == "image":
        latest = GameAnswer.objects.filter(player=player).order_by("-answered_at", "-id").first()
        if latest is not None:
            if latest.skipped:
                return None, None
            return latest.answered_at, latest.mode
    o_qs, m_qs, f_qs = _extra_answer_querysets(player)
    candidates = []
    if source != "image":
        img = GameAnswer.objects.filter(player=player, skipped=False).order_by("-answered_at", "-id").values_list("answered_at", "mode").first()
        if img and img[0]:
            candidates.append((img[0], img[1]))
    for tag, qs in (("orient", o_qs), ("morph", m_qs), ("fact", f_qs)):
        if source in (tag, "any") or (source == "image" and not candidates):
            ts = qs.order_by("-answered_at", "-id").values_list("answered_at", flat=True).first()
            if ts:
                candidates.append((ts, tag))
    if not candidates:
        return None, None
    return max(candidates, key=lambda pair: pair[0])


def new_badges(player, before, now, answered_at=None, source="image"):
    """
    The badges the player's latest answer earned, of those shown during play (BADGES: accuracy waits for the recap),
    in BADGES' order. ``before`` and ``now`` are progress() around the answer. Works across all four answer tables
    (GameAnswer, OrientGameAnswer, MorphGameAnswer, FactGameAnswer).
    """
    mode = None
    when = answered_at
    if when is None:
        when, mode = _latest_answer_stamp(player, source=source)
    else:
        mode = source
    if when is None or not _badge_moment(player, before, now, when, source=source, mode=mode):
        return []
    had = earned_badges(player, before=when)
    have = earned_badges(player, before=when + timedelta(microseconds=1))
    return [key for key, (_, _, _, during_play) in BADGES.items() if during_play and key in have - had]


def _badge_moment(player, before, now, when, source="image", mode=None):
    """Whether the latest answer at ``when`` may have earned a badge shown during play: a few cheap checks."""
    from django.db.models.functions import ExtractHour

    if any(before["total"] < n <= now["total"] for n in COUNT_BADGES):
        return True
    if now["goal_met"] and not before["goal_met"]:   # the goal, the streaks, the weekend
        return True
    if before.get("today", 0) < 200 <= now["today"]:   # Marathon
        return True
    earlier_img = GameAnswer.objects.filter(player=player, skipped=False, answered_at__lt=when)
    o_earlier, m_earlier, f_earlier = _extra_answer_querysets(player, before=when)
    if source == "image" and mode:
        if not earlier_img.filter(mode=mode).exists():   # a new game: All-rounder
            return True
    elif mode == "orient":
        if o_earlier.count() in (0, 49):   # orient1, orient50, or first Orientation for All-rounder
            return True
    elif mode == "morph":
        if m_earlier.count() in (0, 49):   # morph1, morph50, or first Morphology for All-rounder
            return True
    elif mode == "fact":
        if f_earlier.filter(source_shown=True).count() in (0, 9, 49, 249):
            return True
        if f_earlier.count() == 0:
            return True
    zone = timezone.get_current_timezone()
    local = timezone.localtime(when)
    all_earlier = (earlier_img, o_earlier, m_earlier, f_earlier)
    for hours in HOUR_BADGES.values():
        if local.hour in hours:
            return not any(
                qs.annotate(h=ExtractHour("answered_at", tzinfo=zone)).filter(h__in=hours).exists()
                for qs in all_earlier
            )
    if (local.month, local.day) == (2, 29):
        return not any(qs.filter(answered_at__month=2, answered_at__day=29).exists() for qs in all_earlier)
    if full_moon_night(when):
        from django.core.cache import cache   # worked out once a night, not on every answer of it
        return cache.add(f"game:fullmoon-checked:{player.pk}:{local.date()}", 1, 60 * 60 * 24)
    return False


def recap(player, since, until=None):
    """
    What to show when they leave: this sitting's numbers across all four games (image games, Orientation,
    Morphology, Fact Check), the streak, any badge they earned, and (only now) how many checked items they got right.
    ``until`` ends a sitting that a later one followed.
    """
    from django.db.models import Sum

    from . import game, game_mode_stats
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .models import AnswerPoints
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import PROPAGATABLE_ORIENTATIONS, SKIP as ORIENT_SKIP

    wq = game_mode_stats._window_q(since, until)
    sitting = GameAnswer.objects.filter(player=player, answered_at__gte=since)
    o_sit = OrientGameAnswer.objects.filter(player=player).filter(wq)
    m_sit = MorphGameAnswer.objects.filter(player=player).filter(wq)
    f_sit = FactGameAnswer.objects.filter(player=player).filter(wq)
    if until is not None:
        sitting = sitting.filter(answered_at__lt=until)

    done = sitting.filter(skipped=False)
    judged_any = (
        Q(correct_subfamily__isnull=False) | Q(correct_tribe__isnull=False)
        | Q(correct_genus__isnull=False) | Q(correct_species__isnull=False)
    )
    scored = sitting.filter(judged_any, is_check=True, skipped=False, score_hold=False).exclude(mode="pair", pair_answer="unsure")
    partial_classify = Q(mode="classify") & (
        (~Q(ref_subfamily="") & Q(subfamily=""))
        | (~Q(ref_tribe="") & Q(tribe=""))
        | (~Q(ref_genus="") & Q(genus=""))
        | (~Q(ref_species="") & (Q(species="") | Q(genus="")))
    )
    img_right = (
        scored.exclude(correct_subfamily=False).exclude(correct_tribe=False)
        .exclude(correct_genus=False).exclude(correct_species=False)
        .exclude(partial_classify).count()
    )

    o_done = o_sit.filter(choice__in=PROPAGATABLE_ORIENTATIONS)
    o_scored = o_done.filter(Q(correct__isnull=False) | Q(points__lt=0))
    o_right = o_scored.filter(correct=True).count()
    o_skipped = o_sit.filter(choice=ORIENT_SKIP).count()

    m_done = m_sit.filter(choice__in=MORPH_JUDGED)
    m_scored = m_done.filter(Q(right__isnull=False) | Q(points__lt=0))
    m_right = m_scored.filter(right=True).count()
    m_skipped = m_sit.filter(choice=MorphGameAnswer.Choice.SKIP).count()

    f_done = f_sit.filter(choice__in=FACT_JUDGED)
    f_scored = f_done.filter(Q(proof__isnull=False) | Q(right__isnull=False) | Q(points__lt=0))
    f_right = f_done.filter(Q(proof=True) | Q(source_shown=False, right=True)).count()
    f_skipped = f_sit.filter(choice__in=(FactGameAnswer.Choice.SKIP, FactGameAnswer.Choice.NO_ACCESS)).count()

    # Compare earned_badges at both endpoints with explicit cutoffs so already-owned non-timestamped
    # badges (expert, splitter, lumpsplit, king, *_proven, etc.) never re-trigger as "New badge".
    until_ts = until or timezone.now()
    have = earned_badges(player, before=until_ts + timedelta(microseconds=1))
    had = earned_badges(player, before=since)
    new = [
        {"key": key, "name": BADGES[key][0], "how": BADGES[key][1], "icon": BADGES[key][2], "tier": badge_tier(key)}
        for key in BADGES if key in have and key not in had
    ]
    state = progress(player)
    points = (
        (AnswerPoints.objects.filter(answer__in=sitting).aggregate(s=Sum("points"))["s"] or 0.0)
        + (o_sit.aggregate(s=Sum("points"))["s"] or 0.0)
        + (m_sit.aggregate(s=Sum("points"))["s"] or 0.0)
        + (f_sit.aggregate(s=Sum("points"))["s"] or 0.0)
    )
    total_scored = scored.count() + o_scored.count() + m_scored.count() + f_scored.count()
    total_right = img_right + o_right + m_right + f_right
    total_labelled = done.count() + o_done.count() + m_done.count() + f_done.count()
    total_skipped = sitting.filter(skipped=True).count() + o_skipped + m_skipped + f_skipped
    accuracy = total_right / total_scored if total_scored else None
    challenge = game.target_difficulty(player)
    losses = game_mode_stats.all_mode_losses(player, since=since, until=until, include_items=True)
    return {
        "accuracy": accuracy, "accuracy_tier": value_step(accuracy),
        "challenge": round(challenge * 100), "challenge_tier": value_step(challenge),
        "points": round(points, 1),
        "labelled": total_labelled, "skipped": total_skipped,
        "scored": total_scored, "right": total_right,
        "streak": state["streak"], "level": state["level"], "level_name": state["level_name"],
        "today": state["today"], "goal": state["goal"], "badges": new,
        "losses": losses,
    }
