"""
Pages and JSON endpoints for the Beetle ID game. The game logic is in game.py and
expertise / trusted labels in game_trust.py.

Item payloads carry only an image URL and a bounding box: never the ROI id, its
label, or whether the item is a check, so the player cannot tell which answers are scored.
"""
import contextvars
import csv
import hashlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from functools import wraps
from types import SimpleNamespace

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, Max, OuterRef, Q, Sum
from django.db.models.functions import Lower
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET, require_POST

from . import fact_game, fact_game_scores, game, game_board, game_checked, game_discoveries, game_feedback, game_mode_stats, game_queue, game_levels, game_rewards, game_scoring, game_tips, game_trust, morph_game
from . import game_answer_review, game_applied, game_crops, game_history_rounds, image_previews
from . import game_grid_ladder, game_grow, game_warm
from . import game_taxa as taxa_tree
from . import orient_applied, orient_game, orient_game_rules, orient_game_scores, roi_reports
from .areas import (
    ANNOTATE, BOXES, GAME_ADMIN, GAME_EXPERTISE, GAME_FLAG, GAME_HISTORY, GAME_PLAY, GAME_STATISTICS,
    GAME_UNLOCKS, VALIDATE, area_required, has_area,
)
from .models import Beetles, GameAnswer, GameReport, GameRound, ImageLock, LabelReview, MorphGamePlayer, PlayerScore, RetroCredit, Taxon
from .predictions import suggestions_for

logger = logging.getLogger(__name__)

MODES = {m.value: m.label for m in GameRound.Mode}
# What players see. (The model keeps its own plain labels; changing those would need a migration.)
GAME_NAMES = {"classify": "Naming", "pair": "Similarity", "odd": "Odd One Out", "select": "Find Them All",
              "mixed": settings.GAME_DISPLAY_NAME}
GAME_TAGLINES = {
    "classify": "One beetle, four guesses: subfamily, tribe, genus, species. Go as deep as you dare.",
    "pair": "Two beetles. How close is the family? From total strangers to the very same species.",
    "odd": "Four beetles, one doesn't belong. Spot it.",
    "select": "Nine beetles. Select every one of a group.",
    "mixed": "Name beetles and spot family ties.",
}
PAIR_CHOICES = [(c.value, c.label) for c in GameAnswer.PairAnswer]
# Family Ties: the ladder from strangers (top) to the same species (bottom). "Not sure" is its own button.
RUNGS = [
    ("different", "Different subfamily", "strangers"),
    ("subfamily", "Same subfamily", "distant kin"),
    ("tribe", "Same tribe", "cousins"),
    ("genus", "Same genus", "siblings"),
    ("species", "Same species", "twins"),
]
MAX_RESPONSE_MS = 60 * 60 * 1000
DISCUSSIONS_URL = "https://github.com/ChristopherMarais/barkandambrosiagallery/discussions/categories/beetle-id-game"

# Canonical ROI / image report reasons imported from roi_reports.py (single source of truth).
# Blind gameplay only offers photo-only reasons; post-answer review also enables "Wrong name".
FEED_REPORT_REASONS = [(key, label) for key, label, _hint in roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY]
FEED_REPORT_HINTS = dict(roi_reports.ROI_REPORT_HINTS)
REVIEW_REPORT_REASONS = [(roi_reports.ROI_REPORT_REASON_WRONG_NAME[0], roi_reports.ROI_REPORT_REASON_WRONG_NAME[1])]
REPORT_NOTE_MAX = 1000   # as on the round review (GameReport.note)


def mode_url(key):
    """Canonical launch URL for one of game_levels.ALL_GAME_MODE_KEYS."""
    if key == "orient":
        return reverse("orient_game")
    if key in game.BUILDERS:
        return reverse("game_play", args=[key])
    if key == "morph_locate":
        try:
            return reverse("morph_locate_game")
        except NoReverseMatch:
            return f"{reverse('morph_game')}?submode=locate"
    if key == "morph_pair":
        try:
            return reverse("morph_pair_game")
        except NoReverseMatch:
            return f"{reverse('morph_game')}?submode=match"
    if key == "source":
        return reverse("fact_game")
    return reverse("game_play", args=["mixed"])


def mode_picker_context(player, current_mode="mixed", *, orient_on=None, morph_on=None, source_on=None, info=None):
    """Shared context for templates/beetles/includes/game_mode_picker.html across all 4 game shells."""
    info = game_levels.for_player(player) if info is None else info
    orient_avail = orient_game.available() if orient_on is None else bool(orient_on)
    morph_avail = morph_game.available() if morph_on is None else bool(morph_on)
    fact_avail = fact_game.available() if source_on is None else bool(source_on)
    avail_extra = {k for k, ok in (("orient", orient_avail), ("morph", morph_avail), ("fact", fact_avail)) if ok}

    unlocked = game_levels.unlocked_game_modes(player, info=info, available_extra=avail_extra)
    selected = game_levels.selected_modes_for(player, info=info, available_extra=avail_extra)
    unlocked_set = set(unlocked)
    selected_set = set(selected)
    all_selected = bool(unlocked_set) and selected_set == unlocked_set

    modes = []
    for key, name, level, _perk, icon in game_levels.ALL_GAME_MODES:
        if key == "orient" and not orient_avail:
            continue
        if key in ("morph_locate", "morph_pair") and not morph_avail:
            continue
        if key == "source" and not fact_avail:
            continue
        is_unlocked = key in unlocked_set
        modes.append({
            "key": key,
            "name": name,
            "level": level,
            "icon": icon,
            "unlocked": is_unlocked,
            "checked": is_unlocked and key in selected_set,
            "current": key == current_mode,
            "is_classic": key in game.BUILDERS,
            "url": mode_url(key),
            "lock_reason": "" if is_unlocked else f"{name} unlocks at Level {level}.",
        })

    if current_mode == "mixed":
        if all_selected or len(selected) == 0:
            active_label = "Games (All)"
            active_icon = "fi-rr-shuffle"
        elif len(selected) == 1:
            spec = game_levels.ALL_GAME_MODE_MAP[selected[0]]
            active_label = spec[1]
            active_icon = spec[4]
        else:
            active_label = f"{len(selected)} games"
            active_icon = "fi-rr-shuffle"
    elif current_mode in game_levels.ALL_GAME_MODE_MAP:
        spec = game_levels.ALL_GAME_MODE_MAP[current_mode]
        active_label = spec[1]
        active_icon = spec[4]
    elif current_mode == "morph":
        active_label = "Morphology"
        active_icon = "fi-rr-marker"
    else:
        active_label = "Games (All)"
        active_icon = "fi-rr-shuffle"

    return {
        "modes": modes,
        "selected_modes": selected,
        "all_selected": all_selected,
        "active_label": active_label,
        "active_icon": active_icon,
        "current_mode": current_mode,
        "choose_game": game_levels.CHOOSE_GAME in info["perks"],
        "choose_game_level": game_levels.perk_level(game_levels.CHOOSE_GAME),
        "prefs_url": reverse("game_prefs"),
        "mixed_url": reverse("game_play", args=["mixed"]),
    }


_UNSET = object()


def _morph_home_cards(player, morph_pair_locked, *, morph_player=_UNSET, by_fmt=_UNSET):
    """Return (morph_card, morph_locate_card, morph_pair_card) for Game Home."""
    from . import morph_game_rules
    from .morph_game_models import MorphGameAnswer

    p = MorphGamePlayer.objects.filter(pk=player.pk).first() if morph_player is _UNSET else morph_player
    locate_unlock_level = game_levels.morph_locate_level()
    pair_unlock_level = game_levels.morph_pair_level()
    morph_card = {
        "answers": p.answers if p else 0,
        "pins": p.pins if p else 0,
        "checks": p.checks if p else 0,
        "accuracy": (p.checks_right / p.checks) if (p and p.checks) else None,
        "points": round(p.points) if p else 0,
        "locked": False,
        "unlock_level": locate_unlock_level,
    }
    if by_fmt is _UNSET:
        by_fmt = {}
        for row in (
            MorphGameAnswer.objects.filter(player=player, choice__in=morph_game_rules.JUDGED)
            .values("format")
            .annotate(
                answers=Count("id"),
                pins=Count("id", filter=Q(pin_x__isnull=False)),
                checks=Count("id", filter=Q(right__isnull=False)),
                checks_right=Count("id", filter=Q(right=True)),
                points=Sum("points"),
            )
        ):
            by_fmt[row["format"]] = row

    loc = by_fmt.get(MorphGameAnswer.Format.CHECK_PHOTO)
    pair = by_fmt.get(MorphGameAnswer.Format.MATCH_BEETLE)
    if loc is None and pair is None and p and p.answers:
        loc_answers, loc_pins, loc_checks, loc_acc, loc_pts = (
            p.answers,
            p.pins,
            p.checks,
            (p.checks_right / p.checks) if p.checks else None,
            round(p.points),
        )
    elif loc is not None:
        loc_answers = loc["answers"] or 0
        loc_pins = loc["pins"] or 0
        loc_checks = loc["checks"] or 0
        loc_acc = (loc["checks_right"] / loc_checks) if loc_checks else None
        loc_pts = round(loc["points"] or 0)
    else:
        loc_answers, loc_pins, loc_checks, loc_acc, loc_pts = 0, 0, 0, None, 0

    if pair is not None:
        pair_answers = pair["answers"] or 0
        pair_checks = pair["checks"] or 0
        pair_acc = (pair["checks_right"] / pair_checks) if pair_checks else None
        pair_pts = round(pair["points"] or 0)
    else:
        pair_answers, pair_checks, pair_acc, pair_pts = 0, 0, None, 0

    morph_locate_card = {
        "answers": loc_answers,
        "pins": loc_pins,
        "checks": loc_checks,
        "accuracy": loc_acc,
        "points": loc_pts,
        "locked": False,
        "unlock_level": locate_unlock_level,
        "url": mode_url("morph_locate"),
        "name": game_levels.MORPH_LOCATE_NAME,
    }
    morph_pair_card = {
        "answers": pair_answers,
        "checks": pair_checks,
        "accuracy": pair_acc,
        "points": pair_pts,
        "locked": morph_pair_locked,
        "unlock_level": pair_unlock_level,
        "url": mode_url("morph_pair"),
        "name": game_levels.MORPH_PAIR_NAME,
    }
    return morph_card, morph_locate_card, morph_pair_card


def discussions_url():
    """Where players report bugs and suggest ideas (GitHub Discussions)."""
    return game.game_setting("GAME_DISCUSSIONS_URL", DISCUSSIONS_URL)


def _game_home_snapshot(player):
    """
    Load all per-player OneToOne summary rows and lightweight Exists flags for Play Home in a single query.
    Eliminates duplicate PlayerScore / GamePreference / OrientGamePlayer / MorphGamePlayer / FactGameReader lookups
    and skips idle-round, retro-credit, discovery, and empty-table aggregate queries when none exist.
    """
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .models import AnswerPoints, PlayerSkill, SpeciesDiscovery
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import JUDGED as ORIENT_JUDGED, PROPAGATABLE_ORIENTATIONS

    cutoff = timezone.now() - timedelta(minutes=game.IDLE_MINUTES)
    return (
        get_user_model()
        .objects.filter(pk=player.pk)
        .annotate(
            has_idle_round=Exists(
                GameRound.objects.filter(player_id=OuterRef("pk"), finished_at__isnull=True, started_at__lt=cutoff)
            ),
            has_unseen_retro=Exists(
                RetroCredit.objects.filter(player_id=OuterRef("pk"), seen_at__isnull=True)
            ),
            has_discovery_candidate=Exists(
                GameAnswer.objects.filter(
                    player_id=OuterRef("pk"),
                    new_species=True,
                    mode="classify",
                    skipped=False,
                    roi__bbox_is_validated=True,
                    roi__is_deleted=False,
                )
            ),
            has_unseen_discovery=Exists(
                SpeciesDiscovery.objects.filter(player_id=OuterRef("pk"), seen_at__isnull=True)
            ),
            has_proven_skill=Exists(
                PlayerSkill.objects.filter(player_id=OuterRef("pk"), proven=True)
            ),
            has_any_game_answer=Exists(GameAnswer.objects.filter(player_id=OuterRef("pk"))),
            has_labelled_game_answer=Exists(GameAnswer.objects.filter(player_id=OuterRef("pk"), skipped=False)),
            has_answer_points=Exists(AnswerPoints.objects.filter(answer__player_id=OuterRef("pk"))),
            has_fact_judged=Exists(FactGameAnswer.objects.filter(player_id=OuterRef("pk"), choice__in=FACT_JUDGED)),
            has_fact_day=Exists(
                FactGameAnswer.objects.filter(
                    player_id=OuterRef("pk"), source_shown=True, choice__in=FACT_JUDGED, answered_at__isnull=False
                )
            ),
            has_morph_judged=Exists(MorphGameAnswer.objects.filter(player_id=OuterRef("pk"), choice__in=MORPH_JUDGED)),
            has_morph_day=Exists(
                MorphGameAnswer.objects.filter(
                    player_id=OuterRef("pk"), choice__in=MORPH_JUDGED, answered_at__isnull=False
                )
            ),
            has_orient_judged=Exists(
                OrientGameAnswer.objects.filter(player_id=OuterRef("pk"), choice__in=ORIENT_JUDGED)
            ),
            has_orient_day=Exists(
                OrientGameAnswer.objects.filter(
                    player_id=OuterRef("pk"), choice__in=PROPAGATABLE_ORIENTATIONS, answered_at__isnull=False
                )
            ),
        )
        .values(
            "game_score__player_id",
            "game_score__score",
            "game_score__rating",
            "game_score__accuracy",
            "game_score__judged",
            "game_score__viewed",
            "game_score__labelled",
            "game_score__updated_at",
            "game_preference__player_id",
            "game_preference__granted_perks",
            "game_preference__kept_perks",
            "game_preference__play_mode",
            "game_preference__selected_modes",
            "game_preference__focus_rank",
            "game_preference__focus_value",
            "game_preference__proposals_notice_seen_at",
            "fact_game_reader__player_id",
            "fact_game_reader__answers",
            "fact_game_reader__checks",
            "fact_game_reader__checks_right",
            "fact_game_reader__points",
            "fact_game_reader__proven",
            "morph_game_player__player_id",
            "morph_game_player__answers",
            "morph_game_player__pins",
            "morph_game_player__checks",
            "morph_game_player__checks_right",
            "morph_game_player__points",
            "morph_game_player__proven",
            "orient_game_player__player_id",
            "orient_game_player__answers",
            "orient_game_player__checks",
            "orient_game_player__checks_right",
            "orient_game_player__settled_right",
            "orient_game_player__points",
            "orient_game_player__proven",
            "has_idle_round",
            "has_unseen_retro",
            "has_discovery_candidate",
            "has_unseen_discovery",
            "has_proven_skill",
            "has_any_game_answer",
            "has_labelled_game_answer",
            "has_answer_points",
            "has_fact_judged",
            "has_fact_day",
            "has_morph_judged",
            "has_morph_day",
            "has_orient_judged",
            "has_orient_day",
        )
        .first()
    )


def _empty_games_stats():
    return {m: {"correct": 0, "judged": 0, "points": 0.0, "accuracy": None} for m in game_board.GAMES}


def _game_home_aggregates(player, snap, morph_on):
    """
    Return (day_counts_tuple, games_stats, morph_by_fmt) for Play Home.
    Skips empty tables via snapshot Exists flags and caches per-player aggregates under
    write-invalidated version keys so repeat visits cost zero aggregate queries.
    """
    from . import morph_game_rules
    from .morph_game_models import MorphGameAnswer

    need_img_days = bool(snap["has_labelled_game_answer"])
    need_fact_days = bool(snap["has_fact_day"])
    need_morph_days = bool(snap["has_morph_day"])
    need_orient_days = bool(snap["has_orient_day"])
    need_mode_stats = bool(snap["has_labelled_game_answer"] or snap["has_answer_points"])
    need_morph_fmt = bool(morph_on and snap["has_morph_judged"])

    if not (need_img_days or need_fact_days or need_morph_days or need_orient_days or need_mode_stats or need_morph_fmt):
        return ({}, {}, {}, {}), _empty_games_stats(), {}

    tz_name = str(timezone.get_current_timezone())
    min_judged = game.game_setting("GAME_MIN_JUDGED_FOR_ACCURACY", 10)
    board_ver = game_board._board_cache_version()
    user_ver = game_board.home_agg_version(player.pk)
    score_ts = snap["game_score__updated_at"].isoformat() if snap["game_score__updated_at"] else "0"
    sig = (
        f"{board_ver}:{user_ver}:{score_ts}:"
        f"{snap['fact_game_reader__answers'] or 0}:"
        f"{snap['morph_game_player__answers'] or 0}:"
        f"{snap['orient_game_player__answers'] or 0}:"
        f"{int(need_img_days)}{int(need_fact_days)}{int(need_morph_days)}"
        f"{int(need_orient_days)}{int(need_mode_stats)}{int(need_morph_fmt)}:"
        f"{min_judged}:{tz_name}"
    )
    cache_key = f"game:home_agg:v1:{player.pk}:{hashlib.sha1(sig.encode()).hexdigest()[:20]}"
    cached = cache.get(cache_key)
    if cached is not None:
        day_counts, cached_games_stats, cached_morph_fmt = cached
        return (
            day_counts,
            {m: dict(v) for m, v in cached_games_stats.items()},
            {k: dict(v) for k, v in cached_morph_fmt.items()},
        )

    image_counts = game_rewards._image_day_counts(player) if need_img_days else {}
    source_counts = game_rewards._source_day_counts(player) if need_fact_days else {}
    morph_counts = game_rewards._morph_day_counts(player) if need_morph_days else {}
    orient_counts = game_rewards._orient_day_counts(player) if need_orient_days else {}
    day_counts = (image_counts, source_counts, morph_counts, orient_counts)

    games_stats = (
        dict(game_board.mode_stats([player.id])[player.id])
        if need_mode_stats
        else _empty_games_stats()
    )
    morph_by_fmt = {}
    if need_morph_fmt:
        for row in (
            MorphGameAnswer.objects.filter(player=player, choice__in=morph_game_rules.JUDGED)
            .values("format")
            .annotate(
                answers=Count("id"),
                pins=Count("id", filter=Q(pin_x__isnull=False)),
                checks=Count("id", filter=Q(right__isnull=False)),
                checks_right=Count("id", filter=Q(right=True)),
                points=Sum("points"),
            )
        ):
            morph_by_fmt[row["format"]] = dict(row)

    cache.set(cache_key, (day_counts, games_stats, morph_by_fmt), 300)
    return (
        day_counts,
        {m: dict(v) for m, v in games_stats.items()},
        {k: dict(v) for k, v in morph_by_fmt.items()},
    )


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
@area_required(GAME_PLAY)
def game_home(request):
    snap = _game_home_snapshot(request.user)
    left_at = game.close_idle_rounds(request.user) if snap and snap["has_idle_round"] else None
    if left_at is not None:
        _reset_session_mode_selection(request.user)
        snap = _game_home_snapshot(request.user)
    last_session = _pop_last_session(request, left_at)

    has_unseen_discovery = bool(snap and snap["has_unseen_discovery"])
    if snap and snap["has_discovery_candidate"]:
        if game_discoveries.find([request.user.id]):
            has_unseen_discovery = True

    if snap and snap["has_unseen_retro"]:
        checked, checked_new, checked_change = game_checked.pop_unseen(request.user)
    else:
        checked, checked_new, checked_change = [], 0, 0.0

    discoveries = game_discoveries.pop_unseen(request.user) if has_unseen_discovery else []

    if snap and snap["game_score__player_id"] is not None:
        score = PlayerScore(
            player=request.user,
            score=snap["game_score__score"] or 0.0,
            rating=snap["game_score__rating"] or 0.0,
            accuracy=snap["game_score__accuracy"],
            judged=snap["game_score__judged"] or 0,
            viewed=snap["game_score__viewed"] or 0,
            labelled=snap["game_score__labelled"] or 0,
            updated_at=snap["game_score__updated_at"],
        )
    elif snap and (
        snap["has_any_game_answer"]
        or snap["has_fact_judged"]
        or snap["has_morph_judged"]
        or snap["has_orient_judged"]
    ):
        score = game_scoring.score_for(request.user)
        snap = _game_home_snapshot(request.user)
    else:
        score = PlayerScore(player=request.user)

    pref = SimpleNamespace(
        granted_perks=(snap["game_preference__granted_perks"] or []) if snap else [],
        kept_perks=(snap["game_preference__kept_perks"] or []) if snap else [],
        play_mode=(snap["game_preference__play_mode"] or "both") if snap and snap["game_preference__player_id"] is not None else "both",
        selected_modes=(snap["game_preference__selected_modes"] or []) if snap else [],
        focus_rank=(snap["game_preference__focus_rank"] or "") if snap else "",
        focus_value=(snap["game_preference__focus_value"] or "") if snap else "",
        proposals_notice_seen_at=snap["game_preference__proposals_notice_seen_at"] if snap else None,
    )
    extra_right = (
        int((snap["fact_game_reader__checks_right"] if snap else 0) or 0)
        + int((snap["morph_game_player__checks_right"] if snap else 0) or 0)
        + int((snap["orient_game_player__checks_right"] if snap else 0) or 0)
    )
    extra_checks = (
        int((snap["fact_game_reader__checks"] if snap else 0) or 0)
        + int((snap["morph_game_player__checks"] if snap else 0) or 0)
        + int((snap["orient_game_player__checks"] if snap else 0) or 0)
    )
    level_info = game_levels.for_player(
        request.user, pref=pref, score=score, extra_checks=(extra_right, extra_checks)
    )
    game_warm.warm_later(request.user, game_warm.MIXED, info=level_info, pref=pref)

    orient_on = orient_game.available()
    morph_on = morph_game.available()
    source_on = fact_game.available()

    day_counts, games_stats, morph_by_fmt = _game_home_aggregates(request.user, snap, morph_on)
    rewards = game_rewards.progress(request.user, info=level_info, day_counts=day_counts)

    # Locked games (not yet unlocked by level) look the same as unplayed ones without this: both show "–"
    # and "0 pts" (gh-locked). Mark each game's stats so the card can tell the two apart.
    unlocked_games = set(game_levels.games(rewards["perks"]))
    for g in game_levels.GAMES:
        games_stats[g]["locked"] = g not in unlocked_games
        games_stats[g]["unlock_level"] = game_levels.game_level(g)

    orient_card = None
    if orient_on:
        if snap and snap["orient_game_player__player_id"] is not None:
            og_checks = snap["orient_game_player__checks"] or 0
            og_right = snap["orient_game_player__checks_right"] or 0
            orient_card = {
                "answers": snap["orient_game_player__answers"] or 0,
                "checks": og_checks,
                "accuracy": (og_right / og_checks) if og_checks else None,
                "points": round(snap["orient_game_player__points"] or 0.0),
                "locked": False,
                "unlock_level": 1,
            }
        else:
            orient_card = {
                "answers": 0,
                "checks": 0,
                "accuracy": None,
                "points": 0,
                "locked": False,
                "unlock_level": 1,
            }

    morph_pair_locked = game_levels.MORPH_PAIR not in rewards["perks"]
    morph_card = morph_locate_card = morph_pair_card = None
    if morph_on:
        morph_player = (
            SimpleNamespace(
                answers=snap["morph_game_player__answers"] or 0,
                pins=snap["morph_game_player__pins"] or 0,
                checks=snap["morph_game_player__checks"] or 0,
                checks_right=snap["morph_game_player__checks_right"] or 0,
                points=snap["morph_game_player__points"] or 0.0,
                proven=bool(snap["morph_game_player__proven"]),
            )
            if snap and snap["morph_game_player__player_id"] is not None
            else None
        )
        morph_card, morph_locate_card, morph_pair_card = _morph_home_cards(
            request.user, morph_pair_locked, morph_player=morph_player, by_fmt=morph_by_fmt
        )

    source_locked = game_levels.FACT_CHECK not in rewards["perks"]
    source_card = None
    if source_on:
        if snap and snap["fact_game_reader__player_id"] is not None:
            fr_checks = snap["fact_game_reader__checks"] or 0
            fr_right = snap["fact_game_reader__checks_right"] or 0
            source_card = {
                "answers": snap["fact_game_reader__answers"] or 0,
                "checks": fr_checks,
                "accuracy": (fr_right / fr_checks) if fr_checks else None,
                "points": round(snap["fact_game_reader__points"] or 0.0),
                "locked": source_locked,
                "unlock_level": game_levels.fact_check_level(),
            }
        else:
            source_card = {
                "answers": 0,
                "checks": 0,
                "accuracy": None,
                "points": 0,
                "locked": source_locked,
                "unlock_level": game_levels.fact_check_level(),
            }

    proposals_notice = False
    if rewards["proposals"] and not pref.proposals_notice_seen_at:
        proposals_notice = _first_sight_of_proposals(request.user)

    orient_proven = bool(snap["orient_game_player__proven"]) if snap else False
    has_proven_skill = bool(snap["has_proven_skill"]) if snap else False
    orient_in_mixed = orient_game.include_in_all_modes(
        request.user,
        info=level_info,
        is_available=orient_on,
        proven=orient_proven,
        has_proven_skill=has_proven_skill,
    )

    return render(request, "beetles/game_home.html", {
        "last_session": last_session,
        "checked": checked, "checked_new": checked_new, "checked_change": checked_change,
        "proposals_notice": proposals_notice,
        "discoveries": discoveries,
        "score": score,
        "rewards": rewards,
        "goal_floor": game_rewards.daily_goal(),
        "games": games_stats,
        "orient_card": orient_card,
        "orient_on": orient_on,
        "orient_in_mixed": orient_in_mixed,
        "morph_card": morph_card,
        "morph_locate_card": morph_locate_card,
        "morph_pair_card": morph_pair_card,
        "source_card": source_card,
        # the public address in production (SITE_URL), this server's own when developing
        "share_url": (request.build_absolute_uri(reverse("game_home")) if settings.DEBUG
                      else settings.SITE_URL.rstrip("/") + reverse("game_home")),
        "discussions": discussions_url(),
        "game_how_modal_html": _render_game_how_modal(
            request, orient_on=orient_on, morph_on=morph_on, source_on=source_on
        ),
    })


# A sitting the player left without seeing its recap (#578), in the session: {"since", "until"} in seconds since 1970
# ("until" None: it ran to its end). game_exit stores it when the page sends its goodbye beacon; the game home shows
# that recap once. RECAP_SEEN is when they last saw one, so a sitting the home pieces together never reaches back
# past it.
LAST_SESSION = "game_last_session"
RECAP_SEEN = "game_recap_seen"


def _stamp(value):
    try:
        return None if value is None else datetime.fromtimestamp(float(value), tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _sitting_start(player, last, seen):
    """When the sitting that ended with the answer at ``last`` began: back through answers no more than the idle
    limit apart, and never before the last recap they saw."""
    gap = timedelta(minutes=game.IDLE_MINUTES)
    start = last
    for at in (GameAnswer.objects.filter(player=player, answered_at__lte=last, answered_at__gte=last - timedelta(hours=12))
               .order_by("-answered_at").values_list("answered_at", flat=True)[:5000]):
        if start - at > gap:
            break
        start = at
    return max(start, seen) if seen else start


def _pop_last_session(request, left_at=None):
    """
    The recap of the sitting the player left without seeing it, once; None if there is none (or nothing in it).
    The page's beacon names it; without one (a phone that killed the page without a word), a batch the idle rule
    has just closed (``left_at``, its last answer) does.
    """
    stored = request.session.pop(LAST_SESSION, None)
    seen = _stamp(request.session.get(RECAP_SEEN))
    since = until = None
    if isinstance(stored, dict):
        since, until = _stamp(stored.get("since")), _stamp(stored.get("until"))
    elif left_at is not None and (seen is None or left_at > seen):
        since = _sitting_start(request.user, left_at, seen)
    if since is None:
        return None
    request.session[RECAP_SEEN] = timezone.now().timestamp()
    recap = game_rewards.recap(request.user, since, until)
    return recap if recap["labelled"] else None


def _first_sight_of_proposals(player):
    """True the first time a player whose labels now go to the curators sees the game home (the notice shows once)."""
    from .models import GamePreference

    pref, _ = GamePreference.objects.get_or_create(player=player)
    if pref.proposals_notice_seen_at:
        return False
    GamePreference.objects.filter(pk=pref.pk).update(proposals_notice_seen_at=timezone.now())
    return True


@area_required(GAME_PLAY)
def game_staff_unlocks(request):
    """Old address of the unlocks: they now live on the Game settings page. Saves still work here (old open tabs)."""
    if request.method == "POST":
        return game_settings(request)
    return redirect(_settings_url(request.GET, "unlocks"))


def _settings_url(query, anchor):
    """The Game settings page with ``query`` (a QueryDict) and opened at ``anchor``."""
    query = query.urlencode()
    return f"{reverse('game_settings')}{'?' + query if query else ''}#{anchor}"


def _save_unlocks(request):
    """
    Superusers only: grant any player any unlock (or all of them), whatever their level, for people who need the
    features and for testing. Stored in GamePreference.granted_perks. Back to that player, with the page as it was.
    """
    from .models import GamePreference

    if not has_area(request.user, GAME_ADMIN):
        raise Http404("Not found")
    player = get_object_or_404(get_user_model().objects.all(), id=request.POST.get("player"))
    perks = ["all"] if request.POST.get("all") else [p for p in request.POST.getlist("perks") if p in game_levels.PERKS]
    pref, _ = GamePreference.objects.get_or_create(player=player)
    pref.granted_perks = perks
    pref.save(update_fields=["granted_perks", "updated_at"])
    if "back" in request.POST:   # the page's own query (search, sorting, paging), rebuilt so only a query gets through
        query = QueryDict(request.POST["back"][:2000])
    else:
        query = QueryDict(mutable=True)
        query["q"] = (request.POST.get("q") or "").strip()[:50]
    return redirect(_settings_url(query, f"p{player.id}"))


def _unlocks_context(request):
    """The Unlocks section of the Game settings page: the players found (a page at a time) and what each has been given."""
    from .models import GamePreference

    if not has_area(request.user, GAME_ADMIN):
        raise Http404("Not found")
    users = get_user_model().objects.all()
    q = (request.GET.get("q") or "").strip()[:50]
    if q:
        users = users.filter(username__icontains=q)
    else:   # people with grants first, then the most recent players
        users = users.filter(id__in=GamePreference.objects.exclude(granted_perks=[]).values("player_id")) | users.filter(
            id__in=GameAnswer.objects.values("player_id"))
    page = Paginator(users.distinct().order_by("username"), UNLOCKS_PER_PAGE).get_page(request.GET.get("unlocks_page"))
    people = list(page.object_list)
    grants = dict(GamePreference.objects.filter(player__in=people).values_list("player_id", "granted_perks"))
    # one query for the page's scores + bulk extra checks, not one per player (r7 D2)
    scores = {pid: (score, accuracy, judged) for pid, score, accuracy, judged in
              PlayerScore.objects.filter(player__in=people).values_list("player_id", "score", "accuracy", "judged")}
    extra_checks = game_levels.level_checks_for([u.id for u in people])
    rows = []
    for u in people:
        sc, img_acc, img_judged = scores.get(u.id, (0.0, None, 0))
        er, ec = extra_checks.get(u.id, (0, 0))
        acc, total_checks = game_levels.combine_accuracy(img_acc, img_judged, er, ec)
        info = game_levels.describe(sc, acc, checks=total_checks)
        mine = grants.get(u.id) or []
        rows.append({"user": u, "level": info["level"], "name": info["name"], "all": "all" in mine,
                     "perks": [{"key": k, "title": t, "level": game_levels.perk_level(k), "on": "all" in mine or k in mine,
                                "earned": k in info["perks"]} for k, (t, _) in game_levels.PERKS.items()]})
    return {"rows": rows, "q": q, "unlocks": page}


@area_required(GAME_HISTORY)
def game_checked_page(request):
    """Old address of the checked beetles: they now live on the History page."""
    return redirect(reverse("game_history") + "?tab=checked")


HISTORY_PER_PAGE = 20
UNLOCKS_PER_PAGE = 25


@area_required(GAME_HISTORY)
def game_history(request):
    """
    A player's history across all 8 game modes: every session they played, newest first, with what it earned and a
    link to its review (for classic rounds) or expandable round rows; plus every beetle a curator checked after they
    answered it. Defaults to Today, with This month, This year, All time, and per-mode filters (#574).
    """
    from django.core.paginator import Paginator
    from django.db.models import Count, Q

    from . import game_history_filters as filters
    from . import game_history_unified as unified

    tab = "checked" if request.GET.get("tab") == "checked" else "sessions"
    game_key = filters.game(request.GET.get("game"))
    window = filters.day_window(request.user, request.GET.get("day"))
    if tab == "checked":
        checked = game_checked.items(request.user, limit=500)
        # points that came later, new since they last looked: a small pop on each, and beetles if they gained (#425)
        new_gain = sum(c["change"] for c in checked if c["new"] and c["change"] > 0)
        new_checked = sum(1 for c in checked if c["new"])
        checked_total = len(checked)
        if new_checked:   # seen once the Checked later tab is open
            RetroCredit.objects.filter(player=request.user, seen_at__isnull=True).update(seen_at=timezone.now())
        checked_page = Paginator(checked, HISTORY_PER_PAGE).get_page(request.GET.get("page"))
        sessions = Paginator([], HISTORY_PER_PAGE).get_page(1)
        summary = None
    else:
        checked_counts = RetroCredit.objects.filter(
            player=request.user,
            answer__roi__isnull=False,
            answer__roi__bbox_x__isnull=False,
            answer__roi__bbox_y__isnull=False,
            answer__roi__bbox_width__gt=0,
            answer__roi__bbox_height__gt=0,
        ).aggregate(total=Count("id"), unseen=Count("id", filter=Q(seen_at__isnull=True)))
        checked_total = checked_counts["total"] or 0
        new_checked = checked_counts["unseen"] or 0
        new_gain = 0.0
        checked_page = Paginator([], HISTORY_PER_PAGE).get_page(1)
        sessions = unified.build_sessions_page(
            request.user,
            game_key,
            window,
            request.GET.get("page"),
            per_page=HISTORY_PER_PAGE,
            rounds_shown=game_history_rounds.ROUNDS_SHOWN,
        )
        summary = unified.build_summary(request.user, game_key, window)
    game_chips, day_chips = filters.choices(game_key, window)
    game_label = filters.game_name(game_key)
    heading = " · ".join(x for x in (window["heading"] if window else "", game_label) if x)
    return render(request, "beetles/game_history.html", {
        "tab": tab, "sessions": sessions, "checked": checked_page, "checked_total": checked_total,
        "new_gain": round(new_gain, 1), "new_checked": new_checked,
        "game_key": game_key, "game_label": game_label, "window": window,
        "filters": filters.query(game_key, filters.day_param(window)),
        "game_chips": game_chips, "day_chips": day_chips, "heading": heading, "summary": summary,
        "show_game": not game_key,
    })


_LEADERBOARD_QUERY_PARAMS = ("q", "tab", "period", "sort", "rank", "branch")


@area_required(GAME_STATISTICS)
def game_leaderboard(request):
    """The full leaderboard: All, Images, or Reading tabs; by score, accuracy or volume; this week (default),
    this month, this year or all time; searchable, and per branch."""
    leaderboard_open = any(param in request.GET for param in _LEADERBOARD_QUERY_PARAMS)
    tab = request.GET.get("tab") if request.GET.get("tab") in game_board.TABS else "all"
    sorts = game_board.READING_SORTS if tab == "reading" else game_board.SORTS
    raw_sort = request.GET.get("sort")
    if tab != "reading":
        raw_sort = {"accuracy": "identification"}.get(raw_sort, raw_sort)   # old links
    sort = raw_sort if raw_sort in sorts else "score"
    period = request.GET.get("period") if request.GET.get("period") in game_board.PERIODS else "week"
    q = (request.GET.get("q") or "").strip()[:50]
    branch_rank = request.GET.get("rank") if request.GET.get("rank") in game_board.BRANCH_SKILL else ""
    branch_value = (request.GET.get("branch") or "").strip()[:100] if branch_rank else ""
    taxon = (branch_rank, branch_value) if branch_rank and branch_value else None
    rows = game_board.board(sort=sort, period=period, q=q, limit=100, tab=tab, taxon=taxon)
    if tab == "reading":
        headline_key = "recall_accuracy" if sort == "recall_accuracy" else "check_accuracy"
        headline_label = "Recall" if sort == "recall_accuracy" else "Checks"
        headline_title = "Memory check accuracy" if sort == "recall_accuracy" else "Reading check accuracy"
        for row in rows:
            row["headline_accuracy"] = row.get(headline_key)
            row["headline_label"] = headline_label
            row["headline_title"] = headline_title
    else:
        # One "headline" accuracy per row for the compact phone layout (#618 lb-table): whichever game the board is
        # currently sorted by, or Naming by default, so the number shown always matches what ordered the list.
        headline_key = {"identification": "id_accuracy", "similarity": "sim_accuracy",
                        "odd": "odd_accuracy", "select": "select_accuracy"}.get(sort, "id_accuracy")
        headline_label = {"id_accuracy": "Naming", "sim_accuracy": "Similarity",
                           "odd_accuracy": "Odd One Out", "select_accuracy": "Find Them All"}[headline_key]
        # The headline averages every rank of that one game; the row opens on the numbers rank by rank.
        headline_title = f"{headline_label} accuracy: subfamily, tribe, genus and species together"
        for row in rows:
            row["headline_accuracy"] = row.get(headline_key)
            row["headline_label"] = headline_label
            row["headline_title"] = headline_title
    report = game_trust.player_report(request.user)
    fact_summary = fact_game.reading_summary(request.user)
    losses = game_mode_stats.all_mode_losses(request.user, days=30)
    mode_stats = game_mode_stats.mode_summaries(
        request.user,
        fact_summary=fact_summary,
        report=report,
        losses=losses,
    )
    retro_summary = game_mode_stats.retroactive_summary(request.user)
    submitted_for_review = game_mode_stats.submitted_for_review_counts(request.user)
    my_beetles_seen = game_scoring.score_for(request.user).viewed
    my_board_rank = next((row["position"] for row in rows if row["player_id"] == request.user.id), None)
    return render(request, "beetles/game_leaderboard.html", {
        "rows": rows,
        "leaderboard_open": leaderboard_open,
        "period_label": game_board.PERIODS.get(period, ""),
        "my_board_rank": my_board_rank,
        "my_beetles_seen": my_beetles_seen,
        "tab": tab, "tabs": game_board.TABS,
        "sort": sort, "period": period, "q": q, "sorts": sorts, "periods": game_board.PERIODS,
        "resets_at": game_board.period_end(period),
        "last_week": game_board.last_week_top(),
        "branch_rank": branch_rank, "branch_value": branch_value,
        "report": report,
        "losses": losses,
        "rank_standing": game_board.rank_standing(request.user),
        "fact_summary": fact_summary,
        "mode_stats": mode_stats,
        "retro_summary": retro_summary,
        "submitted_for_review": submitted_for_review,
        "can_view_expertise": has_area(request.user, GAME_EXPERTISE),
        "expertise_proven_count": len(report["proven"]) + len(fact_summary["lit_experts"]),
        "expertise_panel_url": f"{reverse('game_expertise')}?panel=1",
        "game_how_modal_html": _render_game_how_modal(request),
    })


@area_required(GAME_STATISTICS)
def game_profile(request, user_id):
    """Another player's public game profile, performance, and unlocks summary (own profile redirects to Statistics)."""
    player = get_object_or_404(get_user_model(), id=user_id)
    if player == request.user:
        return redirect(f"{reverse('game_leaderboard')}#stats-personal")
    profile_data = game_board.profile(player)
    report = game_trust.player_report(player)
    fact_summary = profile_data["fact_summary"]
    losses = game_mode_stats.all_mode_losses(player, days=30)
    mode_stats = game_mode_stats.mode_summaries(
        player,
        fact_summary=fact_summary,
        report=report,
        losses=losses,
    )
    retro_summary = game_mode_stats.retroactive_summary(player)
    submitted_for_review = game_mode_stats.submitted_for_review_counts(player)
    rank_standing = game_board.rank_standing(player)
    ranks = game_levels.rank_for(player)
    unlocked_perks = [
        {"key": k, "title": game_levels.PERKS[k][0], "level": game_levels.perk_level(k)}
        for k in game_levels.PERKS
        if k in profile_data["level"]["perks"]
    ]
    locked_perks = [
        {"key": k, "title": game_levels.PERKS[k][0], "level": game_levels.perk_level(k)}
        for k in game_levels.PERKS
        if k not in profile_data["level"]["perks"]
    ]
    badges_earned = sum(1 for b in profile_data["badges"] if b["earned"])
    return render(request, "beetles/game_profile.html", {
        "player": player,
        "is_self": False,
        "p": profile_data,
        "report": report,
        "losses": losses,
        "fact_summary": fact_summary,
        "mode_stats": mode_stats,
        "retro_summary": retro_summary,
        "submitted_for_review": submitted_for_review,
        "rank_standing": rank_standing,
        "ranks": ranks,
        "unlocked_perks": unlocked_perks,
        "locked_perks": locked_perks,
        "badges_earned": badges_earned,
        "morph_locate_name": game_levels.MORPH_LOCATE_NAME,
        "proposal_level": game_levels.proposal_level(),
        "has_rank_table": any(r["naming"]["n"] or r["distinction"]["n"] for r in report["by_rank"]),
        "can_view_expertise": has_area(request.user, GAME_EXPERTISE),
        "expertise_panel_url": f"{reverse('game_player_expertise', args=[player.id])}?panel=1",
    })


@area_required(GAME_UNLOCKS)
def game_unlocks(request):
    """The level ladder, what each level unlocks, and the focus a player can choose with what they have unlocked."""
    from . import fact_game_views
    from .models import GamePreference

    pref, _ = GamePreference.objects.get_or_create(player=request.user)
    info = game_levels.for_player(request.user, pref=pref)
    source_on = fact_game.available()
    fact_unlocks = fact_game.unlocks_for(request.user, info=info) if source_on else None
    error = ""
    # only the focus form posts here: a post without its fields (say, the removed Leaderboards card) changes nothing
    if request.method == "POST":
        has_rank = "focus_rank" in request.POST
        has_fact = source_on and "fact_focus" in request.POST
        if not has_rank and not has_fact:
            return redirect("game_unlocks")
        rank = request.POST.get("focus_rank", "") if has_rank else ""
        value = (request.POST.get("focus_value") or "").strip()[:100] if has_rank else ""
        canonical = ""
        if has_rank and rank:
            if rank not in game_levels.FOCUS_PERK or game_levels.FOCUS_PERK[rank] not in info["perks"]:
                error = "That focus is not unlocked yet."
            elif not value or not Taxon.objects.filter(game.COMPLETE_TAXON, **{f"{rank}__iexact": value}).exists():
                error = f"Choose a {rank} from the list."
            else:
                canonical = Taxon.objects.filter(**{f"{rank}__iexact": value}).values_list(rank, flat=True).first()
        if not error:
            if has_rank:
                pref.focus_rank, pref.focus_value = (rank, canonical) if rank else ("", "")
                pref.save()
            if has_fact:
                raw_fact = request.POST.get("fact_focus", "").strip()
                request.session[fact_game_views.FOCUS] = (
                    raw_fact if raw_fact in fact_unlocks["unlocked_sections"] else ""
                )
            return redirect("game_unlocks")
    badges = game_rewards.badge_cards(request.user, info=info)
    saved_fact_focus = request.session.get(fact_game_views.FOCUS, "") if source_on else ""
    if source_on and saved_fact_focus not in fact_unlocks["unlocked_sections"]:
        saved_fact_focus = ""
    return render(request, "beetles/game_unlocks.html", {
        "info": info, "ladder": game_levels.table(), "pref": pref, "error": error,
        "focus_active": game.player_focus(request.user, info=info, pref=pref),
        "focus_ranks": [(r, label, game_levels.FOCUS_PERK[r] in info["perks"]) for r, label in
                        (("subfamily", "Subfamily"), ("tribe", "Tribe"), ("genus", "Genus"))],
        "source_on": source_on,
        "source_locked": game_levels.FACT_CHECK not in info["perks"],
        "source_unlock_level": game_levels.fact_check_level(),
        "morph_on": morph_game.available(),
        "morph_locate_name": game_levels.MORPH_LOCATE_NAME,
        "morph_pair_name": game_levels.MORPH_PAIR_NAME,
        "morph_pair_level": game_levels.morph_pair_level(),
        "fact_unlocks": fact_unlocks,
        "fact_focus": saved_fact_focus,
        "badges": badges,
        "badges_earned": sum(1 for b in badges if b["earned"]),
        "proposal_level": game_levels.proposal_level(),
        "proposal_accuracy": game_levels.LEVELS[game_levels.proposal_level() - 1][1],
        "proposal_min_checks": game_levels.min_checks_for_level(game_levels.proposal_level()),
        "per_species": game_trust.per_species(), "children_share": game_trust.children_share(),
        "trust_accuracy": game_trust.min_accuracy(),
        "min_experts": game.game_setting("GAME_AUTO_APPLY_MIN_EXPERTS", 2),
        "ranks": game_levels.rank_for(request.user, info=info),
        # opened from the "your labels now go to the curators" notice: opens the info modal and highlights briefly
        "labels_new": bool(info["proposals"]) and request.GET.get("new") == "labels",
    })


@area_required(GAME_EXPERTISE)
def game_expertise(request, user_id=None):
    """The taxonomy tree coloured by how well the player identifies each branch.
    With ``?panel=1`` returns the lightweight embeddable fragment for the collapsible Expertise section
    on Statistics and player profiles. Direct visits to ``/game/expertise/`` redirect to Statistics
    (with ``#expertise`` opening the section) whenever the viewer can open Statistics."""
    player = request.user if user_id is None else get_object_or_404(get_user_model(), id=user_id)
    is_panel = request.GET.get("panel") == "1"
    if not is_panel and user_id is None and has_area(request.user, GAME_STATISTICS):
        return redirect(f"{reverse('game_leaderboard')}#expertise")
    template = "beetles/includes/game_expertise_panel.html" if is_panel else "beetles/game_expertise.html"
    return render(request, template, {
        "player": player, "is_self": player == request.user, "tree": game_trust.expertise_tree(player),
        "info": game_levels.for_player(player),
        "literature_in": fact_game.literature_experts(player),
        "complete_in": fact_game.complete_experts(player),
    })


def _weight_label(weight):
    return int(weight) if float(weight).is_integer() else weight


def _game_how_context(*, orient_on=None, morph_on=None, source_on=None):
    """Shared live-settings context for 'How the game works' (standalone page and info button modals)."""
    lit_min_checked, lit_min_judged, lit_min_accuracy = fact_game_scores.lit_expert_thresholds()
    return {
        "discussions": discussions_url(), "levels": game_levels.table(), "goal_floor": game_rewards.daily_goal(),
        "proposal_level": game_levels.proposal_level(),
        "min_experts": game.game_setting("GAME_AUTO_APPLY_MIN_EXPERTS", 2),
        "per_species": game_trust.per_species(), "children_share": game_trust.children_share(),
        "trust_accuracy": game_trust.min_accuracy(),
        "min_judged": int(game.game_setting("GAME_TRUST_MIN_JUDGED", 10)),
        "lit_min_checked": lit_min_checked,
        "lit_min_judged": lit_min_judged,
        "lit_min_accuracy": lit_min_accuracy,
        # the short version for players (#618 how-dup); the point tables are on the Scoring page
        "confidence": round(game_scoring.confidence() * 100),
        "cap": int(game.game_setting("GAME_POINTS_CONSENSUS_CAP", 0.6) * 100),
        "unsure": game.game_setting("GAME_POINTS_UNSURE", 0.25),
        "rank_steps": game_levels.rank_steps(), "ranks_all_level": game_levels.RANKS_ALL_FROM_LEVEL,
        "odd_level": game_levels.game_level("odd"), "identify_level": game_levels.game_level("classify"),
        "select_level": game_levels.game_level("select"),
        "morph_locate_name": game_levels.MORPH_LOCATE_NAME,
        "morph_pair_name": game_levels.MORPH_PAIR_NAME,
        "morph_pair_level": game_levels.morph_pair_level(),
        "fact_check_level": game_levels.fact_check_level(),
        "odd_skip": game.game_setting("GAME_POINTS_ODD_SKIP", 0.0),
        "difficulty_spread": round(game_scoring.difficulty_spread() * 100),
        "recall_days": _weight_label(game.game_setting("GAME_EXPERTISE_RECALL_DAYS", 30)),
        "orient_on": orient_game.available() if orient_on is None else bool(orient_on),
        "morph_on": morph_game.available() if morph_on is None else bool(morph_on),
        "source_on": fact_game.available() if source_on is None else bool(source_on),
    }


def _render_game_how_modal(request, *, orient_on=None, morph_on=None, source_on=None):
    """Render and cache the 'How the game works' modal HTML keyed on live settings and admin visibility."""
    from .templatetags.fact_game_tags import source_game_numbers

    ctx = _game_how_context(orient_on=orient_on, morph_on=morph_on, source_on=source_on)
    is_game_admin = has_area(request.user, GAME_ADMIN)
    game_name = getattr(settings, "GAME_DISPLAY_NAME", "Beetle Detective")
    key_payload = {
        "ctx": ctx,
        "source_nums": source_game_numbers() if ctx["source_on"] else None,
        "is_game_admin": is_game_admin,
        "game_name": game_name,
    }
    digest = hashlib.sha1(json.dumps(key_payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:20]
    cache_key = f"game:how_modal:v1:{digest}"
    cached = cache.get(cache_key)
    if cached is not None:
        return mark_safe(cached)

    ctx["game_how_base"] = "beetles/includes/game_how_bare.html"
    ctx["in_modal"] = True
    ctx["areas"] = {"game_admin": is_game_admin}
    ctx["game_name"] = game_name
    rendered = render_to_string("beetles/game_how.html", ctx)
    cache.set(cache_key, str(rendered), 3600)
    return rendered


@area_required(GAME_PLAY)
def game_how(request):
    """How the game works and how it is scored, in plain words."""
    return render(request, "beetles/game_how.html", _game_how_context())


def _reset_session_mode_selection(player):
    """Reset narrowed game mode selections back to All unlocked modes for a new session."""
    from .models import GamePreference

    pref = GamePreference.objects.filter(player=player).only("player_id", "play_mode", "selected_modes").first()
    if pref is None:
        return False
    if not pref.selected_modes and pref.play_mode == GamePreference.PlayMode.BOTH:
        return False
    GamePreference.objects.filter(pk=pref.pk).update(
        selected_modes=[],
        play_mode=GamePreference.PlayMode.BOTH,
        updated_at=timezone.now(),
    )
    cache.delete(game_warm.KEY.format(player.pk, GamePreference.PlayMode.BOTH))
    rnd = game.resumable_round(player, GameRound.Mode.MIXED)
    if rnd is not None:
        _drop_ahead(rnd)
        game.finish_round_later(rnd)
    return True


@area_required(GAME_PLAY)
def game_play(request, mode):
    if mode not in MODES:
        raise Http404("Unknown game mode")
    info = game_levels.for_player(request.user)
    if mode in game_levels.GAME_PERK and mode not in game_levels.games(info["perks"]):
        return redirect("game_unlocks")
    if mode == GameRound.Mode.MIXED and request.GET.get("new_session") == "1":
        _reset_session_mode_selection(request.user)
        params = request.GET.copy()
        params.pop("new_session", None)
        target = reverse("game_play", args=[mode])
        if params:
            target = f"{target}?{params.urlencode()}"
        return redirect(target)
    game_warm.warm_later(request.user, game_warm.MIXED)   # the first batch is ready by the time the feed starts (#round5)
    from . import game_scale

    rewards_state = game_rewards.progress(request.user, info=info)
    initial_chip = _chip(request.user, state=rewards_state)
    initial_chip["streak_step"] = game_scale.streak_step(initial_chip.get("streak") or 0)
    initial_chip["level_pct"] = (
        round(min(1.0, max(0.0, initial_chip.get("level_progress") or 0.0)) * 100)
        if initial_chip.get("next_at") is not None
        else 100
    )
    initial_focus = game.player_focus(request.user)
    focus_rank_meta = [
        {"rank": r, "unlocked": perk in info["perks"], "level": game_levels.perk_level(perk)}
        for r, perk in game_levels.FOCUS_PERK.items()
    ]
    any_focus_unlocked = any(r["unlocked"] for r in focus_rank_meta)
    first_focus_level = min((r["level"] for r in focus_rank_meta), default=1)
    initial_focus_active = bool(initial_focus)
    initial_focus_label = (
        f"Focus: {initial_focus[1]}"
        if initial_focus_active
        else ("Focus" if any_focus_unlocked else f"Focus · Level {first_focus_level}")
    )
    return render(request, "beetles/game_play.html", {
        "discussions": discussions_url(),
        # short, one line each, for the little report menu in the full-image view. No "Wrong name" here: that is
        # for after answering (the round review), so the menu never hints at the answer.
        "report_reasons": roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY,
        # ...but once a beetle is answered its names show, and a wrong one can be flagged too (hidden until then)
        "review_report_reasons": (roi_reports.ROI_REPORT_REASON_WRONG_NAME,),
        "report_note_max": REPORT_NOTE_MAX,
        "mode": mode,
        "mode_label": GAME_NAMES[mode],
        "break_minutes": game.game_setting("GAME_BREAK_NUDGE_MINUTES", 60),   # 0 turns the break nudge off
        "ranks": [(r, r.capitalize()) for r in game.RANKS],
        "rungs": RUNGS,
        "orientations": orient_game_rules.ORIENTATIONS,
        "orient_report_reasons": orient_game.REPORT_REASONS,
        "last_review": _last_review_url(request.user, mode=mode),
        "idle_minutes": game.IDLE_MINUTES,
        "initial_chip": initial_chip,
        "initial_focus_active": initial_focus_active,
        "initial_focus_unlocked": any_focus_unlocked,
        "initial_focus_label": initial_focus_label,
        "orient_on": orient_game.available(),
        "orient_in_mixed": orient_game.include_in_all_modes(request.user, info=info),
        "morph_on": morph_game.available(),
        "morph_locked": game_levels.MORPHOLOGY not in info["perks"],
        "morph_unlock_level": game_levels.morph_level(),
        "source_on": fact_game.available(),
        "source_locked": game_levels.FACT_CHECK not in info["perks"],
        "source_unlock_level": game_levels.fact_check_level(),
        **_onboarding(request),
    })


def _last_review_url(player, mode=None):
    """Where Back finds the review of the player's latest non-skipped answer after a reload ("" before their first answer).

    In Mixed mode, returns "" when a newer non-skipped Aspect, Morphology, or Fact Check answer exists so reloading
    never resurfaces an older Classic round from before another mode was played.
    """
    from .fact_game_models import FactGameAnswer
    from .morph_game_models import MorphGameAnswer
    from .orient_game_models import OrientGameAnswer

    qs = GameAnswer.objects.filter(player=player, skipped=False).exclude(mode="pair", pair_answer="unsure")
    if mode and mode != GameRound.Mode.MIXED:
        qs = qs.filter(mode=mode)
    last = qs.order_by("-answered_at").values_list("round_id", "index", "answered_at").first()
    if not last:
        return ""
    round_id, index, last_at = last
    if mode in (None, GameRound.Mode.MIXED) and last_at is not None:
        other_newer = (
            OrientGameAnswer.objects.filter(player=player, answered_at__gt=last_at)
            .exclude(choice__in=("", "skip"))
            .exists()
            or MorphGameAnswer.objects.filter(player=player, answered_at__gt=last_at)
            .exclude(choice__in=("", MorphGameAnswer.Choice.SKIP))
            .exists()
            or FactGameAnswer.objects.filter(player=player, answered_at__gt=last_at)
            .exclude(choice__in=("", FactGameAnswer.Choice.SKIP))
            .exists()
        )
        if other_newer:
            return ""
    return reverse("game_past_review", args=(round_id, index))


def _onboarding(request):
    """
    Help for new players: a walkthrough of every button the first time they play (or when asked for with
    ?tour=1), and for their first few days a reminder of how to report a photo that looks wrong.
    """
    played = GameAnswer.objects.filter(player=request.user, skipped=False).exists()
    days = len(game_rewards.active_days(request.user)) if played else 0
    return {
        "tour": request.GET.get("tour") == "1" or not played,
        "report_tip": days <= game.game_setting("GAME_REPORT_TIP_DAYS", 3),
    }


def _render_report(request, player):
    report = game_trust.player_report(player)
    fact_summary = fact_game.reading_summary(player)
    losses = game_mode_stats.all_mode_losses(player, days=30)
    mode_stats = game_mode_stats.mode_summaries(
        player,
        fact_summary=fact_summary,
        report=report,
        losses=losses,
    )
    retro_summary = game_mode_stats.retroactive_summary(player)
    submitted_for_review = game_mode_stats.submitted_for_review_counts(player)
    return render(request, "beetles/game_report.html", {
        "player": player,
        "is_self": player == request.user,
        "report": report,
        "losses": losses,
        "fact_summary": fact_summary,
        "mode_stats": mode_stats,
        "retro_summary": retro_summary,
        "submitted_for_review": submitted_for_review,
        "can_view_expertise": has_area(request.user, GAME_EXPERTISE),
        "expertise_proven_count": len(report["proven"]) + len(fact_summary["lit_experts"]),
        "expertise_panel_url": (
            f"{reverse('game_expertise')}?panel=1"
            if player == request.user
            else f"{reverse('game_player_expertise', args=[player.id])}?panel=1"
        ),
    })


@area_required(GAME_STATISTICS)
def game_report(request):
    return _render_report(request, request.user)


@staff_member_required
def game_player_report(request, user_id):
    return _render_report(request, get_object_or_404(get_user_model(), id=user_id))


@area_required(GAME_HISTORY)
def game_round_review(request, round_id):
    """Feedback on a finished round (plus any merged non-classic modes from the same Mixed sitting)."""
    from . import game_session_review

    rnd = get_object_or_404(GameRound, id=round_id)
    if rnd.player != request.user and not request.user.is_staff:
        raise Http404("No such round")
    if rnd.finished_at is None:
        return redirect("game_play", mode=rnd.mode)
    # opened from History filtered to one game (#574): a mixed session shows that game's answers only
    only = request.GET.get("game") if request.GET.get("game") in game_levels.GAMES else ""
    feedback = game_session_review.round_session_feedback(rnd, mode=only, viewer=request.user)
    return render(request, "beetles/game_round_review.html", {
        "round": rnd,
        "only": only,
        "only_label": game_levels.GAME_NAMES.get(only, ""),
        "show_all_url": reverse("game_round_review", args=[rnd.id]),
        "review_subtitle": feedback.get("subtitle_label") or GAME_NAMES.get(rnd.mode, ""),
        "review_finished_at": feedback.get("finished_at") or rnd.finished_at,
        "has_extra_modes": bool(feedback.get("has_extra_modes")),
        "has_non_beetle": bool(feedback.get("has_non_beetle")),
        "show_mode_pills": len(feedback.get("modes_present") or set()) > 1,
        "feedback": feedback,
        "feedback_json": feedback["items"],
        "is_self": rnd.player == request.user,
        "reasons": roi_reports.REASONS,
        # curators who may validate can open a verified beetle in the annotator, to un-validate or correct it (#380)
        "can_revoke": has_area(request.user, BOXES) and has_area(request.user, VALIDATE),
    })


@area_required(GAME_HISTORY)
@require_GET
def game_sitting_review(request, mode, anchor_id):
    """Full visual review for a standalone non-classic sitting (Aspect, Morphology Map/Picker, Fact Check)."""
    from . import game_history_filters as filters
    from . import game_history_unified as unified
    from . import game_session_review

    if mode not in unified.NON_CLASSIC_MODES:
        raise Http404("No such sitting")
    raw_only = request.GET.get("game") or ""
    only = raw_only if raw_only in unified.NON_CLASSIC_MODES else ""
    feedback = game_session_review.sitting_session_feedback(
        request.user, mode, anchor_id, only=only, viewer=request.user,
    )
    if feedback is None:
        raise Http404("No such sitting")
    show_only = only if (only and len(feedback.get("all_modes") or set()) > 1) else ""
    return render(request, "beetles/game_round_review.html", {
        "round": None,
        "only": show_only,
        "only_label": filters.game_name(show_only),
        "show_all_url": reverse("game_sitting_review", args=[mode, anchor_id]),
        "review_subtitle": feedback.get("subtitle_label") or filters.game_name(mode),
        "review_finished_at": feedback.get("finished_at"),
        "has_extra_modes": True,
        "has_non_beetle": bool(feedback.get("has_non_beetle")),
        "show_mode_pills": len(feedback.get("modes_present") or set()) > 1,
        "feedback": feedback,
        "feedback_json": feedback["items"],
        "is_self": True,
        "reasons": roi_reports.REASONS,
        "can_revoke": has_area(request.user, BOXES) and has_area(request.user, VALIDATE),
    })


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def game_report_roi(request):
    """A player reports an ROI from one of their finished rounds as looking wrong."""
    body = _json_body(request) or {}
    rnd = GameRound.objects.filter(id=body.get("round"), player=request.user).first() if _is_uuid(body.get("round")) else None
    if rnd is None or rnd.finished_at is None:
        return JsonResponse({"error": "You can report images from your finished rounds."}, status=404)
    answer = rnd.answers.filter(index=body.get("index")).first() if isinstance(body.get("index"), int) else None
    if answer is None:
        return JsonResponse({"error": "Unknown item."}, status=404)
    roi_id = str(body.get("roi") or "")
    if roi_id not in {str(answer.roi_id), str(answer.roi_b_id), *map(str, answer.tiles or [])}:
        return JsonResponse({"error": "Unknown image."}, status=400)
    reason = body.get("reason")
    if reason not in GameReport.Reason.values:
        return JsonResponse({"error": "Please choose a reason."}, status=400)
    roi = answer.roi if str(answer.roi_id) == roi_id else (
        answer.roi_b if str(answer.roi_b_id) == roi_id else get_object_or_404(Beetles, id=roi_id))
    report = game_feedback.create_report(request.user, roi, reason, str(body.get("note") or ""), answer)
    return JsonResponse({"status": report.status, "reason": report.get_reason_display()})


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def game_report_item(request):
    """
    A player reports a photo straight from the feed (the cog in the full-image view): the beetle goes to the
    curators on the Image Annotation page and stays out of the game until they deal with it.
    Body: {"round", "index", "image": 0 or 1 (A or B, as shown; in a grid the beetle's place in it), "reason",
    "note"}, and "photo": n to report the beetle's n-th other photo (the "More photos" gallery, 1 = its first) instead
    of the one in play. In a grid the player carries on without the flagged photo: the reply lists the places flagged so
    far ("flagged") and says whether that ends the grid ("end", see _grid_over).
    """
    body = _json_body(request) or {}
    rnd = GameRound.objects.filter(id=body.get("round"), player=request.user).first() if _is_uuid(body.get("round")) else None
    index = body.get("index")
    if rnd is None or not isinstance(index, int) or not 0 <= index < len(rnd.items):
        return JsonResponse({"error": "Unknown beetle."}, status=404)
    rois = _item_rois(rnd.items[index])
    if rois is None:
        return JsonResponse({"error": "Unknown beetle."}, status=404)
    a, b = rois
    if rnd.items[index].get("tiles"):
        shown = _item_tiles(rnd.items[index])
    else:
        shown = [a] if b is None else ([b, a] if rnd.items[index].get("flip") else [a, b])
    which = body.get("image", 0)
    if not isinstance(which, int) or not 0 <= which < len(shown):
        return JsonResponse({"error": "Unknown image."}, status=400)
    reason = body.get("reason")
    if reason not in dict(FEED_REPORT_REASONS) and reason not in dict(REVIEW_REPORT_REASONS):
        return JsonResponse({"error": "Please choose a reason."}, status=400)
    answer = rnd.answers.filter(index=index).first()
    if reason in dict(REVIEW_REPORT_REASONS) and answer is None:   # the names only show once it is answered
        return JsonResponse({"error": "Please choose a reason."}, status=400)
    note = body.get("note")
    note = note.strip()[:REPORT_NOTE_MAX] if isinstance(note, str) else ""
    roi = shown[which]
    photo = body.get("photo") or 0
    if photo:
        others = game.specimen_photos(roi) if isinstance(photo, int) else []
        if not 1 <= photo <= len(others):
            return JsonResponse({"error": "Unknown photo."}, status=400)
        roi = others[photo - 1]
    report = game_feedback.create_report(request.user, roi, reason, note, answer)
    out = {"status": report.status, "reason": report.get_reason_display()}
    if rnd.items[index].get("tiles"):
        out["flagged"] = _flagged_places(shown, request.user)
        out["end"] = _grid_over(rnd.items[index], _item_mode(rnd, index), out["flagged"])
    return JsonResponse(out)


def _is_uuid(value):
    import uuid as _uuid

    try:
        _uuid.UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Round API
# ---------------------------------------------------------------------------
def _json_body(request):
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _box(roi):
    return [roi.bbox_x, roi.bbox_y, roi.bbox_width, roi.bbox_height]


# The Beetles rows a feed request has looked up, by id (None: not found). Several steps of one request look up the
# same item's beetles (its place in the batch, its photos, the next ones to prefetch), so each is fetched once (#542).
_rows = contextvars.ContextVar("game_rows", default=None)


def _beetles(ids):
    """
    {id: Beetles row} for these ids (strings) that exist, with their photo and taxon; remembered in a timed request. A
    photo of a label counts as gone (game.LABEL_PHOTO), so an item with one, in a batch built before it was left out of
    the game, is passed over like a deleted beetle.
    """
    rows = Beetles.objects.exclude(game.LABEL_PHOTO).select_related("image_asset", "taxon")
    memo = _rows.get()
    if memo is None:
        return {str(k): v for k, v in rows.in_bulk(ids).items()}
    wanted = [str(i) for i in ids if str(i) not in memo]
    if wanted:
        found = {str(k): v for k, v in rows.in_bulk(wanted).items()}
        memo.update({i: found.get(i) for i in wanted})
    return {str(i): memo[str(i)] for i in ids if memo[str(i)] is not None}


def _item_tiles(item):
    """The Beetles rows of a grid item (Odd One Out, Select all), in the order shown. None if any is gone."""
    ids = item.get("tiles") or []
    found = _beetles(ids)
    if not ids or any(i not in found or not found[i].has_bbox() for i in ids):
        return None
    return [found[i] for i in ids]


def _flagged_places(tiles, player):
    """The places in a grid whose photo this player has an open report on: the ones they flagged (#489)."""
    reported = set(GameReport.objects.filter(reporter=player, status=GameReport.Status.OPEN,
                                             roi_id__in=[t.id for t in tiles]).values_list("roi_id", flat=True))
    return [i for i, t in enumerate(tiles) if t.id in reported]


def _grid_over(item, mode, flagged):
    """
    Whether flags end a grid, unscored like a reported photo (#489): once half its photos are flagged, or in Odd One Out
    an odd one is, since without it there are not enough to find.
    """
    tiles = item.get("tiles") or []
    odds = {tiles.index(t) for t in _odd_ones(item) if t in tiles} if mode == GameRound.Mode.ODD else set()
    return 2 * len(flagged) >= len(tiles) or bool(odds & set(flagged))


def _odd_ones(item):
    """An Odd One Out item's odd ones (ids): ``odds``, or just ``a`` for a grid built before several (#540)."""
    return item.get("odds") or [item["a"]]


def _item_rois(item):
    """
    The Beetles rows of a round item, (a, b) with b None for classify and Odd One Out (whose a is the odd one, and
    whose other beetles must all still be there too). None if any is gone.
    """
    if item.get("tiles"):
        tiles = _item_tiles(item)
        return None if tiles is None else (next(t for t in tiles if str(t.id) == item["a"]), None)
    ids = [item["a"]] + ([item["b"]] if item.get("b") else [])
    found = _beetles(ids)
    if any(i not in found or not found[i].has_bbox() for i in ids):
        return None
    return found[item["a"]], found.get(item.get("b"))


def _next_index(rnd, start=None):
    """First item at or after ``start`` (default: after the last answer) whose ROIs still exist."""
    if start is None:
        last = rnd.answers.aggregate(m=Max("index"))["m"]
        start = 0 if last is None else last + 1
    for i in range(start, len(rnd.items)):
        if _item_rois(rnd.items[i]) is not None:
            return i
    return None


def _shown_rois(item):
    """The Beetles rows of an item in the order shown (A then B, or the grid's tiles). None if any is gone."""
    if item.get("tiles"):
        return _item_tiles(item)
    rois = _item_rois(item)
    if rois is None:
        return None
    a, b = rois
    return [a] if b is None else ([b, a] if item.get("flip") else [a, b])


def _crop_url(rnd, index, image, roi, size):
    """Where the feed gets a beetle's crop (game_crop); ``v`` changes with the box, so the browser may keep it for good."""
    return game_crops.crop_url(rnd.id, index, image, roi, size)


def _item_images(rnd, index, extras=False):
    """
    The photos of one item: the whole photo ("url", for the whole-photo view), its box, and the crop the feed shows
    ("small" at once, "large" swapped in when it arrives; #494) with its shape ("ar", so its tile never reshapes). With ``extras``, each also says how many other photos
    there are of that same beetle ("more"), and lists them ("photos") once the player has unlocked them
    (game_levels.SPECIMEN_PHOTOS), across single photos, pairs, and grid tiles alike.
    """
    rois = _shown_rois(rnd.items[index])
    images = [{"url": image_previews.best_url_for(r, rnd.player), "box": _box(r), "thumb": game_answer_review.thumb_url(r),
               "small": _crop_url(rnd, index, i, r, "small"), "large": _crop_url(rnd, index, i, r, "large"),
               "ar": game_crops.aspect(r)}
              for i, r in enumerate(rois)]
    if extras:
        unlocked = game.has_specimen_photos(rnd.player)
        by_roi = game.specimen_photos_bulk(rois)
        for image, roi in zip(images, rois):
            more = by_roi.get(roi.id, [])
            if more:
                image["more"] = len(more)
                if unlocked:
                    image["photos"] = [dict(game_answer_review.photo(m, user=rnd.player), aspect=m.aspect or "") for m in more]
    return images


def _item_mode(rnd, index):
    """The game of one item: a mixed feed stores it per item, a single-game round has one for all."""
    return rnd.items[index].get("mode") or rnd.mode


def _item_payload(rnd, index):
    # Grids picked before the player's step moved are built again at the new one, from the grid after this one: this
    # one's photos were loaded ahead with the beetle before it, and building it again made the player wait for new ones
    game_grid_ladder.restep(rnd, index + 1)
    payload = {
        "index": index,
        "mode": _item_mode(rnd, index),
        "position": rnd.answers.count() + 1,
        "total": game_grow.planned_size(rnd),
        "images": _item_images(rnd, index, extras=True),
        "prefetch": [],
    }
    if any(im.get("more") for im in payload["images"]):
        payload["more_level"] = game_levels.perk_level(game_levels.SPECIMEN_PHOTOS)
    if rnd.items[index].get("retry"):
        payload["again"] = True   # a beetle they got wrong before, shown again so they can learn it
    if game_crops.sharp_on_zoom(rnd.items[index]):
        payload["sharp_on_zoom"] = True   # a big grid: a tile's sharp crop loads once it is zoomed (game_crops.BIG_GRID)
    if payload["mode"] in (GameRound.Mode.ODD, GameRound.Mode.SELECT):
        grid = rnd.items[index]
        # Odd One Out: all but one share a name at this rank; the grid's size, and the player's step when it was built
        payload.update(rank=grid["rank"], size=len(grid["tiles"]), step=grid.get("step"))
        if payload["mode"] == GameRound.Mode.ODD:   # how many odd ones to find (#540); which ones stays on the server
            payload["odds"] = len(_odd_ones(grid))
        if payload["mode"] == GameRound.Mode.SELECT:   # "Select every <target>"
            payload["target"] = grid["group"][grid["rank"]]
            payload["lineage"] = game.select_lineage(grid.get("group"), grid["rank"])
    if payload["mode"] == GameRound.Mode.CLASSIFY:
        others = (GameAnswer.objects.filter(roi_id=rnd.items[index]["a"], skipped=False)
                  .exclude(player=rnd.player).values("player").distinct().count())
        if others:
            payload["others"] = others   # how many other players named it (not what they said, until you answer)
    # Let the browser start downloading the next crops while this item is answered: the next beetle's small then
    # large ones, and the small ones of the beetle after it (#542). From the middle of a batch on, the next batch is
    # built on the worker; on its last item, if it isn't there yet, it is built now so the batch can end without a
    # wait, and its first beetle comes next (#494).
    # A batch still growing (game_grow) gets its next beetles first; the look-ahead (game_upcoming) waits for them.
    growing = game_grow.wanted(rnd)
    if rnd.finished_at is None and not growing and 2 * index >= len(rnd.items) - 1:
        build_ahead_later(rnd)
    coming = []
    following = _next_index(rnd, index + 1)
    if following is not None:
        coming.append((rnd, following))
        after = _next_index(rnd, following + 1)
        if after is not None:
            coming.append((rnd, after))
    elif rnd.finished_at is None and not growing:
        ahead = _batch_ahead(rnd) or (None if _ahead_on_the_worker(rnd) else _build_ahead_once(rnd, index))
        first = _next_index(ahead, 0) if ahead else None
        if first is not None:
            coming.append((ahead, first))
    for n, (batch, at) in enumerate(coming):
        upcoming = _item_images(batch, at)
        sharp = n == 0 and "large" in game_crops.sizes_ahead(batch.items[at])   # never a big grid's (sharp_on_zoom)
        payload["prefetch"] += [im["small"] for im in upcoming] + ([im["large"] for im in upcoming] if sharp else [])
    return payload


# ---------------------------------------------------------------------------
# Speed (#494): the next batch is built while the last item of a batch is on screen, the end of a batch is
# refreshed on the worker, and each beetle comes as a crop cut on the server.
# ---------------------------------------------------------------------------
def _batch_ahead(rnd):
    """The batch built to follow ``rnd`` (_build_ahead), if there is one: a later unfinished one with no answers."""
    return (GameRound.objects.filter(player_id=rnd.player_id, mode=rnd.mode, finished_at__isnull=True,
                                     started_at__gt=rnd.started_at, answers__isnull=True)
            .exclude(id=rnd.id).order_by("started_at").first())


def _build_ahead(rnd, index, whole=False):
    """
    Build the batch that follows ``rnd`` while its last item (``index``) is still being answered, so the feed can
    prefetch its first beetle and the batch can end without a wait. Beetles still to come in ``rnd`` are left out of
    it. None when there is nothing new to build. Built in a request, it starts small and grows (game_grow); ``whole``
    (the worker) builds all of it.
    """
    start = game.start_round if whole else game_grow.start_round
    fresh = start(rnd.player, rnd.mode, fresh_only=True)
    if fresh is None:
        return None
    # built from the middle of a batch (#542): the rest of it, and every other photo of those specimens, will have
    # been named in its reviews by then (#541)
    coming = game.same_specimen_text(set().union(*(game._item_ids(item) for item in rnd.items[index:])))
    items = [item for item in fresh.items if coming.isdisjoint(game._item_ids(item))]
    if not items:
        fresh.delete()
        return None
    if len(items) < len(fresh.items):
        fresh.items = items
        fresh.save(update_fields=["items"])
    if fresh.notice:   # not saved with the batch: kept until the feed reaches it (_next_batch)
        from django.core.cache import cache

        cache.set(AHEAD_NOTICE.format(fresh.id), fresh.notice, 60 * 60 * 24)
    return fresh


AHEAD_LOCK = "game:ahead-building:{}"   # a batch's next batch is queued for, or being built on, the worker
AHEAD_LOCK_SECONDS = 120                 # after which the feed builds it itself (a worker that's down or far behind)
AHEAD_RUNNING = "game:ahead-running:{}"  # a batch's next batch is being built right now, here or on the worker


def _build_ahead_once(rnd, index, whole=False):
    """
    _build_ahead, unless a batch built ahead is there already or being built elsewhere this moment (the worker, or the
    feed's look-ahead in another request), so two are never built for one batch. None when it isn't built here.
    """
    if not cache.add(AHEAD_RUNNING.format(rnd.id), 1, AHEAD_LOCK_SECONDS):
        return None
    try:
        return _batch_ahead(rnd) or _build_ahead(rnd, index, whole=whole)
    finally:
        cache.delete(AHEAD_RUNNING.format(rnd.id))


def _ahead_on_the_worker(rnd):
    return bool(cache.get(AHEAD_LOCK.format(rnd.id)))


def build_ahead_later(rnd):
    """
    From the middle of a batch on: have the worker build the batch that follows it (build_ahead_now), once, so it is
    ready well before the last item instead of being built while the player waits on it (#542). Where game work stays
    in the request, or the queue can't be reached, the last item builds it as before.
    """
    if not game.game_setting("GAME_RECOMPUTE_IN_BACKGROUND", False) or _ahead_on_the_worker(rnd):
        return
    from .tasks import build_game_batch_ahead_task

    def queue():
        if not cache.add(AHEAD_LOCK.format(rnd.id), 1, AHEAD_LOCK_SECONDS):
            return
        if _batch_ahead(rnd) is not None:
            cache.delete(AHEAD_LOCK.format(rnd.id))
            return
        try:
            build_game_batch_ahead_task.apply_async(args=[str(rnd.id)], retry=False)
        except Exception:
            cache.delete(AHEAD_LOCK.format(rnd.id))
            logger.info("Batch after %s not queued: it is built on its last item", rnd.id)

    transaction.on_commit(queue)


def build_ahead_now(round_id):
    """The worker's part of build_ahead_later: the next batch, unless the feed has moved on or has one already."""
    try:
        rnd = GameRound.objects.filter(id=round_id).first()
        if rnd is None or rnd.finished_at is not None or _batch_ahead(rnd) is not None:
            return None
        index = _next_index(rnd)
        if index is None:
            return None
        return _build_ahead_once(rnd, index, whole=True)
    finally:
        cache.delete(AHEAD_LOCK.format(round_id))


def _drop_ahead(rnd):
    """A batch built ahead under rules that no longer apply (a new level opened a game): it goes, unanswered."""
    ahead = _batch_ahead(rnd)
    if ahead is not None:
        ahead.delete()


AHEAD_NOTICE = "game:ahead-notice:{}"


def _next_batch(rnd):
    """
    The batch that carries the feed on after ``rnd``, and its first item: the one built ahead, or a new one. Either
    has its ``notice`` (game.start_round): a batch built ahead gets it back from the cache, where _build_ahead left it.
    """
    ahead = _batch_ahead(rnd)
    if ahead is not None:
        first = _next_index(ahead, 0)
        if first is not None and rnd.mode == GameRound.Mode.MIXED:
            chosen = game.play_mode(rnd.player)
            allowed_classic = set(game.selected_classic_modes(rnd.player))
            item_mode = ahead.items[first].get("mode") or ahead.mode
            if (chosen in game.BUILDERS and item_mode != chosen) or (allowed_classic and item_mode not in allowed_classic):
                first = None
        if first is not None:
            from django.core.cache import cache

            ahead.notice = cache.get(AHEAD_NOTICE.format(ahead.id)) or ""
            return ahead, first
        ahead.delete()   # its beetles have gone since, or the chosen game changed
    fresh = game_grow.start_round(rnd.player, rnd.mode, fresh_only=True)   # its first beetles now, the rest later
    return fresh, (_next_index(fresh, 0) if fresh else None)


LEVEL_SHOWN = "game:level-shown:{}"


def _late_level_events(player, before, events, level, now=None):
    """
    A level reached through the work done after a batch (on the worker, between two answers) raises no event on its
    own: play_events compares the moments just before and after one answer. So the feed remembers the last level it
    showed each player, and announces a higher one on the next answer (toast and gold confetti), once. Without the
    cache nothing is announced twice: a level it doesn't know of is simply remembered.
    """
    from django.core.cache import cache

    key = LEVEL_SHOWN.format(player.pk)
    shown = cache.get(key)
    cache.set(key, level, 60 * 60 * 24 * 30)
    if shown is None or level <= shown or any(e["kind"] == "level" for e in events):
        return []
    # what the player had at the level last shown, plus any unlocks granted or kept outside the levels
    extra = set(before["perks"]) - game_levels.unlocked_perks(before["level"] - 1)
    then = dict(before, level=shown, perks=sorted(game_levels.unlocked_perks(shown - 1) | extra))
    return [e for e in game_rewards.play_events(player, then, badges=False, now=now) if e["kind"] in ("level", "proposals")]


def _timed(view):
    """Log how long a feed request took and what it built (one line), so lag shows in the server logs (#494)."""
    @wraps(view)
    def timed(request, *args, **kwargs):
        stats = {"batches": 0, "items": 0, "crops": 0}
        token, rows = game_crops.built.set(stats), _rows.set({})
        memo = game.reveals_memo.set({})
        started = time.perf_counter()
        try:
            return view(request, *args, **kwargs)
        finally:
            game.reveals_memo.reset(memo)
            _rows.reset(rows)
            game_crops.built.reset(token)
            logger.info("%s took %d ms: %d new batch(es), %d item(s), %d crop(s) queued", view.__name__,
                        (time.perf_counter() - started) * 1000, stats["batches"], stats["items"], stats["crops"])
    return timed


@area_required(GAME_PLAY, on_denied="json")
@require_GET
def game_crop(request, round_id, index, image, size):
    """
    One beetle of the player's own batch, as the crop the feed shows (game_crops), cut on first request. The URL names
    the batch, the item and the photo, never the beetle, so it gives away nothing the feed doesn't show.
    """
    size = game_crops.size_name(size)   # from here on, SIZES' own key: the request's string never reaches a path
    if size is None:
        raise Http404("Unknown size.")
    rnd = get_object_or_404(GameRound, id=round_id, player=request.user)
    rois = _shown_rois(rnd.items[index]) if index < len(rnd.items) else None
    if not rois or image >= len(rois) or not game.playable_rois().filter(pk=rois[image].pk).exists():
        raise Http404("Unknown beetle.")
    path = game_crops.ensure(rois[image], size)
    if path is None:
        raise Http404("No crop.")
    response = FileResponse(open(path, "rb"), content_type=game_crops.file_format()[2])
    # the name changes with the box (?v=), so the browser can keep it for good; private, as it needs a login
    response["Cache-Control"] = "private, max-age=31536000, immutable"
    return response


def _finish(rnd):
    game.finish_round(rnd)
    summary = game.player_summary(rnd.player)
    summary["round_labelled"] = rnd.answers.filter(skipped=False).count()
    return {"done": True, "summary": summary, "review_url": reverse("game_round_review", args=[rnd.id]),
            "caught_up": game.nothing_to_play(rnd.player, rnd.mode)}   # why, and whether clearing the focus gives more


@area_required(GAME_PLAY, on_denied="json")
@require_POST
@_timed
def game_start(request):
    body = _json_body(request)
    mode = (body or {}).get("mode")
    if mode not in MODES:
        return JsonResponse({"error": "Unknown game mode."}, status=400)
    if mode in game_levels.GAME_PERK:
        info = game_levels.for_player(request.user)
        if mode not in game_levels.games(info["perks"]):
            return JsonResponse(
                {"error": f"{game_levels.GAME_NAMES[mode]} unlocks at level {game_levels.game_level(mode)}."},
                status=403,
            )

    # Pick up where the player left off (e.g. after a reload) before starting afresh. "fresh" (after changing the
    # game or focus) closes what is left of the current batch, and any built ahead of it under the old choice, so the
    # new choice applies straight away; the closing is done on the worker (#542).
    rnd = game.resumable_round(request.user, mode)
    fresh = bool((body or {}).get("fresh"))
    index = _next_index(rnd) if rnd and not fresh else None
    if index is not None and mode == GameRound.Mode.MIXED:
        chosen = game.play_mode(request.user)
        allowed_classic = set(game.selected_classic_modes(request.user))
        item_mode = rnd.items[index].get("mode") or rnd.mode
        if (chosen in game.BUILDERS and item_mode != chosen) or item_mode not in allowed_classic:
            index = None
    if index is None:
        if rnd is not None:
            _drop_ahead(rnd)
            game.finish_round_later(rnd)
        # If the player's mixed selection contains only non-classic modes (Orientation / Morphology / Fact Check),
        # hand control directly to the extra-mode shuffle without requiring classic image rounds.
        if mode == GameRound.Mode.MIXED and not game.selected_classic_modes(request.user):
            prefs_data = _prefs(request.user)
            am = prefs_data.get("all_modes") or {}
            if am.get("orient_in_mixed") or am.get("morph_in_mixed") or am.get("fact_in_mixed"):
                focus = game.player_focus(request.user)
                return JsonResponse({
                    "round": None,
                    "item": None,
                    "only_extras": True,
                    "chip": _chip(request.user),
                    "focus": f"{focus[0].capitalize()}: {focus[1]}" if focus else "",
                    "prefs": prefs_data,
                    "notice": "",
                })
        # after a switch of game, the batch the worker built for it while they played (game_warm), if there is one
        # else a new one: its first beetles now, the rest on the worker or as the feed goes (game_grow, #575)
        # a batch the worker built ahead (for the page load, after a round, or the switch): ready at once; else built here
        use_warm = True
        if mode == GameRound.Mode.MIXED:
            from .models import GamePreference
            pref_obj = GamePreference.objects.filter(player=request.user).only("play_mode", "selected_modes").first()
            if pref_obj and pref_obj.selected_modes and pref_obj.play_mode == GamePreference.PlayMode.BOTH:
                use_warm = False
        rnd = (game_warm.take(request.user, mode) if use_warm else None) or game_grow.start_round(request.user, mode)
        index = _next_index(rnd, 0) if rnd else None
    if index is None:   # nothing in their game: say why (no beetles yet, all seen, their focus, ...)
        # with the toolbar's choices, so the page can offer another game (#604)
        return JsonResponse(
            {
                "error": game.nothing_to_play(request.user, mode)["text"],
                "prefs": _prefs(request.user),
                "orient_on": orient_game.available(),
                "orient_url": reverse("orient_game"),
            },
            status=404,
        )
    focus = game.player_focus(request.user)
    return JsonResponse({
        "round": str(rnd.id), "item": _item_payload(rnd, index), "chip": _chip(request.user),
        "focus": f"{focus[0].capitalize()}: {focus[1]}" if focus else "",
        "prefs": _prefs(request.user),
        # a line for the page about this batch, "" when there is nothing to say (game.start_round)
        "notice": getattr(rnd, "notice", ""),
    })


def _prefs(player):
    """The game and focus choices for the feed's toolbar: what is chosen, and what is unlocked at which level."""
    from .models import GamePreference

    info = game_levels.for_player(player)
    pref = GamePreference.objects.filter(player=player).first()
    focus = game.player_focus(player)
    available = game_levels.games(info["perks"])
    orient_on = orient_game.available()
    morph_on = morph_game.available()
    fact_on = fact_game.available()
    avail_extra = {k for k, ok in (("orient", orient_on), ("morph", morph_on), ("fact", fact_on)) if ok}
    unlocked_modes = game_levels.unlocked_game_modes(player, info=info, available_extra=avail_extra)
    selected_modes = game_levels.selected_modes_for(player, info=info, available_extra=avail_extra)
    selected_set = set(selected_modes)
    all_selected = bool(unlocked_modes) and selected_set == set(unlocked_modes)

    want_locate = "morph_locate" in selected_set
    want_pair = "morph_pair" in selected_set
    morph_submode = "locate" if (want_locate and not want_pair) else ("match" if (want_pair and not want_locate) else "")

    warm_shares = game_levels.all_mode_shares(
        player, info=info, available_extra=avail_extra, session_answered=game_levels.FACT_MIN_SESSION_ANSWERS,
    )
    morph_locate_w = warm_shares.get("morph_locate", 0.0)
    morph_pair_w = warm_shares.get("morph_pair", 0.0)
    morph_total_w = morph_locate_w + morph_pair_w
    picker = mode_picker_context(
        player, current_mode="mixed", orient_on=orient_on, morph_on=morph_on, source_on=fact_on, info=info,
    )
    return {
        "level": info["level"],
        "play_mode": game.play_mode(player, info),
        "selected_modes": selected_modes,
        "all_selected": all_selected,
        "active_label": picker["active_label"],
        "active_icon": picker["active_icon"],
        "mode_catalog": picker["modes"],
        "games": [{"key": g, "name": game_levels.GAME_NAMES[g], "unlocked": g in available,
                   "level": game_levels.game_level(g)} for g in game_levels.GAMES],
        "choose_game": game_levels.CHOOSE_GAME in info["perks"],
        "light": game_levels.LIGHT in info["perks"],
        "choose_game_level": game_levels.perk_level(game_levels.CHOOSE_GAME),
        "morph_unlocked": game_levels.MORPH_PAIR in info["perks"],
        "morph_locate_unlocked": True,
        "morph_pair_unlocked": game_levels.MORPH_PAIR in info["perks"],
        "source_unlocked": game_levels.FACT_CHECK in info["perks"],
        "all_modes": {
            "orient_on": orient_on,
            "orient_in_mixed": "orient" in warm_shares,
            "orient_weight": round(warm_shares.get("orient", 0.0), 3),
            "morph_in_mixed": morph_total_w > 0,
            "morph_locate_in_mixed": morph_locate_w > 0,
            "morph_locate_weight": round(morph_locate_w, 3),
            "morph_pair_in_mixed": morph_pair_w > 0,
            "morph_pair_weight": round(morph_pair_w, 3),
            "morph_submode": morph_submode,
            "morph_weight": round(morph_total_w, 3),
            "fact_in_mixed": "fact" in warm_shares,
            "fact_weight": round(warm_shares.get("fact", 0.0), 3),
            "fact_min_session": game_levels.FACT_MIN_SESSION_ANSWERS,
            "fact_skip_cooldown": game_levels.FACT_SKIP_COOLDOWN_STREAK,
            "classic_count": sum(1 for k in selected_modes if k in game.BUILDERS),
            "orient_url": reverse("orient_game"),
            "morph_locate_url": mode_url("morph_locate"),
            "morph_pair_url": mode_url("morph_pair"),
            "source_url": reverse("fact_game"),
            "orient_next_url": reverse("orient_game_next"),
            "orient_answer_url": reverse("orient_game_answer"),
            "orient_report_url": reverse("orient_game_report_image"),
            "morph_next_url": reverse("morph_game_next"),
            "morph_answer_url": reverse("morph_game_answer"),
            "fact_next_url": reverse("fact_game_next"),
            "fact_answer_url": reverse("fact_game_answer"),
        },
        "focus": {"rank": focus[0], "value": focus[1]} if focus else None,
        "focus_ranks": [
            {"rank": r, "unlocked": perk in info["perks"], "level": game_levels.perk_level(perk)}
            for r, perk in game_levels.FOCUS_PERK.items()
        ],
        "saved_focus": {"rank": pref.focus_rank, "value": pref.focus_value} if pref and pref.focus_rank else None,
    }


@area_required(GAME_PLAY, on_denied="json")
@require_POST
@_timed
def game_prefs(request):
    """
    Change the active game modes (selected_modes or legacy play_mode) or the focus from the feed. Each only if unlocked.
    Body: {"selected_modes": [...]} and/or {"play_mode": ...} and/or {"focus_rank": ..., "focus_value": ...}.
    """
    from .models import GamePreference

    body = _json_body(request) or {}
    info = game_levels.for_player(request.user)
    pref, _ = GamePreference.objects.get_or_create(player=request.user)
    before = (pref.play_mode, list(pref.selected_modes or []), pref.focus_rank, pref.focus_value)
    redirect_url = ""

    if "selected_modes" in body:
        raw_modes = body.get("selected_modes")
        if not isinstance(raw_modes, list):
            return JsonResponse({"error": "Invalid game selection."}, status=400)
        if any(not isinstance(k, str) or k not in game_levels.ALL_GAME_MODE_MAP for k in raw_modes):
            return JsonResponse({"error": "Unknown game."}, status=400)
        if not raw_modes:
            pref.selected_modes = []
            pref.play_mode = GamePreference.PlayMode.BOTH
        else:
            raw_set = set(raw_modes)
            clean = [
                k for k in game_levels.ALL_GAME_MODE_KEYS
                if k in raw_set and game_levels.mode_unlocked(k, info["perks"])
            ]
            if not clean:
                return JsonResponse({"error": "Select at least one unlocked game."}, status=400)
            all_unlocked = game_levels.unlocked_game_modes(request.user, info=info)
            if all_unlocked and set(clean) >= set(all_unlocked):
                pref.selected_modes = []
                pref.play_mode = GamePreference.PlayMode.BOTH
            else:
                pref.selected_modes = clean
                if len(clean) == 1 and clean[0] in game.BUILDERS:
                    pref.play_mode = clean[0]
                else:
                    pref.play_mode = GamePreference.PlayMode.BOTH
                    if len(clean) == 1 and clean[0] not in game.BUILDERS:
                        redirect_url = mode_url(clean[0])
    elif "play_mode" in body:
        mode = body.get("play_mode")
        if mode not in GamePreference.PlayMode.values:
            return JsonResponse({"error": "Unknown game."}, status=400)
        if mode in game_levels.GAME_PERK and mode not in game_levels.games(info["perks"]):
            return JsonResponse({"error": f"{game_levels.GAME_NAMES[mode]} unlocks at level {game_levels.game_level(mode)}."},
                                status=403)
        if mode != "pair" and game_levels.CHOOSE_GAME not in info["perks"]:
            level = game_levels.perk_level(game_levels.CHOOSE_GAME)
            return JsonResponse({"error": f"Choosing your game unlocks at level {level}."}, status=403)
        pref.play_mode = mode
        pref.selected_modes = [] if mode == GamePreference.PlayMode.BOTH else [mode]

    if "focus_rank" in body:
        rank = body.get("focus_rank") or ""
        value = str(body.get("focus_value") or "").strip()[:100]
        if not rank:
            pref.focus_rank, pref.focus_value = "", ""
        elif rank not in game_levels.FOCUS_PERK:
            return JsonResponse({"error": "Unknown focus."}, status=400)
        elif game_levels.FOCUS_PERK[rank] not in info["perks"]:
            level = game_levels.perk_level(game_levels.FOCUS_PERK[rank])
            return JsonResponse({"error": f"Focus on a {rank} unlocks at level {level}."}, status=403)
        else:
            canonical = (Taxon.objects.filter(game.COMPLETE_TAXON, **{f"{rank}__iexact": value})
                         .values_list(rank, flat=True).first()) if value else None
            if not canonical:
                return JsonResponse({"error": f"Choose a {rank} from the list."}, status=400)
            pref.focus_rank, pref.focus_value = rank, canonical
    pref.save()
    if (pref.play_mode, list(pref.selected_modes or []), pref.focus_rank, pref.focus_value) != before:
        cache.delete(game_warm.KEY.format(request.user.pk, GamePreference.PlayMode.BOTH))
        rnd = game.resumable_round(request.user, GameRound.Mode.MIXED)
        if rnd is not None:
            _drop_ahead(rnd)
            game.finish_round_later(rnd)
    out = {"prefs": _prefs(request.user)}
    if redirect_url:
        out["redirect_url"] = redirect_url
    return JsonResponse(out)


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def game_warm_others(request):
    """
    The feed is up: have the worker build a batch for each game the player could switch to (game_warm), so switching
    rarely waits. Body: {"mode": the page's game}. Cheap when they are built already.
    """
    mode = (_json_body(request) or {}).get("mode")
    return JsonResponse({"queued": game_warm.warm_later(request.user, mode)})


UPCOMING = 3   # beetles the feed loads ahead of the one on screen


@area_required(GAME_PLAY, on_denied="json")
@require_GET
@_timed
def game_upcoming(request, round_id):
    """
    The feed's look-ahead (#575), asked for while the player is busy with the beetle at ``?index=``: the crops of the
    next UPCOMING beetles, across the end of the batch into the next one, so the browser has them loaded and decoded
    before Next. Only their photos, never their names: what is shown next still comes with the answer, so a change on
    the way (a grid built again at a new step, a new level) can't show anything stale. Where the worker hasn't caught
    up, this is also where the work for those beetles gets done, off the player's path: a batch started small grows a
    few beetles, and near its end the next batch is built.
    """
    rnd = get_object_or_404(GameRound, id=round_id, player=request.user)
    try:
        index = int(request.GET.get("index", ""))
    except ValueError:
        return JsonResponse({"error": "Which beetle?"}, status=400)
    if rnd.finished_at is not None or not 0 <= index < len(rnd.items):
        return JsonResponse({"items": []})
    if game_grow.wanted(rnd) and len(rnd.items) - index - 1 < UPCOMING:
        game_grow.grow(rnd, game_grow.STEP)
    coming, at = [], index
    while len(coming) < UPCOMING:
        at = _next_index(rnd, at + 1)
        if at is None:
            break
        coming.append((rnd, at))
    if len(coming) < UPCOMING and not game_grow.wanted(rnd):
        ahead = _batch_ahead(rnd) or _build_ahead_once(rnd, index)
        at = -1
        while ahead is not None and len(coming) < UPCOMING:
            at = _next_index(ahead, at + 1)
            if at is None:
                break
            coming.append((ahead, at))
    items = []
    for batch, at in coming:
        images = _item_images(batch, at)
        sharp = "large" in game_crops.sizes_ahead(batch.items[at])   # a big grid's wait until a tile is zoomed
        items.append({"round": str(batch.id), "index": at, "small": [im["small"] for im in images],
                      "large": [im["large"] for im in images] if sharp else []})
    return JsonResponse({"items": items})


def _chip(player, state=None):
    """The small counters in the feed's header: today's beetles against the daily goal, and the day streak."""
    state = game_rewards.progress(player) if state is None else state
    chip = {k: state[k] for k in ("today", "goal", "goal_met", "streak", "level", "level_name", "score", "next_at",
                                  "level_progress", "rank", "rank_next")}
    chip["level_icon"] = game_levels.level_icon(state["level"])
    return chip


def _clean_classification(body):
    """The rank values from a classify answer, or None if they don't match the taxonomy."""
    answer = {r: str(body.get(r) or "").strip()[:100] for r in game.RANKS}
    if answer["species"] and not answer["genus"]:
        return None
    if not any(answer.values()):
        return None
    if not taxa_tree.known(answer):
        return None
    return answer


def _deeper_than(rank, depth):
    """True if a rank depth (subfamily 0 ... species 3) is past the deepest rank the player has open yet."""
    return depth > game_levels.RANK_ORDER.index(rank)


def _response_ms(body):
    try:
        value = int(body.get("elapsed_ms"))
    except (TypeError, ValueError):
        return None
    return value if 0 <= value <= MAX_RESPONSE_MS else None


ANSWERED_BEFORE = "You had already answered that beetle. Your first answer counts."


def _late_skip(rnd, index):
    """
    The skip that an answer to the beetle at ``index`` takes the place of: the batch's last answer, or None. On a slow
    server a skip can still be on its way when the player loads the page again. They get the same beetle back, and by the
    time they answer it the skip is saved: their answer was refused, and lost. (A skip's reply names nothing.)
    """
    last = rnd.answers.order_by("-index").first()
    if last is None or last.index != index or last.score_hold or not (last.skipped or last.pair_answer == "unsure"):
        return None
    return last if _item_rois(rnd.items[index]) is not None else None


@area_required(GAME_PLAY, on_denied="json")
@require_POST
@_timed
def game_answer(request, round_id):
    rnd = get_object_or_404(GameRound, id=round_id, player=request.user)
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Invalid request."}, status=400)

    index, skip = _next_index(rnd), None
    if index is None or body.get("index") != index:
        skip = _late_skip(rnd, body.get("index"))
        if skip is None and index is None and rnd.finished_at is None:
            return JsonResponse(_finish(rnd))
        if skip is None:
            return JsonResponse({"error": ANSWERED_BEFORE}, status=409)
        index = skip.index

    item = rnd.items[index]
    roi_a, roi_b = _item_rois(item)
    before = game_rewards.progress(request.user)
    record = GameAnswer(
        round=rnd, player=request.user, mode=_item_mode(rnd, index), index=index,
        is_check=bool(item.get("check")), is_retry=bool(item.get("retry")), roi=roi_a, roi_b=roi_b,
        skipped=bool(body.get("skipped") or body.get("reported")), response_ms=_response_ms(body),
        # moving on from a beetle they just reported: no points either way
        score_hold=bool(body.get("reported")),
    )
    tiles = grid = None
    if record.mode in (GameRound.Mode.ODD, GameRound.Mode.SELECT):
        tiles = _item_tiles(item)
        record.tiles, record.grid_rank, record.grid_group = item["tiles"], item["rank"], item["group"]
        record.grid_step = item.get("step")
        record._grid_tiles = tiles
        # Photos flagged before answering (each one reported) are left out; half of them, or the odd one, end the grid
        # unscored like a reported photo (#489)
        flagged = body.get("flagged") or []
        if (not isinstance(flagged, list) or len(set(map(str, flagged))) != len(flagged)
                or any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(tiles) for i in flagged)):
            return JsonResponse({"error": "Unknown flagged photo."}, status=400)
        record.flagged = sorted(set(flagged) & set(_flagged_places(tiles, request.user)))
        if _grid_over(item, record.mode, record.flagged):
            record.skipped = record.score_hold = True
    if record.mode == GameRound.Mode.ODD:
        # roi_b: the odd one the round was built around. Only a pick on a validated beetle is scored straight away.
        record.roi_b, record.is_check = roi_a, False
    if record.is_check and roi_a.taxon:
        record.ref_subfamily = roi_a.taxon.subfamily or ""
        record.ref_tribe = roi_a.taxon.tribe or ""
        record.ref_genus = roi_a.taxon.genus or ""
        record.ref_species = roi_a.taxon.species or ""

    scores = {}
    if not record.skipped:
        if record.mode == GameRound.Mode.CLASSIFY:
            answer = _clean_classification(body)
            if answer is None:
                return JsonResponse({"error": "Please choose a name from the lists."}, status=400)
            if any(answer[r] and _deeper_than(before["rank"], game.RANKS.index(r)) for r in game.RANKS):
                return JsonResponse({"error": "That rank isn't open yet."}, status=400)
            for r, v in answer.items():
                setattr(record, r, v)
            if not record.is_check and record.genus and record.species:
                record.new_species = game_discoveries.is_new_species(record.genus, record.species)
            if record.is_check:
                scores = game.score_classification(answer, roi_a.taxon)
        elif record.mode == GameRound.Mode.ODD:
            # At least as many picks as the grid has odd ones (#540); more when the player sees more (an AI beetle that
            # looks odd too: a vote). A lone "pick" is how the feed sent one before
            want = len(_odd_ones(item))
            picks = body.get("picks", [body["pick"]] if "pick" in body else None)
            if (not isinstance(picks, list) or len(picks) < want or len(set(map(str, picks))) != len(picks)
                    or any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(tiles) for i in picks)):
                return JsonResponse({"error": "Please pick a beetle." if want == 1 else f"Please pick {want} beetles."},
                                    status=400)
            if set(picks) & set(record.flagged):
                return JsonResponse({"error": "That photo is flagged: pick another beetle."}, status=400)
            record.picks = sorted(picks)
            record.roi = tiles[record.picks[0]]
            right = game.odd_verdict(game.score_odd_grid(tiles, record.picks, record.grid_rank, record.grid_group,
                                                         record.flagged))
            # scored straight away once the truth tells: any pick on one of the rest, or every pick on a validated beetle
            record.is_check = right is not None
            if record.is_check:
                t = next((tiles[i].taxon for i in record.picks if game_scoring.is_truth(tiles[i])), None)
                if t is not None:
                    record.ref_subfamily, record.ref_tribe = t.subfamily or "", t.tribe or ""
                    record.ref_genus, record.ref_species = t.genus or "", t.species or ""
                scores = {record.grid_rank: right}
        elif record.mode == GameRound.Mode.SELECT:
            picks = body.get("picks")
            if (not isinstance(picks, list) or not picks or len(set(map(str, picks))) != len(picks)
                    or any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(tiles) for i in picks)):
                return JsonResponse({"error": "Tap the beetles first."}, status=400)
            if set(picks) & set(record.flagged):
                return JsonResponse({"error": "A flagged photo can't be tapped."}, status=400)
            record.picks = sorted(picks)
            grid = game.score_select(tiles, record.picks, record.grid_rank, record.grid_group, record.flagged)
            if grid["members"]:
                scores = {record.grid_rank: grid["perfect"]}   # the rank's "correct": a perfect grid
        else:
            choice = body.get("pair_answer")
            if choice not in dict(PAIR_CHOICES):
                return JsonResponse({"error": "Please choose an answer."}, status=400)
            if choice in game.PAIR_DEPTH and _deeper_than(before["rank"], game.PAIR_DEPTH[choice]):
                return JsonResponse({"error": "That rung isn't open yet."}, status=400)
            record.pair_answer = choice
            if record.is_check:
                scores = game.score_pair(choice, roi_a.taxon, roi_b.taxon)
    for r, ok in scores.items():
        setattr(record, f"correct_{r}", ok)
    if skip is not None:   # gone before seen_before looks: a skipped beetle counts as shown there
        game_scoring.take_back(skip)
    if not (record.skipped or record.is_retry):
        # A beetle whose names the player was shown recently (#541, #555): reduced points and excluded from expertise.
        # On multi-tile grids, evaluate only target/answered tiles so a distractor seen days ago doesn't void the grid.
        if record.mode == GameRound.Mode.SELECT:
            shown = [tiles[i].id for i, st in enumerate(grid["tiles"]) if st in ("right", "wrong", "missed", "vote")]
        elif record.mode == GameRound.Mode.ODD:   # every odd one and every pick of a grid with several (#540)
            shown = [*_odd_ones(item), *(tiles[i].id for i in record.picks)]
        else:
            shown = [b.id for b in (record.roi, record.roi_b) if b is not None]
        record.seen_before = game.seen_recently(request.user, shown)
    game_scoring.note_difficulty(record)   # how hard the beetle is now: its points follow it (#492)
    try:
        with transaction.atomic():
            record.save()
    except IntegrityError:
        # The same item was submitted twice (double tap, two tabs), or its late skip was saved this very moment
        skip = _late_skip(rnd, index)
        if skip is None:
            return JsonResponse({"error": ANSWERED_BEFORE}, status=409)
        with transaction.atomic():
            game_scoring.take_back(skip)
            record.save()
    if rnd.finished_at is not None:
        # A page that goes closes its batch (game_exit). On a slow server that can come in after the next page has picked
        # the batch up again: the answer counts, and the batch goes on until its end
        rnd.finished_at = None
        rnd.save(update_fields=["finished_at"])

    game_scoring.score_new_answer(record)
    game_grid_ladder.update(record)   # the grid games grow, or shrink, with each grid answered (#489)
    after = game_rewards.progress(request.user)
    extra = {
        # what the answer earned next to what is known about the beetle, shown before the next one (#488)
        "review": game_answer_review.review(record, item),
        "events": game_rewards.play_events(request.user, before, now=after),
        "chip": _chip(request.user, state=after),
    }
    extra["events"] += _late_level_events(request.user, before, extra["events"], extra["chip"]["level"], now=after)
    if any(e["kind"] == "level" for e in extra["events"]):
        # A new level's unlocks apply at once: the toolbar learns about them, and when the level opens a new game
        # the rest of this batch (picked under the old rules) is set aside for a fresh one.
        extra["prefs"] = _prefs(request.user)
        opened = {g["key"] for g in extra["prefs"]["games"] if g["unlocked"]}
        if opened - set(game_levels.games(before["perks"])):
            _drop_ahead(rnd)
            game.finish_round_later(rnd)
            fresh = game_grow.start_round(request.user, rnd.mode, fresh_only=True)
            first = _next_index(fresh, 0) if fresh else None
            if first is not None:
                return JsonResponse(dict(extra, round=str(fresh.id), item=_item_payload(fresh, first), notice=fresh.notice))
    nxt = _next_index(rnd, index + 1)
    if body.get("item_later"):
        # The review first (#602), always: whatever comes next comes from game_item, which the page asks for while the
        # player reads the review. That is the next beetle of this batch, or, past its last one, the beetles a batch
        # started small still gets or the next batch (_carry_on): building those here kept the review waiting for
        # seconds at the end of a batch.
        return JsonResponse(dict(extra, next=index + 1 if nxt is None else nxt))
    if nxt is None:
        return JsonResponse(dict(extra, **_carry_on(rnd, index + 1)))
    return JsonResponse(dict(extra, item=_item_payload(rnd, nxt)))


def _carry_on(rnd, start):
    """
    What follows when the batch has no beetle at or after ``start``: the next of the beetles a batch started small
    still gets (#575), else the next batch's first beetle (with its "round" and "notice"), else the end of the feed
    ("done", _finish). For the reply to a skip, or to game_item after an answer sent with "item_later".
    """
    if game_grow.wanted(rnd):
        # a batch started small that neither the worker nor the look-ahead has grown yet: its next beetles now
        game_grow.grow_or_wait(rnd, game_grow.FIRST)
        nxt = _next_index(rnd, start)
        if nxt is not None:
            return {"item": _item_payload(rnd, nxt)}
    # The feed carries straight on into a new batch (usually built ahead), and the work of closing this one is
    # done on the worker. It only ends when there is nothing new left to show.
    fresh, first = _next_batch(rnd)
    if first is not None:
        game.finish_round_later(rnd)
        return {"round": str(fresh.id), "item": _item_payload(fresh, first), "notice": fresh.notice}
    return _finish(rnd)


@area_required(GAME_PLAY, on_denied="json")
@require_GET
@_timed
def game_item(request, round_id, index):
    """
    The next beetle of the player's batch, after an answer sent with "item_later" (#602): the same as the answer would
    have carried, asked for while its review is up. Only the next one to answer; anything else is out of step. Past
    the batch's last beetle (``index`` just after the last answer) it is what carries the feed on (_carry_on): a
    beetle the batch still gets, the next batch's first ("round" says which), or the end of the feed ("done").
    """
    rnd = get_object_or_404(GameRound, id=round_id, player=request.user)
    if rnd.finished_at is None:
        at = _next_index(rnd)
        if at is not None and at == index:
            return JsonResponse({"item": _item_payload(rnd, index)})
        last = rnd.answers.aggregate(m=Max("index"))["m"]
        if at is None and last is not None and index == last + 1:
            return JsonResponse(_carry_on(rnd, index))
    return JsonResponse({"error": "Out of step with the round; please reload."}, status=409)


@area_required(GAME_PLAY, on_denied="json")
@require_GET
def game_prepare(request, round_id):
    """
    While the player chooses (#602): work out what is known about the beetles on screen (?index=), what the other
    players and IBBI-AI say about the ones nobody has validated, so the review after Submit only reads it. Kept on the
    server (game_answer_review.prepare); the reply says nothing about them, so it gives nothing away before the answer.
    """
    rnd = get_object_or_404(GameRound, id=round_id, player=request.user)
    try:
        index = int(request.GET.get("index", ""))
    except ValueError:
        return JsonResponse({"error": "Which beetle?"}, status=400)
    if rnd.finished_at is None and 0 <= index < len(rnd.items):
        rois = _shown_rois(rnd.items[index]) or []
        game_answer_review.prepare(request.user.pk, [r.id for r in rois if not game_scoring.is_truth(r)])
    return JsonResponse({})


@area_required(GAME_PLAY, on_denied="json")
@require_GET
def game_past_review(request, round_id, index):
    """
    The review of one of the player's own answers (its round and place in it), for Back after a reload: the same card
    the feed showed after the answer (game_answer_review). Anyone else's answer is a 404, like one that doesn't exist.
    """
    rnd = GameRound.objects.filter(id=round_id, player=request.user).first()
    card = game_answer_review.past(rnd, index) if rnd else None
    if card is None:
        return JsonResponse({"error": "No such answer."}, status=404)
    card["where"] = {"round": str(rnd.id), "index": index}   # for a Flag from its photos (#569)
    return JsonResponse({"review": card})


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def game_exit(request):
    """
    The player leaves the feed: close their current batch so their answers count, and say how the sitting went.
    A page that is closed before it could show that recap, or comes back after longer than the idle limit, sends a
    beacon instead (a form post, as navigator.sendBeacon can't set headers; "until" ends a sitting left idle): the
    batch is closed the same way and the game home shows the recap once.
    """
    if request.content_type in ("multipart/form-data", "application/x-www-form-urlencoded"):
        body = request.POST.dict()
    else:
        body = _json_body(request) or {}
    rnd = GameRound.objects.filter(id=body.get("round"), player=request.user).first() if _is_uuid(body.get("round")) else None
    if rnd is not None and rnd.finished_at is None:
        game.finish_round_later(rnd)
    # How the sitting went. "since" is when the page was opened (milliseconds since 1970); without it, the last hour.
    try:
        since = datetime.fromtimestamp(int(body["since"]) / 1000, tz=dt_timezone.utc)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        since = timezone.now() - timedelta(hours=1)
    if body.get("beacon"):
        try:
            until = int(body["until"]) / 1000
        except (KeyError, TypeError, ValueError):
            until = None
        if until is not None:
            _reset_session_mode_selection(request.user)
        request.session[LAST_SESSION] = {"since": since.timestamp(), "until": until}
        return HttpResponse(status=204)
    _reset_session_mode_selection(request.user)
    # This recap is seen on the page, so the home doesn't repeat it; an earlier sitting's, left idle, it still shows
    stored = request.session.get(LAST_SESSION)
    if not isinstance(stored, dict) or (_stamp(stored.get("since")) or since) >= since:
        request.session.pop(LAST_SESSION, None)
    request.session[RECAP_SEEN] = timezone.now().timestamp()
    return JsonResponse({"url": reverse("game_home"), "recap": game_rewards.recap(request.user, since)})


# ---------------------------------------------------------------------------
# Taxonomy pickers
# ---------------------------------------------------------------------------
@area_required((GAME_PLAY, GAME_STATISTICS, GAME_UNLOCKS), on_denied="json")
@require_GET
def game_taxa(request):
    """
    Options for one picker. ``rank`` is the list wanted; the chosen higher ranks
    narrow it. Tribe, genus, and species options also carry their parent ranks so
    picking at any rank can fill higher ranks in. Only names that belong at that
    rank are offered (see game_taxa.py).
    """
    rank = request.GET.get("rank")
    if rank not in game.RANKS:
        return JsonResponse({"error": "Unknown rank."}, status=400)
    parents = {r: (request.GET.get(r) or "").strip() for r in game.RANKS[: game.RANKS.index(rank)]}
    return JsonResponse({"options": taxa_tree.options(rank, parents)})


# ---------------------------------------------------------------------------
# Label proposals (annotation page)
# ---------------------------------------------------------------------------
def _proposal_json(entry, review):
    taxon = entry["taxon"]
    return {
        "answers": entry["answers"],
        "players": entry["players"],
        "trusted_rank": entry["trusted_rank"],
        "ranks": {
            r: (None if v is None else {
                "value": v["value"], "support": round(v["support"], 3), "votes": v["votes"],
                "trusted": v["trusted"], "trusted_votes": v["trusted_votes"],
            })
            for r, v in entry["ranks"].items()
        },
        "taxon": None if taxon is None else {
            "valid_species_id": taxon.valid_species_id, "scientific_name": taxon.scientific_name,
        },
        "review": None if review is None else {
            "decision": review.decision,
            "reviewed_by": review.reviewed_by.username if review.reviewed_by else "",
            "reviewed_at": review.reviewed_at.isoformat(),
            "answers": review.answers,
        },
    }


@area_required(ANNOTATE)
@require_GET
def game_proposals(request):
    """Game label proposals for the ROIs of one image, keyed by ROI id."""
    image_id = request.GET.get("image_asset")
    if not image_id:
        return JsonResponse({"error": "image_asset is required"}, status=400)
    try:
        roi_ids = list(Beetles.objects.filter(image_asset_id=image_id, is_deleted=False).values_list("id", flat=True))
    except Exception:
        return JsonResponse({"error": "Invalid image id"}, status=400)
    latest = {}
    for review in LabelReview.objects.filter(roi_id__in=roi_ids).select_related("reviewed_by"):
        latest.setdefault(review.roi_id, review)  # ordered newest first
    proposals = {
        str(entry["roi"].id): _proposal_json(entry, latest.get(entry["roi"].id))
        for entry in game.consensus(roi_ids=roi_ids, voters=game_levels.suggestion_voters())
    }
    reports = {}
    for r in GameReport.objects.filter(roi_id__in=roi_ids, status=GameReport.Status.OPEN).select_related("reporter"):
        reports.setdefault(str(r.roi_id), []).append({
            "reason": r.get_reason_display(), "note": r.note, "reporter": r.reporter.username,
            "created_at": r.created_at.isoformat(), "was_validated": r.was_validated,
        })
    tips = {str(roi_id): items for roi_id, items in game_tips.tips(roi_ids).items()}
    # What classifier models said, per rank with their confidence (shown under "AI suggestion")
    rois = Beetles.objects.filter(id__in=roi_ids).select_related("taxon")
    ai = {str(roi_id): items for roi_id, items in suggestions_for(rois).items()}
    # labels the game wrote into the database and a curator can take back (#427)
    applied = {
        str(roi_id): {
            "automatic": review.reviewed_by_id is None,
            "by": review.reviewed_by.username if review.reviewed_by else "",
            "at": review.reviewed_at.isoformat(),
            "name": review.taxon.scientific_name if review.taxon else " ".join(
                v for v in (review.genus, review.species) if v),
            "current": bool(review.taxon) and str(review.roi.depicts_valid_name_id or "") == review.taxon.valid_species_id,
        }
        for roi_id, review in game_applied.applied_for(roi_ids).items()
    }
    return JsonResponse({"proposals": proposals, "reports": reports, "tips": tips, "ai": ai, "applied": applied})


@area_required(ANNOTATE)
@require_POST
def game_applied_revert(request, roi_id):
    """Take back a label the game wrote onto this beetle: its earlier label comes back (game_applied.revert)."""
    roi = get_object_or_404(Beetles, id=roi_id, is_deleted=False)
    lock = ImageLock.objects.filter(image_asset_id=roi.image_asset_id).select_related("locked_by").first()
    if lock and lock.locked_by_id != request.user.id and not lock.is_expired():
        return JsonResponse({"error": f"{lock.locked_by.username} is editing this image."}, status=409)
    try:
        before = game_applied.revert(roi, request.user)
    except game_applied.RevertError as e:
        # A fixed text per reason, never the exception itself (CodeQL py/stack-trace-exposure)
        return JsonResponse({"error": game_applied.REVERT_MESSAGES.get(e.code, "This label cannot be reverted.")},
                            status=409)
    game_queue.forget()
    return JsonResponse({"depicts_valid_name_id": before["depicts_valid_name_id"]})


@area_required(ANNOTATE)
@require_POST
def game_resolve_reports(request, roi_id):
    """Close the open player reports on one ROI (see game_feedback.resolve_reports)."""
    roi = get_object_or_404(Beetles, id=roi_id)
    body = _json_body(request) or {}
    outcome = body.get("outcome")
    if outcome not in (GameReport.Status.CORRECTED, GameReport.Status.CONFIRMED):
        return JsonResponse({"error": "outcome must be corrected or confirmed"}, status=400)
    closed = game_feedback.resolve_reports(roi, outcome, request.user, str(body.get("note") or ""))
    return JsonResponse({"closed": closed})


@area_required(ANNOTATE)
@require_POST
def game_proposal_review(request, roi_id):
    """
    Accept or dismiss ("Reject" on the page) the game proposal for one ROI.

    Accepting sets the ROI's species to the proposal's species (it does not validate the
    ROI; staff still do that as usual). Both decisions are recorded in LabelReview: either way
    the proposal leaves the queue until new answers arrive (game_queue), and the game never
    writes a label onto the ROI by itself afterwards (game_trust.auto_apply_expert_labels).
    """
    roi = get_object_or_404(Beetles, id=roi_id, is_deleted=False)
    body = _json_body(request) or {}
    decision = body.get("decision")
    if decision not in ("accept", "dismiss"):
        return JsonResponse({"error": "decision must be accept or dismiss"}, status=400)

    lock = ImageLock.objects.filter(image_asset_id=roi.image_asset_id).select_related("locked_by").first()
    if lock and lock.locked_by_id != request.user.id and not lock.is_expired():
        return JsonResponse({"error": f"{lock.locked_by.username} is editing this image."}, status=409)

    entries = game.consensus(roi_ids=[roi.id], voters=game_levels.suggestion_voters())
    if not entries:
        return JsonResponse({"error": "There is no game proposal for this ROI."}, status=404)
    entry = entries[0]
    ranks = entry["ranks"]
    review = LabelReview(
        roi=roi, reviewed_by=request.user, answers=entry["answers"],
        trusted_rank=entry["trusted_rank"], taxon=entry["taxon"],
        **{r: (ranks[r]["value"] if ranks[r] else "") for r in game.RANKS},
    )
    if decision == "accept":
        if entry["taxon"] is None:
            return JsonResponse({"error": "Only species-level proposals can be accepted."}, status=400)
        roi.depicts_valid_name_id = entry["taxon"].valid_species_id
        roi.label_source = Beetles.LabelSource.EXPERT   # a curator accepted the game's consensus
        roi.label_source_detail = f"{entry['answers']} game answers, accepted by {request.user.username}"[:255]
        roi.last_updated_by = request.user
        roi._name_by_hand = True   # the curator chose it: it shows even over a Taxonomist ID (identification.py)
        roi.save()
        review.decision = LabelReview.Decision.ACCEPTED
    else:
        review.decision = LabelReview.Decision.DISMISSED
    review.save()
    game_queue.forget()   # the image list's proposal filter and sort
    return JsonResponse({
        "decision": review.decision,
        "depicts_valid_name_id": roi.depicts_valid_name_id,
    })


# ---------------------------------------------------------------------------
# Staff review
# ---------------------------------------------------------------------------
def _player_rows():
    reliability = game.player_reliability()
    labelled = {row["player_id"]: row["labelled"] for row in game.leaderboard(limit=None)}
    proven = {}
    for skill in game_trust.PlayerSkill.objects.filter(proven=True):
        proven.setdefault(skill.player_id, []).append(skill)
    ids = set(reliability) | set(labelled)
    users = get_user_model().objects.in_bulk(ids)
    rows = []
    for pid in ids:
        rel = reliability.get(pid) or {m: game.default_weight() for m in ("classify", "pair", "odd", "select", "all")}
        rows.append({
            "id": pid,
            "username": users[pid].username if pid in users else "?",
            "labelled": labelled.get(pid, 0),
            "classify": [rel["classify"][r] for r in game.RANKS],
            "pair": [rel["pair"][r] for r in game.RANKS],
            "odd": [rel["odd"][r] for r in game.RANKS],
            "proven": sorted(proven.get(pid, []), key=lambda s: (game.RANKS.index(s.rank), s.branch)),
        })
    rows.sort(key=lambda r: (-r["labelled"], r["username"]))
    return rows


def _sort_rows(request, rows, param, keys, default=""):
    """
    Sort ``rows`` by the column named in the query (``?players_sort=labelled``, a leading "-" for descending).
    ``keys`` maps column names to a function giving a row's value; rows without a value go last either way.
    Returns (rows, the sort in use).
    """
    raw = request.GET.get(param) or default
    name = raw.lstrip("-")
    if name not in keys:
        raw, name = default, default.lstrip("-")
    if not name:
        return rows, raw
    value = keys[name]
    rows = list(rows)
    present = [r for r in rows if value(r) not in (None, "")]
    missing = [r for r in rows if value(r) in (None, "")]
    present.sort(key=lambda r: (value(r).lower() if isinstance(value(r), str) else value(r)), reverse=raw.startswith("-"))
    return present + missing, raw


def _sort_queryset(request, qs, param, keys, default):
    """
    _sort_rows for a queryset: the database sorts (``keys`` maps column names to expressions), rows without a value
    last either way, with the id as a tie-break so pages never overlap. Nothing is loaded; Paginator fetches one page.
    """
    raw = request.GET.get(param) or default
    name = raw.lstrip("-")
    if name not in keys:
        raw, name = default, default.lstrip("-")
    expr = keys[name]
    order = expr.desc(nulls_last=True) if raw.startswith("-") else expr.asc(nulls_last=True)
    return qs.order_by(order, "pk"), raw


def _cell_accuracy(cell):
    return cell["accuracy"] if cell.get("n") else None


@area_required(GAME_ADMIN, on_denied="404")
def game_settings(request):
    """
    Game admin switch: the game's settings page, with "Review game labels" (open reports, players, label
    proposals), "Unlocks" (grant players unlocks), and superuser-only "Expertise metrics".
    """
    if not has_area(request.user, GAME_ADMIN):
        raise Http404("Not found")
    if request.method == "POST":   # the only form that posts here: one player's unlocks
        return _save_unlocks(request)
    context = {**_review_context(request), **_unlocks_context(request)}
    if request.user.is_superuser:
        context["expertise_metrics"] = _expertise_metrics_context(request)
    return render(request, "beetles/game_settings.html", context)


def _expertise_metrics_context(request):
    """Superuser-only cross-mode expertise thresholds, summary counts, and paginated player table."""
    data = game_trust.superuser_expertise_metrics()
    return {
        "thresholds": data["thresholds"],
        "summary": data["summary"],
        "players": Paginator(data["players"], REVIEW_PER_PAGE).get_page(request.GET.get("expertise_page")),
        "players_total": data["players_total"],
    }


@area_required(GAME_PLAY)
def game_review(request):
    """Old address of the label review: it is now a section of the Game settings page (paging and sorting kept)."""
    return redirect(_settings_url(request.GET, "review"))


def _review_context(request):
    """Game admin switch: open reports, every player's reliability and the label proposals, each paged and sortable."""
    if not has_area(request.user, GAME_ADMIN):
        raise Http404("Not found")
    only_trusted = request.GET.get("trusted") == "1"
    voters = game_levels.suggestion_voters()
    if only_trusted or request.GET.get("labels_sort"):   # only these need every proposal worked out
        entries = game.consensus(voters=voters)
    else:
        entries = game.ConsensusPages(voters)
    if only_trusted:
        entries = [e for e in entries if e["trusted_rank"]]

    def page(items, param):
        """One page of a table; each table has its own page number, so paging one keeps your place in the others."""
        return Paginator(items, REVIEW_PER_PAGE).get_page(request.GET.get(param))

    # open reports can run to thousands: sorted and paged by the database, only one page is ever loaded (r7 D2)
    reports, reports_sort = _sort_queryset(
        request, GameReport.objects.filter(status=GameReport.Status.OPEN).select_related("reporter", "roi__taxon"),
        "reports_sort", {
            "roi": F("roi_id"), "label": Lower("roi__taxon__scientific_name"), "reason": F("reason"),
            "reporter": Lower("reporter__username"), "date": F("created_at"),
        }, default="date")
    player_keys = {"player": lambda r: r["username"], "labelled": lambda r: r["labelled"], "expert": lambda r: len(r["proven"])}
    for i, rank in enumerate(game.RANKS):
        player_keys[f"id_{rank}"] = lambda r, i=i: _cell_accuracy(r["classify"][i])
        player_keys[f"sim_{rank}"] = lambda r, i=i: _cell_accuracy(r["pair"][i])
    players, players_sort = _sort_rows(request, _player_rows(), "players_sort", player_keys, default="-labelled")
    label_keys = {
        "roi": lambda e: str(e["roi"].id), "label": lambda e: e["roi"].taxon.scientific_name if e["roi"].taxon else None,
        "answers": lambda e: e["answers"],
    }
    for rank in game.RANKS:
        label_keys[rank] = lambda e, rank=rank: (e["ranks"].get(rank) or {}).get("value")
    entries, labels_sort = _sort_rows(request, entries, "labels_sort", label_keys)   # default: most answered first

    orient_prop_map = orient_game_scores.orient_proposals(include_reviewed=False, only_settled=True)
    orient_proposals_list = []
    for entry in orient_prop_map.values():
        roi_obj = entry.get("roi")
        if roi_obj is None:
            continue
        orient_proposals_list.append({
            "roi": roi_obj,
            "aspect": entry["aspect"],
            "label": entry["label"],
            "support": entry["support"],
            "answers": entry["answers"],
            "reliable_answers": entry["reliable_answers"],
            "expert_answers": entry["expert_answers"],
            "proven": entry["proven"],
        })
    orient_proposals_list.sort(key=lambda e: (-e["answers"], -e["support"], str(e["roi"].id)))
    applied = orient_applied.newest_applied()
    orient_applied_rows = [
        {
            "roi": rev.roi,
            "aspect": rev.aspect,
            "label": orient_game_rules.orientation_label(rev.aspect),
            "automatic": rev.reviewed_by_id is None,
            "by": rev.reviewed_by.username if rev.reviewed_by else "",
            "at": rev.reviewed_at,
            "answers": rev.answers,
            "support": rev.support,
            "current": (
                orient_game_rules.canonical_orientation(rev.roi.aspect)
                == orient_game_rules.canonical_orientation(rev.aspect)
            ),
        }
        for rev in applied[:APPLIED_SHOWN]
    ]

    return {
        "open_reports": page(reports, "reports_page"),
        "reports_sort": reports_sort, "players_sort": players_sort, "labels_sort": labels_sort,
        "ranks": game.RANKS,
        "players": page(players, "players_page"),
        "consensus": page(entries, "labels_page"),
        "consensus_total": len(entries),
        "orient_proposals": page(orient_proposals_list, "orient_page"),
        "orient_proposals_total": len(orient_proposals_list),
        "orient_applied_rows": orient_applied_rows, "orient_applied_total": applied.count(),
        "only_trusted": only_trusted,
        "rounds": GameRound.objects.count(),
        "answers": GameAnswer.objects.count(),
        "per_species": game_trust.per_species(),
        "children_share": game_trust.children_share(),
        "min_judged": int(game.game_setting("GAME_TRUST_MIN_JUDGED", 10)),
        "min_accuracy": game_trust.min_accuracy(),
        "siblings": int(game.game_setting("GAME_TRUST_SIBLINGS", 2)),
    }


REVIEW_PER_PAGE = 25
APPLIED_SHOWN = 50   # of the aspects the game applied, the newest


def _pct(value):
    return "" if value is None else f"{value:.3f}"


@area_required(GAME_ADMIN, on_denied="404")
def game_export(request, kind):
    if not has_area(request.user, GAME_ADMIN):
        raise Http404("Not found")
    return _game_export(request, kind)


def _game_export(request, kind):
    response = HttpResponse(content_type="text/csv")
    writer = csv.writer(response)
    if kind == "labels":
        response["Content-Disposition"] = 'attachment; filename="game_label_consensus.csv"'
        header = ["roi_id", "image_id", "current_valid_name_id", "answers", "players",
                  "trusted_rank", "proposed_valid_species_id"]
        for r in game.RANKS:
            header += [f"{r}", f"{r}_support", f"{r}_votes", f"{r}_trusted"]
        writer.writerow(header)
        for entry in game.consensus(voters=game_levels.suggestion_voters()):
            roi = entry["roi"]
            row = [roi.id, roi.image_asset_id, roi.depicts_valid_name_id or "", entry["answers"],
                   entry["players"], entry["trusted_rank"],
                   entry["taxon"].valid_species_id if entry["taxon"] else ""]
            for r in game.RANKS:
                vote = entry["ranks"][r]
                row += ([vote["value"], _pct(vote["support"]), vote["votes"], vote["trusted"]]
                        if vote else ["", "", "", ""])
            writer.writerow(row)
    elif kind == "players":
        response["Content-Disposition"] = 'attachment; filename="game_player_reliability.csv"'
        header = ["username", "labelled"]
        for mode in ("classify", "pair", "odd"):
            for r in game.RANKS:
                header += [f"{mode}_{r}_correct", f"{mode}_{r}_judged", f"{mode}_{r}_accuracy"]
        header.append("proven_skills")
        writer.writerow(header)
        for p in _player_rows():
            row = [p["username"], p["labelled"]]
            for mode in ("classify", "pair", "odd"):
                for cell in p[mode]:
                    row += [cell["ok"], cell["n"], _pct(cell["accuracy"])]
            row.append("; ".join(f"{s.rank}:{s.branch or 'all'}" for s in p["proven"]))
            writer.writerow(row)
    elif kind == "skills":
        response["Content-Disposition"] = 'attachment; filename="game_player_skills.csv"'
        writer.writerow(["username", "rank", "branch", "correct", "judged", "lower_bound", "proven", "proven_at"])
        for s in game_trust.PlayerSkill.objects.select_related("player").order_by("player__username", "rank", "branch"):
            writer.writerow([s.player.username, s.rank, s.branch, s.correct, s.judged,
                             f"{s.lower_bound:.3f}", s.proven, s.proven_at.isoformat() if s.proven_at else ""])
    else:
        raise Http404("Unknown export")
    return response
