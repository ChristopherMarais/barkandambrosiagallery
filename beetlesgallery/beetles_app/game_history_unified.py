"""
Unified History session builder, non-classic round row formatters, and multi-mode summary helpers.

Brings all 8 playable game modes onto /game/history/ while keeping classic GameRound review links intact:
- Classic 4 modes (pair, odd, select, classify): GameRound + GameAnswer + AnswerPoints
- Orientation (orient): OrientGameAnswer
- Morphology Map (morph_locate): MorphGameAnswer(format=CHECK_PHOTO)
- Morphology Picker (morph_pair): MorphGameAnswer(format=MATCH_BEETLE)
- Fact Check (source): FactGameAnswer

Under "All" games, non-classic answers within a finished GameRound sitting (started_at - 1 min through
finished_at + 2 min) merge chronologically into that sitting as one unified session card. Standalone
non-classic answers group into sittings whenever consecutive answers fall on the same local calendar day
and within 30 minutes of each other.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.core.paginator import Paginator
from django.db.models import Count, Max, Min, Q, Sum
from django.urls import reverse
from django.utils import timezone

from . import (
    fact_game_rules,
    fact_game_scores,
    game_agreement,
    game_answer_review,
    game_board,
    game_history_filters as filters,
    game_history_rounds,
    game_levels,
    morph_game_rules,
    morph_game_scores,
    orient_game_rules,
    orient_game_scores,
)
from .fact_game_models import FactGameAnswer
from .knowledge_models import KnowledgeFact
from .models import GameAnswer, GameRound
from .morph_game_models import MorphGameAnswer
from .orient_game_models import OrientGameAnswer

SITTING_GAP = timedelta(minutes=30)
MERGE_BEFORE = timedelta(minutes=1)
MERGE_AFTER = timedelta(minutes=2)

NON_CLASSIC_MODES = ("orient", "morph_locate", "morph_pair", "source")
SECTION_LABELS = dict(KnowledgeFact.Section.choices)
_FACT_UNLABELLED = (FactGameAnswer.Choice.SKIP, FactGameAnswer.Choice.NO_ACCESS)


@dataclass
class HistorySession:
    """Consistent session view model consumed by game_history.html across all 8 game modes."""

    id: object
    started_at: datetime
    finished_at: datetime
    labelled: int
    points: float
    games_label: str
    review_rows: list
    extra_rows: list
    more_rounds: int
    review_url: str | None


@dataclass
class _ExtraItem:
    mode: str
    obj: object
    answered_at: datetime
    labelled: bool
    points: float


@dataclass
class _SessionEntry:
    kind: str  # "classic" or "standalone"
    finished_at: datetime
    rnd: object = None
    extras: list = None
    items: list = None


def _capitalize_label(text):
    clean = " ".join(str(text or "").strip().split())
    return (clean[0].upper() + clean[1:]) if clean else ""


def _points_amount(value):
    earned = game_answer_review._dp(value or 0.0)
    unit = "pt" if abs(earned) == 1 else "pts"
    return earned, f"{game_answer_review._signed(earned)} {unit}"


def orient_row(ans, *, peer_votes_map=None):
    """Format one OrientGameAnswer row in the same verdict/headline/pill shape as game_history_rounds._row."""
    earned, amount = _points_amount(ans.points)
    pill = filters.game_name("orient")
    if ans.choice == orient_game_rules.SKIP:
        return {"verdict": "none", "verdict_color": "", "headline": f"Skipped · {amount}", "game": pill}
    choice_label = orient_game_rules.orientation_label(ans.choice) or _capitalize_label(ans.choice)
    expected_label = orient_game_rules.orientation_label(ans.expected) if ans.expected else ""
    overlap = orient_game_rules.angle_overlap(ans.choice, ans.expected) if ans.expected else 0.0
    if ans.expected and 0.0 < overlap < 1.0:
        if expected_label and expected_label != choice_label:
            headline = f"{choice_label} (partial · {expected_label}) · {amount}"
        else:
            headline = f"{choice_label} (partial) · {amount}"
        return {
            "verdict": "partly",
            "verdict_color": orient_game_rules.partly_verdict_color(overlap),
            "headline": headline,
            "game": pill,
        }
    if ans.correct is True:
        return {"verdict": "right", "verdict_color": game_agreement.VIBRANT_GREEN, "headline": f"{choice_label} · {amount}", "game": pill}
    if ans.correct is False:
        if expected_label and expected_label != choice_label:
            headline = f"{choice_label} (expected {expected_label}) · {amount}"
        else:
            headline = f"{choice_label} · {amount}"
        return {"verdict": "wrong", "verdict_color": game_agreement.VIBRANT_RED, "headline": headline, "game": pill}
    verdict_color = ""
    if ans.choice != orient_game_rules.UNCLEAR and getattr(ans, "beetle_id", None):
        p_agree, p_disagree = orient_game_scores.peer_agreement_for_answer(
            ans.beetle_id,
            ans.player_id,
            ans.choice,
            peer_votes_map=peer_votes_map,
            for_points=False,
        )
        verdict_color = game_agreement.gradient_color(game_agreement.agreement_score(p_agree, p_disagree))
    headline = f"{choice_label} · {amount} so far" if earned > 0 else f"{choice_label} · In review"
    return {"verdict": "none", "verdict_color": verdict_color, "headline": headline, "game": pill}


def morph_locate_row(ans, *, peer_map=None, cons_map=None):
    """Format one Morphology Map (check_photo) MorphGameAnswer row, including pin_review rounds."""
    earned, amount = _points_amount(ans.points)
    pill = filters.game_name("morph_locate")
    if ans.choice == MorphGameAnswer.Choice.SKIP:
        return {"verdict": "none", "verdict_color": "", "headline": f"Skipped · {amount}", "game": pill}
    shown = ans.shown if isinstance(ans.shown, dict) else {}
    part = _capitalize_label(shown.get("body_part_display") or ans.body_part or ans.body_region) or "Anatomy"
    is_review = shown.get("mode") == "pin_review"
    cons = (cons_map or {}).get((str(ans.beetle_id or ""), morph_game_rules.canonical_part(ans.body_part))) if cons_map else None
    radius = shown.get("radius") or morph_game_rules.pin_radius(ans.body_part, ans.body_region)

    def _pin_color(hit):
        if cons is not None and cons.settled and not cons.not_visible and cons.x is not None and cons.y is not None:
            return game_agreement.morph_pin_truth_color(ans.pin_x, ans.pin_y, cons.x, cons.y, radius, hit)
        return game_agreement.VIBRANT_GREEN if hit else game_agreement.VIBRANT_RED

    if ans.choice == MorphGameAnswer.Choice.NOT_VISIBLE:
        if ans.right is True:
            verdict, v_color = "right", game_agreement.VIBRANT_GREEN
        elif ans.right is False:
            verdict, v_color = "wrong", game_agreement.VIBRANT_RED
        else:
            verdict = "none"
            p_agree, p_disagree = morph_game_scores.peer_agreement_for_row(ans, peer_map=peer_map, for_points=False)
            v_color = game_agreement.gradient_color(game_agreement.agreement_score(p_agree, p_disagree))
        return {"verdict": verdict, "verdict_color": v_color, "headline": f"{part} not visible · {amount}", "game": pill}
    label = f"{part} pin review" if is_review else part
    if ans.right is True:
        v_color = _pin_color(True) if ans.pin_hit is True else game_agreement.VIBRANT_GREEN
        return {"verdict": "right", "verdict_color": v_color, "headline": f"{label} · {amount}", "game": pill}
    if ans.right is False:
        v_color = _pin_color(False) if ans.pin_hit is False else game_agreement.VIBRANT_RED
        return {"verdict": "wrong", "verdict_color": v_color, "headline": f"{label} · {amount}", "game": pill}
    if ans.pin_hit is True:
        return {"verdict": "right", "verdict_color": _pin_color(True), "headline": f"{label} · {amount}", "game": pill}
    if ans.pin_hit is False:
        return {"verdict": "wrong", "verdict_color": _pin_color(False), "headline": f"{label} · {amount}", "game": pill}
    p_agree, p_disagree = morph_game_scores.peer_agreement_for_row(ans, peer_map=peer_map, for_points=False)
    v_color = game_agreement.gradient_color(game_agreement.agreement_score(p_agree, p_disagree))
    open_label = f"{part} pin review" if is_review else f"{part} pin"
    headline = f"{open_label} · {amount} so far" if earned > 0 else f"{open_label} · In review"
    return {"verdict": "none", "verdict_color": v_color, "headline": headline, "game": pill}


def morph_pair_row(ans, *, peer_map=None, cons_map=None):
    """Format one Morphology Picker (match_beetle) MorphGameAnswer row."""
    earned, amount = _points_amount(ans.points)
    pill = filters.game_name("morph_pair")
    if ans.choice == MorphGameAnswer.Choice.SKIP:
        return {"verdict": "none", "verdict_color": "", "headline": f"Skipped · {amount}", "game": pill}
    shown = ans.shown if isinstance(ans.shown, dict) else {}
    part = _capitalize_label(shown.get("body_part_display") or ans.body_part or ans.body_region)
    char = str(shown.get("character_label") or "").strip()
    rec = str(shown.get("recorded_state") or "").strip()
    if part and char and char.lower() != part.lower():
        label = _capitalize_label(char) if char.lower().startswith(part.lower() + " ") else f"{part} {char}"
    else:
        label = part or _capitalize_label(char)
    if rec and label:
        label = f"{label}: {rec}"
    elif rec:
        label = _capitalize_label(rec)
    label = label or "Trait"

    target_slots, picked_slots, nv_slots, none_match, is_multi = morph_game_scores._match_row_meta(ans)
    v_color = ""
    if is_multi and target_slots:
        if none_match:
            if ans.right is True:
                v_color = game_agreement.VIBRANT_GREEN
            elif ans.right is False:
                v_color = game_agreement.VIBRANT_RED
            else:
                p_agree, p_disagree = morph_game_scores.peer_agreement_for_row(ans, peer_map=peer_map, for_points=False)
                v_color = game_agreement.gradient_color(game_agreement.agreement_score(p_agree, p_disagree))
        elif picked_slots:
            t_set = set(target_slots)
            p_set = set(picked_slots)
            nv_set = set(nv_slots)
            vis_targets = t_set - nv_set
            right_n = len(p_set & t_set)
            wrong_n = len(p_set - t_set)
            members_n = len(vis_targets | (p_set & t_set))
            v_color = game_agreement.grid_verdict_color(right_n, members_n, wrong_n)

    if ans.right is True:
        return {"verdict": "right", "verdict_color": v_color or game_agreement.VIBRANT_GREEN, "headline": f"{label} · {amount}", "game": pill}
    if ans.right is False:
        return {"verdict": "wrong", "verdict_color": v_color or game_agreement.VIBRANT_RED, "headline": f"{label} · {amount}", "game": pill}
    headline = f"{label} · {amount} so far" if earned > 0 else f"{label} · In review"
    return {"verdict": "none", "verdict_color": v_color, "headline": headline, "game": pill}


def fact_row(ans, *, fact_scores=None):
    """Format one FactGameAnswer row."""
    earned, amount = _points_amount(ans.points)
    pill = filters.game_name("source")
    if ans.choice == FactGameAnswer.Choice.SKIP:
        return {"verdict": "none", "verdict_color": "", "headline": f"Skipped · {amount}", "game": pill}
    if ans.choice == FactGameAnswer.Choice.NO_ACCESS:
        return {"verdict": "none", "verdict_color": "", "headline": f"Could not open source · {amount}", "game": pill}
    section_label = SECTION_LABELS.get(ans.section) or _capitalize_label(ans.section) or "Fact"
    topic = section_label if ans.source_shown else f"Recall ({section_label})"
    if ans.proof is True or ans.right is True:
        return {"verdict": "right", "verdict_color": game_agreement.VIBRANT_GREEN, "headline": f"{topic} · {amount}", "game": pill}
    if ans.proof is False or ans.right is False:
        return {"verdict": "wrong", "verdict_color": game_agreement.VIBRANT_RED, "headline": f"{topic} · {amount}", "game": pill}
    agr_score = (fact_scores or {}).get(ans.pk) if fact_scores is not None else None
    v_color = game_agreement.gradient_color(agr_score)
    headline = f"{topic} · {amount} so far" if earned > 0 else f"{topic} · In review"
    return {"verdict": "none", "verdict_color": v_color, "headline": headline, "game": pill}


def format_extra_row(item, *, ctx=None):
    """Format an _ExtraItem into a review_rows entry using optional batched peer context ``ctx``."""
    c = ctx or {}
    if item.mode == "orient":
        return orient_row(item.obj, peer_votes_map=c.get("orient_peers"))
    if item.mode == "morph_locate":
        return morph_locate_row(item.obj, peer_map=c.get("morph_peers"), cons_map=c.get("morph_cons"))
    if item.mode == "morph_pair":
        return morph_pair_row(item.obj, peer_map=c.get("morph_peers"), cons_map=c.get("morph_cons"))
    return fact_row(item.obj, fact_scores=c.get("fact_scores"))


def _window_filter(qs, window):
    if window:
        return qs.filter(answered_at__gte=window["start"], answered_at__lt=window["end"])
    return qs


def _fetch_extra_items(player, modes, window):
    """Fetch answered non-classic items for ``modes`` inside ``window`` as _ExtraItem objects."""
    items = []
    if "orient" in modes:
        qs = _window_filter(
            OrientGameAnswer.objects.filter(player=player, answered_at__isnull=False).exclude(choice=""),
            window,
        ).only("id", "player_id", "beetle_id", "kind", "expected", "choice", "correct", "points", "answered_at")
        for ans in qs:
            items.append(
                _ExtraItem(
                    mode="orient",
                    obj=ans,
                    answered_at=ans.answered_at,
                    labelled=ans.choice != orient_game_rules.SKIP,
                    points=float(ans.points or 0.0),
                )
            )
    want_locate = "morph_locate" in modes
    want_pair = "morph_pair" in modes
    if want_locate or want_pair:
        qs = _window_filter(
            MorphGameAnswer.objects.filter(player=player, answered_at__isnull=False).exclude(choice=""),
            window,
        )
        if want_locate and not want_pair:
            qs = qs.filter(format=MorphGameAnswer.Format.CHECK_PHOTO)
        elif want_pair and not want_locate:
            qs = qs.filter(format=MorphGameAnswer.Format.MATCH_BEETLE)
        else:
            qs = qs.filter(format__in=(MorphGameAnswer.Format.CHECK_PHOTO, MorphGameAnswer.Format.MATCH_BEETLE))
        qs = qs.only(
            "id", "player_id", "beetle_id", "format", "choice", "picked", "body_part", "body_region",
            "shown", "pin_x", "pin_y", "pin_hit", "right", "points", "answered_at",
        )
        for ans in qs:
            mode = "morph_locate" if ans.format == MorphGameAnswer.Format.CHECK_PHOTO else "morph_pair"
            items.append(
                _ExtraItem(
                    mode=mode,
                    obj=ans,
                    answered_at=ans.answered_at,
                    labelled=ans.choice != MorphGameAnswer.Choice.SKIP,
                    points=float(ans.points or 0.0),
                )
            )
    if "source" in modes:
        qs = _window_filter(
            FactGameAnswer.objects.filter(player=player, answered_at__isnull=False).exclude(choice=""),
            window,
        ).only("id", "player_id", "question", "subject", "section", "source_shown", "choice", "proof", "right", "points", "answered_at")
        for ans in qs:
            items.append(
                _ExtraItem(
                    mode="source",
                    obj=ans,
                    answered_at=ans.answered_at,
                    labelled=ans.choice not in _FACT_UNLABELLED,
                    points=float(ans.points or 0.0),
                )
            )
    return items


def _round_span(rnd):
    """Sitting [span_start, span_end] for a finished GameRound, safe for backdated test fixtures."""
    first_ans = getattr(rnd, "first_ans_at", None)
    last_ans = getattr(rnd, "last_ans_at", None)
    starts = [t for t in (first_ans, rnd.finished_at) if t is not None]
    if rnd.started_at is not None and rnd.finished_at is not None and rnd.started_at <= rnd.finished_at:
        starts.append(rnd.started_at)
    span_start = min(starts)
    span_end = max(t for t in (rnd.finished_at, last_ans) if t is not None)
    return span_start, span_end


def _group_standalone(items):
    """Group non-classic items into sittings (same local calendar day, consecutive gap <= 30 min)."""
    if not items:
        return []
    ordered = sorted(items, key=lambda it: (it.answered_at, it.mode, it.obj.pk))
    groups = []
    current = [ordered[0]]
    prev = ordered[0]
    prev_day = timezone.localdate(prev.answered_at)
    for it in ordered[1:]:
        cur_day = timezone.localdate(it.answered_at)
        if cur_day == prev_day and (it.answered_at - prev.answered_at) <= SITTING_GAP:
            current.append(it)
        else:
            groups.append(current)
            current = [it]
        prev = it
        prev_day = cur_day
    groups.append(current)
    # Only keep sittings with at least one labelled (non-skipped / non-no_access) answer
    return [g for g in groups if any(it.labelled for it in g)]


def _games_label_for(modes_present, game_key):
    if game_key:
        return filters.game_name(game_key)
    if len(modes_present) == 1:
        return filters.game_name(next(iter(modes_present)))
    return f"{len(modes_present)} game types"


def _review_url_for(rnd_id, game_key):
    base = reverse("game_round_review", args=[rnd_id])
    return f"{base}?game={game_key}" if game_key else base


def sitting_review_url(mode, anchor_id, game_key=""):
    """Full visual review URL for a standalone non-classic sitting."""
    base = reverse("game_sitting_review", args=[mode, anchor_id])
    return f"{base}?game={game_key}" if game_key else base


def _merge_extras_into_rounds(classic_rounds, extra_items):
    """
    Assign each non-classic _ExtraItem to the best overlapping finished GameRound sitting
    (within [span_start - MERGE_BEFORE, span_end + MERGE_AFTER]), returning
    ``(merged_by_round_id, standalone_items)``.
    """
    spans = [(rnd, *_round_span(rnd)) for rnd in classic_rounds]
    merged_extras = {rnd.id: [] for rnd in classic_rounds}
    standalone = []
    for item in extra_items:
        ts = item.answered_at
        candidates = [
            (rnd, start, end)
            for rnd, start, end in spans
            if (start - MERGE_BEFORE) <= ts <= (end + MERGE_AFTER)
        ]
        if candidates:
            best_rnd, _, _ = min(
                candidates,
                key=lambda c: (
                    0 if c[1] <= ts <= c[2] else 1,
                    abs((ts - c[0].finished_at).total_seconds()),
                ),
            )
            merged_extras[best_rnd.id].append(item)
        else:
            standalone.append(item)
    return merged_extras, standalone


def merged_extras_for_round(rnd):
    """
    Return the chronological list of non-classic _ExtraItem rows that belong to ``rnd``'s
    Mixed sitting under the exact same merge rule used by /game/history/.
    """
    if rnd is None or rnd.finished_at is None:
        return []
    agg = rnd.answers.filter(skipped=False).aggregate(
        first_ans_at=Min("answered_at"),
        last_ans_at=Max("answered_at"),
    )
    rnd.first_ans_at = agg["first_ans_at"]
    rnd.last_ans_at = agg["last_ans_at"]
    span_start, span_end = _round_span(rnd)
    search_window = {
        "start": span_start - MERGE_BEFORE,
        "end": span_end + MERGE_AFTER + timedelta(microseconds=1),
    }
    extra_items = _fetch_extra_items(rnd.player, NON_CLASSIC_MODES, search_window)
    if not extra_items:
        return []
    # Include any nearby finished classic rounds of the same player so an extra item is never claimed twice
    nearby_window = {
        "start": span_start - timedelta(hours=1),
        "end": span_end + timedelta(hours=1),
    }
    nearby_rounds = list(_classic_rounds_qs(rnd.player, "", nearby_window))
    if not any(r.id == rnd.id for r in nearby_rounds):
        nearby_rounds.append(rnd)
    merged_map, _ = _merge_extras_into_rounds(nearby_rounds, extra_items)
    mine = merged_map.get(rnd.id, [])
    mine.sort(key=lambda it: (it.answered_at, it.mode, it.obj.pk))
    return mine


def _anchor_extra_item(player, mode, anchor_id):
    """Fetch the anchor non-classic row strictly owned by ``player``, or None."""
    if mode == "orient":
        return (
            OrientGameAnswer.objects.filter(pk=anchor_id, player=player, answered_at__isnull=False)
            .exclude(choice="")
            .only("id", "answered_at", "choice")
            .first()
        )
    if mode in ("morph_locate", "morph_pair"):
        fmt = MorphGameAnswer.Format.CHECK_PHOTO if mode == "morph_locate" else MorphGameAnswer.Format.MATCH_BEETLE
        return (
            MorphGameAnswer.objects.filter(pk=anchor_id, player=player, format=fmt, answered_at__isnull=False)
            .exclude(choice="")
            .only("id", "format", "answered_at", "choice")
            .first()
        )
    if mode == "source":
        return (
            FactGameAnswer.objects.filter(pk=anchor_id, player=player, answered_at__isnull=False)
            .exclude(choice="")
            .only("id", "answered_at", "choice")
            .first()
        )
    return None


def standalone_sitting_items(player, mode, anchor_id, only=""):
    """
    Reconstruct the exact standalone non-classic sitting containing ``(mode, anchor_id)`` for ``player``.
    Returns ``{"items": [...], "finished_at": dt, "modes_present": set, "all_modes": set}`` or None if not found.
    """
    if mode not in NON_CLASSIC_MODES:
        return None
    anchor = _anchor_extra_item(player, mode, anchor_id)
    if anchor is None or anchor.answered_at is None:
        return None

    anchor_day = timezone.localdate(anchor.answered_at)
    day_window = {
        "start": filters._midnight(anchor_day),
        "end": filters._midnight(anchor_day + timedelta(days=1)),
    }

    if only in NON_CLASSIC_MODES and only == mode:
        extra_items = _fetch_extra_items(player, (only,), day_window)
        groups = _group_standalone(extra_items)
        chosen = next((g for g in groups if any(it.mode == mode and it.obj.pk == anchor.pk for it in g)), None)
        if chosen is None:
            # Anchor may be a skipped/no-access row in an otherwise ungrouped day; include it directly
            anchor_it = next((it for it in extra_items if it.mode == mode and it.obj.pk == anchor.pk), None)
            if anchor_it is None:
                return None
            chosen = [anchor_it]
        all_modes = {it.mode for it in chosen if it.labelled} or {mode}
        return {
            "items": chosen,
            "started_at": chosen[0].answered_at,
            "finished_at": chosen[-1].answered_at,
            "modes_present": all_modes,
            "all_modes": all_modes,
        }

    # Unfiltered (or filtered to a different non-classic mode): reconstruct the day's standalone sitting
    all_extras = _fetch_extra_items(player, NON_CLASSIC_MODES, day_window)
    classic_rounds = list(_classic_rounds_qs(player, "", day_window))
    _, standalone = _merge_extras_into_rounds(classic_rounds, all_extras)
    groups = _group_standalone(standalone)
    chosen = next((g for g in groups if any(it.mode == mode and it.obj.pk == anchor.pk for it in g)), None)
    if chosen is None:
        # Fallback if anchor was adjacent to a classic round (e.g. player opened "Show all" from a mode-filtered link)
        all_groups = _group_standalone(all_extras)
        chosen = next((g for g in all_groups if any(it.mode == mode and it.obj.pk == anchor.pk for it in g)), None)
    if chosen is None:
        anchor_it = next((it for it in all_extras if it.mode == mode and it.obj.pk == anchor.pk), None)
        if anchor_it is None:
            return None
        chosen = [anchor_it]

    all_modes = {it.mode for it in chosen if it.labelled} or {it.mode for it in chosen}
    if only in NON_CLASSIC_MODES:
        filtered = [it for it in chosen if it.mode == only]
        items = filtered
        modes_present = {only}
    else:
        items = chosen
        modes_present = all_modes
    started_at = items[0].answered_at if items else chosen[0].answered_at
    finished_at = items[-1].answered_at if items else chosen[-1].answered_at
    return {
        "items": items,
        "started_at": started_at,
        "finished_at": finished_at,
        "modes_present": modes_present,
        "all_modes": all_modes,
    }


def _classic_rounds_qs(player, game_key, window):
    kept = filters.answers_q(game_key, window, prefix="answers__")
    in_window = filters.answers_q("", window, prefix="answers__")
    scored = filters.answers_q(game_key, window, prefix="answers__", labelled=False)
    return (
        GameRound.objects.filter(player=player, finished_at__isnull=False)
        .annotate(
            labelled=Count("answers", filter=kept, distinct=True),
            **{f"n_{g}": Count("answers", filter=in_window & Q(answers__mode=g), distinct=True) for g in game_levels.GAMES},
            points=Sum("answers__points__points", filter=scored),
            first_ans_at=Min("answers__answered_at", filter=kept),
            last_ans_at=Max("answers__answered_at", filter=kept),
        )
        .filter(labelled__gt=0)
        .order_by("-finished_at")
    )


def _batch_extra_context(entries):
    """Batch-load peer agreement and consensus maps for all non-classic rows on the current History page."""
    orient_bids = set()
    morph_rows = []
    morph_pairs = set()
    fact_rows = []
    for entry in entries:
        items = (entry.extras or []) if entry.kind == "classic" else (entry.items or [])
        for it in items:
            if it.mode == "orient":
                ans = it.obj
                if ans.correct is None and ans.choice not in (orient_game_rules.SKIP, orient_game_rules.UNCLEAR) and getattr(ans, "beetle_id", None):
                    orient_bids.add(ans.beetle_id)
            elif it.mode in ("morph_locate", "morph_pair"):
                ans = it.obj
                morph_rows.append(ans)
                part = morph_game_rules.canonical_part(ans.body_part)
                if it.mode == "morph_locate" and ans.right is None and ans.pin_hit is None and ans.beetle_id and part:
                    morph_pairs.add((str(ans.beetle_id), part))
                elif it.mode == "morph_pair" and ans.right is None and part:
                    shown = ans.shown if isinstance(ans.shown, dict) else {}
                    for sl in shown.get("slots") or ():
                        if isinstance(sl, dict) and sl.get("beetle_id"):
                            morph_pairs.add((str(sl["beetle_id"]), part))
            elif it.mode == "source":
                ans = it.obj
                if ans.source_shown and ans.proof is None and ans.right is None:
                    fact_rows.append(ans)
    return {
        "orient_peers": orient_game_scores.peer_votes_by_roi(orient_bids) if orient_bids else {},
        "morph_peers": morph_game_scores.peer_annotations_for_parts(morph_pairs) if morph_pairs else {},
        "morph_cons": morph_game_scores._consensus_map_for_rows(morph_rows) if morph_rows else {},
        "fact_scores": fact_game_scores.peer_agreement_scores_for_rows(fact_rows) if fact_rows else {},
    }


def _hydrate_page(page, game_key, window, rounds_shown=None):
    """Turn the current page's _SessionEntry items into HistorySession objects (1 query for classic answers)."""
    entries = list(page.object_list)
    extra_ctx = _batch_extra_context(entries)
    classic_ids = [e.rnd.id for e in entries if e.kind == "classic"]
    answers_by_round = {}
    if classic_ids:
        ans_qs = (
            GameAnswer.objects.filter(round_id__in=classic_ids)
            .filter(filters.answers_q(game_key, window))
            .select_related("points")
            .order_by("round_id", "index")
        )
        for ans in ans_qs:
            answers_by_round.setdefault(ans.round_id, []).append(ans)

    limit = game_history_rounds.ROUNDS_SHOWN if rounds_shown is None else rounds_shown
    sessions = []
    for entry in entries:
        if entry.kind == "classic":
            rnd = entry.rnd
            extras = entry.extras or []
            classic_answers = answers_by_round.get(rnd.id, [])
            span_start, _ = _round_span(rnd)
            if not extras:
                rows = [game_history_rounds._row(a) for a in classic_answers]
                shown_rows = rows[:limit]
                extra_rows = []
                labelled = rnd.labelled
                points = rnd.points if rnd.points is not None else 0.0
                more_rounds = max(0, labelled - len(shown_rows))
                modes_present = {g for g in game_levels.GAMES if getattr(rnd, f"n_{g}", 0)}
                started_at = span_start
                finished_at = rnd.finished_at
            else:
                timeline = [
                    (a.answered_at, 0, a.index, game_history_rounds._row(a))
                    for a in classic_answers
                ]
                timeline.extend(
                    (it.answered_at, 1, it.obj.pk, format_extra_row(it, ctx=extra_ctx))
                    for it in extras
                )
                timeline.sort(key=lambda t: (t[0], t[1], t[2]))
                rows = [t[3] for t in timeline]
                shown_rows = rows[:limit]
                extra_rows = rows[limit:]
                labelled = rnd.labelled + sum(1 for it in extras if it.labelled)
                points = float(rnd.points or 0.0) + sum(it.points for it in extras)
                more_rounds = len(extra_rows)
                modes_present = {g for g in game_levels.GAMES if getattr(rnd, f"n_{g}", 0)} | {
                    it.mode for it in extras if it.labelled
                }
                started_at = min([span_start, *(it.answered_at for it in extras)])
                finished_at = max([rnd.finished_at, *(it.answered_at for it in extras)])
            sessions.append(
                HistorySession(
                    id=rnd.id,
                    started_at=started_at,
                    finished_at=finished_at,
                    labelled=labelled,
                    points=points,
                    games_label=_games_label_for(modes_present, game_key),
                    review_rows=shown_rows,
                    extra_rows=extra_rows,
                    more_rounds=more_rounds,
                    review_url=_review_url_for(rnd.id, game_key),
                )
            )
        else:
            grp = entry.items
            rows = [format_extra_row(it, ctx=extra_ctx) for it in grp]
            shown_rows = rows[:limit]
            extra_rows = rows[limit:]
            labelled = sum(1 for it in grp if it.labelled)
            points = sum(it.points for it in grp)
            modes_present = {it.mode for it in grp if it.labelled}
            first_it = grp[0]
            sessions.append(
                HistorySession(
                    id=f"{first_it.mode}-{first_it.obj.pk}",
                    started_at=first_it.answered_at,
                    finished_at=entry.finished_at,
                    labelled=labelled,
                    points=points,
                    games_label=_games_label_for(modes_present, game_key),
                    review_rows=shown_rows,
                    extra_rows=extra_rows,
                    more_rounds=len(extra_rows),
                    review_url=sitting_review_url(first_it.mode, first_it.obj.pk, game_key),
                )
            )
    page.object_list = sessions
    return page


def build_sessions_page(player, game_key, window, page_number, per_page=20, rounds_shown=None):
    """Build and paginate the chronological session list for ``game_key`` and ``window``."""
    if filters.is_classic(game_key):
        rounds_qs = _classic_rounds_qs(player, game_key, window)
        page = Paginator(rounds_qs, per_page).get_page(page_number)
        page.object_list = [_SessionEntry(kind="classic", finished_at=r.finished_at, rnd=r, extras=[]) for r in page.object_list]
        return _hydrate_page(page, game_key, window, rounds_shown=rounds_shown)

    if game_key:
        extra_items = _fetch_extra_items(player, (game_key,), window)
        groups = _group_standalone(extra_items)
        entries = [
            _SessionEntry(kind="standalone", finished_at=g[-1].answered_at, items=g)
            for g in groups
        ]
        entries.sort(key=lambda e: (e.finished_at, e.items[-1].obj.pk), reverse=True)
        page = Paginator(entries, per_page).get_page(page_number)
        return _hydrate_page(page, game_key, window, rounds_shown=rounds_shown)

    # All 8 game modes: merge non-classic answers into overlapping finished GameRounds, group the rest
    classic_rounds = list(_classic_rounds_qs(player, "", window))
    extra_items = _fetch_extra_items(player, NON_CLASSIC_MODES, window)
    merged_extras, standalone = _merge_extras_into_rounds(classic_rounds, extra_items)

    entries = []
    for rnd in classic_rounds:
        extras = merged_extras[rnd.id]
        fin = max([rnd.finished_at, *(it.answered_at for it in extras)]) if extras else rnd.finished_at
        entries.append(_SessionEntry(kind="classic", finished_at=fin, rnd=rnd, extras=extras))
    for grp in _group_standalone(standalone):
        entries.append(_SessionEntry(kind="standalone", finished_at=grp[-1].answered_at, items=grp))
    entries.sort(key=lambda e: e.finished_at, reverse=True)

    page = Paginator(entries, per_page).get_page(page_number)
    return _hydrate_page(page, "", window, rounds_shown=rounds_shown)


def _extra_mode_all_time_stats(player, game_key):
    """All-time accuracy and points dict for one of the 4 non-classic modes (for summary['game'])."""
    if game_key == "orient":
        agg = OrientGameAnswer.objects.filter(
            player=player,
            choice__in=orient_game_rules.JUDGED,
            answered_at__isnull=False,
        ).aggregate(
            checks=Count("id", filter=Q(kind=OrientGameAnswer.Kind.CHECK, correct__isnull=False)),
            checks_right=Count("id", filter=Q(kind=OrientGameAnswer.Kind.CHECK, correct=True)),
            points=Sum("points"),
        )
        checks = agg["checks"] or 0
        right = agg["checks_right"] or 0
        return {
            "correct": right,
            "judged": checks,
            "accuracy": (right / checks) if checks else None,
            "points": round(agg["points"] or 0.0),
        }
    if game_key in ("morph_locate", "morph_pair"):
        fmt = MorphGameAnswer.Format.CHECK_PHOTO if game_key == "morph_locate" else MorphGameAnswer.Format.MATCH_BEETLE
        agg = MorphGameAnswer.objects.filter(
            player=player,
            format=fmt,
            choice__in=morph_game_rules.JUDGED,
            answered_at__isnull=False,
        ).aggregate(
            checks=Count("id", filter=Q(right__isnull=False)),
            checks_right=Count("id", filter=Q(right=True)),
            points=Sum("points"),
        )
        checks = agg["checks"] or 0
        right = agg["checks_right"] or 0
        return {
            "correct": right,
            "judged": checks,
            "accuracy": (right / checks) if checks else None,
            "points": round(agg["points"] or 0.0),
        }
    if game_key == "source":
        agg = FactGameAnswer.objects.filter(
            player=player,
            choice__in=fact_game_rules.JUDGED,
            answered_at__isnull=False,
        ).aggregate(
            checks=Count("id", filter=Q(proof__isnull=False)),
            checks_right=Count("id", filter=Q(proof=True)),
            recall=Count("id", filter=Q(source_shown=False, right__isnull=False)),
            recall_right=Count("id", filter=Q(source_shown=False, right=True)),
            points=Sum("points"),
        )
        checks = agg["checks"] or 0
        right = agg["checks_right"] or 0
        if checks:
            accuracy = right / checks
            judged, correct = checks, right
        elif agg["recall"]:
            judged, correct = agg["recall"], agg["recall_right"] or 0
            accuracy = correct / judged
        else:
            judged, correct, accuracy = 0, 0, None
        return {
            "correct": correct,
            "judged": judged,
            "accuracy": accuracy,
            "points": round(agg["points"] or 0.0),
        }
    return None


def _slice_counts_for_extra(player, game_key, window):
    """(labelled_count, points_sum) inside ``window`` for one non-classic mode."""
    if game_key == "orient":
        agg = _window_filter(
            OrientGameAnswer.objects.filter(player=player, answered_at__isnull=False).exclude(choice=""),
            window,
        ).aggregate(
            beetles=Count("id", filter=~Q(choice=orient_game_rules.SKIP)),
            points=Sum("points"),
        )
        return agg["beetles"] or 0, float(agg["points"] or 0.0)
    if game_key in ("morph_locate", "morph_pair"):
        fmt = MorphGameAnswer.Format.CHECK_PHOTO if game_key == "morph_locate" else MorphGameAnswer.Format.MATCH_BEETLE
        agg = _window_filter(
            MorphGameAnswer.objects.filter(player=player, format=fmt, answered_at__isnull=False).exclude(choice=""),
            window,
        ).aggregate(
            beetles=Count("id", filter=~Q(choice=MorphGameAnswer.Choice.SKIP)),
            points=Sum("points"),
        )
        return agg["beetles"] or 0, float(agg["points"] or 0.0)
    if game_key == "source":
        agg = _window_filter(
            FactGameAnswer.objects.filter(player=player, answered_at__isnull=False).exclude(choice=""),
            window,
        ).aggregate(
            beetles=Count("id", filter=~Q(choice__in=_FACT_UNLABELLED)),
            points=Sum("points"),
        )
        return agg["beetles"] or 0, float(agg["points"] or 0.0)
    return 0, 0.0


def build_summary(player, game_key, window):
    """
    Summary dict for the History sidebar: None when viewing All + All time; otherwise
    {"beetles", "points", optional "game": {"accuracy", "points", "correct", "judged"}}.
    """
    if not game_key and not window:
        return None
    if filters.is_classic(game_key):
        agg = GameAnswer.objects.filter(
            filters.answers_q(game_key, window, labelled=False),
            player=player,
            round__finished_at__isnull=False,
        ).aggregate(beetles=Count("id", filter=Q(skipped=False)), points=Sum("points__points"))
        summary = {"beetles": agg["beetles"] or 0, "points": agg["points"]}
        summary["game"] = game_board.mode_stats([player.id])[player.id][game_key]
        return summary
    if game_key:
        beetles, pts = _slice_counts_for_extra(player, game_key, window)
        return {
            "beetles": beetles,
            "points": pts,
            "game": _extra_mode_all_time_stats(player, game_key),
        }
    # All 8 modes inside a time window (Today, This month, This year, specific date, legacy streak)
    classic = GameAnswer.objects.filter(
        filters.answers_q("", window, labelled=False),
        player=player,
        round__finished_at__isnull=False,
    ).aggregate(beetles=Count("id", filter=Q(skipped=False)), points=Sum("points__points"))
    total_beetles = classic["beetles"] or 0
    total_points = float(classic["points"] or 0.0)
    for extra_key in ("orient", "morph_locate", "morph_pair", "source"):
        n, pts = _slice_counts_for_extra(player, extra_key, window)
        total_beetles += n
        total_points += pts
    return {"beetles": total_beetles, "points": total_points}
