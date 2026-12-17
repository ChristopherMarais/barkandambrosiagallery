"""
The History page's filters (#574): one game (?game=orient|pair|morph_locate|odd|source|select|morph_pair|classify)
and a time period (Today by default, ?day=month, ?day=year, ?day=all, or an ISO date ?day=2026-10-05; legacy
?day=streak links stay supported silently without rendering a Streak filter chip). Days are the player's own
(the time zone the middleware activated), as for the daily goal.
"""
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.db.models import Q
from django.utils import dateformat, timezone

from . import game_levels, game_rewards

MODE_NAMES = {key: spec[1] for key, spec in game_levels.ALL_GAME_MODE_MAP.items()}
DEFAULT_DAY = "today"
ALL_DAY = "all"


def game(value):
    """The game key asked for (any of ALL_GAME_MODE_KEYS), or "" for every game."""
    return value if value in game_levels.ALL_GAME_MODE_MAP else ""


def game_name(key):
    """Canonical display label for one of ALL_GAME_MODE_KEYS, or "" if empty/unknown."""
    return MODE_NAMES.get(key, "")


def is_classic(game_key):
    """True when ``game_key`` is one of the 4 classic GameRound/GameAnswer modes."""
    return game_key in game_levels.GAMES


def day_window(player, value):
    """
    {"key", "first", "last", "start", "end", "heading"} for ?day=, or None for All time (?day=all).
    Defaults to Today when ?day= is omitted, empty, invalid, or in the future. ``start``/``end`` bound
    the answers (end excluded). Legacy ?day=streak stays silently supported for direct links.
    """
    today = timezone.localdate()
    last = today
    raw = (value or "").strip().lower()
    if raw == ALL_DAY:
        return None
    if raw in ("", DEFAULT_DAY):
        key, first, heading = DEFAULT_DAY, today, "Today"
    elif raw == "month":
        key, first, heading = "month", date(today.year, today.month, 1), "This month"
    elif raw == "year":
        key, first, heading = "year", date(today.year, 1, 1), "This year"
    elif raw == "streak":
        days = game_rewards.goal_days(player)
        n = game_rewards.streak_days(days, today)
        end = today if today in days else today - timedelta(days=1)
        first = end - timedelta(days=n - 1) if n else today
        key = "streak"
        heading = f"Your {n}-day streak" if n else "No streak yet"
    else:
        try:
            parsed = date.fromisoformat(raw)
        except ValueError:
            parsed = None
        if parsed is None or parsed > today:
            key, first, heading = DEFAULT_DAY, today, "Today"
        else:
            key, first, last, heading = parsed.isoformat(), parsed, parsed, dateformat.format(parsed, "l, M j")
    return {"key": key, "first": first, "last": last, "heading": heading,
            "start": _midnight(first), "end": _midnight(last + timedelta(days=1))}


def day_param(window):
    """Canonical ?day= query value for ``window`` ("" for Today default, "all" for unbounded)."""
    if window is None:
        return ALL_DAY
    return "" if window["key"] == DEFAULT_DAY else window["key"]


def _midnight(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def answers_q(game_key, window, prefix="", labelled=True):
    """
    The classic GameAnswer rows the filters keep, as a Q (``prefix`` "answers__" from a round).
    ``labelled=False`` keeps skipped ones too: they count no beetle but can carry points (a "not sure" in a grid).
    """
    q = Q(**{f"{prefix}skipped": False}) if labelled else Q()
    if game_key:
        q &= Q(**{f"{prefix}mode": game_key})
    if window:
        q &= Q(**{f"{prefix}answered_at__gte": window["start"], f"{prefix}answered_at__lt": window["end"]})
    return q


def query(game_key="", day="", **extra):
    """The query string for these filters, omitting empty values and the default Today period."""
    day_val = "" if day == DEFAULT_DAY else day
    return urlencode({k: v for k, v in {"game": game_key, "day": day_val, **extra}.items() if v})


def choices(game_key, window):
    """The two rows of filters: all 8 games (keeping the period) and the time periods (keeping the game)."""
    day = day_param(window)
    games = [{"label": "All", "url": "?" + query("", day), "active": not game_key}]
    games += [{"label": name, "url": "?" + query(key, day), "active": key == game_key}
              for key, name, *_ in game_levels.ALL_GAME_MODES]
    win_key = window["key"] if window else ALL_DAY
    days = [
        {"label": "Today", "url": "?" + query(game_key, ""), "active": win_key == DEFAULT_DAY},
        {"label": "This month", "url": "?" + query(game_key, "month"), "active": win_key == "month"},
        {"label": "This year", "url": "?" + query(game_key, "year"), "active": win_key == "year"},
        {"label": "All time", "url": "?" + query(game_key, ALL_DAY), "active": window is None},
    ]
    if window and win_key not in (DEFAULT_DAY, "month", "year", "streak"):
        days.append({"label": window["heading"], "url": "?" + query(game_key, win_key), "active": True})
    return games, days
