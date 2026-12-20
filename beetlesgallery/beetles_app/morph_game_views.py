"""
Views and JSON/export endpoints for the Morphology game (docs/morph_game.md):
- /game/morphology/                     Main Morphology page (honors ?submode=locate|match|pair)
- /game/morphology/locate/              Dedicated Morphology Map page (check_photo)
- /game/morphology/pair/                Dedicated Morphology Picker page (match_beetle)
- /game/morphology/next/                POST: next question card HTML
- /game/morphology/answer/              POST: submit answer + pin, return result card + updated stats + events
- /game/morphology/flag/                POST: post-answer flag on the underlying KG morphology fact
- /game/morphology/report-image/        POST: report a bad photo/box/label via GameReport (GAME_FLAG)
- /game/morphology/crop/<row>/<slot>/<size>/  GET: private specimen crop (verifies row.player == request.user)
- /game/morphology/export.csv           GET: streaming CSV export of settled alignments (TAXONOMY_DOWNLOAD)
- /game/morphology/export.json          GET: JSON export of settled alignments (TAXONOMY_DOWNLOAD)
"""
import csv
import json
import logging

from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import (
    fact_game,
    game,
    game_agreement,
    game_answer_review,
    game_crops,
    game_feedback,
    game_levels,
    game_rewards,
    game_scale,
    game_views,
    morph_game,
)
from . import morph_game_rules as rules
from . import morph_game_scores as morph_scores
from .areas import GAME_FLAG, GAME_HISTORY, GAME_PLAY, TAXONOMY_DOWNLOAD, area_required, has_area
from .knowledge_people import Refused
from .knowledge_sheet import cell
from .models import Beetles, GamePreference, Taxon
from .morph_game_models import MorphGameAnswer, MorphPartConsensus

logger = logging.getLogger(__name__)

SUBMODE_KEY = "morph_game_submode"
REGION_KEY = "morph_game_region"
GROUP_KEY = "morph_game_group"
GONE = "That specimen question is no longer active. Here is another."

_BODY_GROUP_LABELS = dict(rules.BODY_GROUPS)
_MAP_BODY_GROUP_LABELS = dict(rules.MAP_BODY_GROUPS)

# Explicit allowlist of safe, static user-actionable Refused validation messages (never reflects raw exceptions)
_SAFE_REFUSED_MESSAGES = frozenset({
    "Please pick an answer.",
    "Please tap/click on the beetle photo to mark the body part first.",
    "Please pick one of the numbered locations on the photo.",
    "Please pick 1 or 2 of the numbered locations on the photo.",
    "Please pick at most 2 locations.",
    "Invalid pin coordinates.",
    "Pin coordinates must be finite numbers.",
    "Pin coordinates are out of range.",
    "Please pick one of the trait options.",
    "Please mark the body part, or pick Not visible or Skip.",
    "Please pick Yes, No, Not visible, or Skip.",
    "Please choose one of the beetle photos.",
    "Please select matching beetles or choose None of the visible beetles match.",
    "Unsupported question format.",
    "Please answer first.",
    "There is no fact to flag here.",
    "Your flags are not sent just now. You can still question the fact in the Taxonomy browser.",
})


_SAFE_FLAG_ERRORS = {
    "Please answer first.": "Please answer first.",
    "There is no fact to flag here.": "There is no fact to flag here.",
    "Your flags are not sent just now. You can still question the fact in the Taxonomy browser.": (
        "Your flags are not sent just now. You can still question the fact in the Taxonomy browser."
    ),
    "Please say why you are flagging this fact.": "Please say why you are flagging this fact.",
    "Please explain it in a note.": "Please explain it in a note.",
    "Please pick a reason to flag this fact.": "Please pick a reason to flag this fact.",
    "The comment is empty.": "The comment is empty.",
    "That is a lot of comments in one hour. Please try again later.": "That is a lot of comments in one hour. Please try again later.",
    "This fact is no longer shown.": "This fact is no longer shown.",
    "This fact is not open for votes and comments.": "This fact is not open for votes and comments.",
}


def _safe_flag_error(exc):
    raw = str(exc)
    if raw in _SAFE_FLAG_ERRORS:
        return _SAFE_FLAG_ERRORS[raw]
    if raw.startswith("Please keep it under"):
        return "Please keep your comment shorter."
    return "Unable to submit flag."


def _safe_refused_message(exc, fallback="Request could not be processed."):
    return fallback


def _morph_pair_locked(info):
    """Whether Morphology Picker is gated behind its level perk (Level 3; Morphology Map is open from Level 1)."""
    morph_perk = getattr(game_levels, "MORPH_PAIR", getattr(game_levels, "MORPHOLOGY", None))
    return bool(morph_perk and morph_perk not in info["perks"])


def _morph_locked(info):
    """Backward-compatible alias for Morphology Picker gating."""
    return _morph_pair_locked(info)


def _row_is_locked_pair(user, raw_id, info):
    """True when ``raw_id`` refers to a MATCH_BEETLE row belonging to ``user`` while Morphology Picker is locked."""
    if not _morph_pair_locked(info):
        return False
    clean_id = str(raw_id or "").strip()
    if not clean_id.isdigit() or len(clean_id) > 15:
        return False
    return MorphGameAnswer.objects.filter(
        pk=int(clean_id),
        player=user,
        format=MorphGameAnswer.Format.MATCH_BEETLE,
    ).exists()


def _progress_payload(prog):
    streak = int(prog.get("streak") or 0)
    level = int(prog.get("level") or 1)
    level_progress = float(prog.get("level_progress") or 0.0)
    return {
        "today": int(prog.get("today") or 0),
        "goal": int(prog.get("goal") or 0),
        "goal_met": bool(prog.get("goal_met")),
        "streak": streak,
        "streak_step": game_scale.streak_step(streak),
        "level": level,
        "level_name": prog.get("level_name") or "",
        "level_icon": game_levels.level_icon(level),
        "level_progress": round(level_progress, 3),
        "level_pct": round(level_progress * 100),
        "score": prog.get("score") if prog.get("score") is not None else 0,
        "next_at": prog.get("next_at"),
    }


def _orient_nav_context():
    """Defensively resolve Orientation mode bar URL/availability (auto-activates when Orientation merges)."""
    try:
        candidate = reverse("orient_game")
    except NoReverseMatch:
        return "", False
    if not candidate:
        return "", False
    try:
        from . import orient_game
        orient_on = bool(orient_game.available())
    except Exception:
        orient_on = True
    return (candidate if orient_on else ""), orient_on


def _allowed_group(raw, info):
    """Validate ``rank:value`` against unlocked FOCUS_PERK ranks; return canonical string or ''."""
    if not raw or ":" not in raw:
        return ""
    rank, _, value = raw.partition(":")
    rank = rank.strip().lower()
    value = value.strip()
    if rank not in game_levels.FOCUS_PERK or not value:
        return ""
    if game_levels.FOCUS_PERK[rank] not in info["perks"]:
        return ""
    canonical = (
        Taxon.objects.filter(game.COMPLETE_TAXON, **{f"{rank}__iexact": value})
        .values_list(rank, flat=True)
        .first()
    )
    return f"{rank}:{canonical}" if canonical else ""


def _sync_group_preference(user, raw, info):
    """Sync a Morphology taxon focus change with GamePreference strictly when that rank is unlocked."""
    if not raw:
        GamePreference.objects.filter(player=user).update(focus_rank="", focus_value="")
        return ""
    clean = _allowed_group(raw, info)
    if not clean:
        return ""
    rank, _, canonical = clean.partition(":")
    GamePreference.objects.update_or_create(
        player=user,
        defaults={"focus_rank": rank, "focus_value": canonical},
    )
    return clean


def _active_submode(submode):
    """Map internal canonical submode ('locate' / 'match' / '') to public active_submode ('locate' / 'pair' / '')."""
    if submode == "locate":
        return "locate"
    if submode == "match":
        return "pair"
    return ""


def _page_title(submode):
    """Display title for the active Morphology mode."""
    if submode == "locate":
        return rules.MODE_LABELS[rules.CHECK_PHOTO]
    if submode == "match":
        return rules.MODE_LABELS[rules.MATCH_BEETLE]
    return "Morphology"


def _filters(request, info=None, forced_submode=None):
    """Resolve (submode, region, group) from forced route, POST/GET overrides, session, and shared GamePreference."""
    if info is None:
        info = game_levels.for_player(request.user)

    if forced_submode is not None:
        submode = rules.canonical_submode(forced_submode)
        if request.session.get(SUBMODE_KEY) != submode:
            request.session[SUBMODE_KEY] = submode
    elif "submode" in request.POST:
        submode = rules.canonical_submode(request.POST["submode"])
        request.session[SUBMODE_KEY] = submode
    elif "submode" in request.GET:
        submode = rules.canonical_submode(request.GET["submode"])
        request.session[SUBMODE_KEY] = submode
    else:
        submode = rules.canonical_submode(request.session.get(SUBMODE_KEY, ""))

    valid_regions = _MAP_BODY_GROUP_LABELS if submode == "locate" else _BODY_GROUP_LABELS
    if "region" in request.POST:
        raw_reg = request.POST["region"].strip().lower()
        request.session[REGION_KEY] = raw_reg if raw_reg in valid_regions else ""
    elif request.session.get(REGION_KEY, "") not in valid_regions:
        request.session[REGION_KEY] = ""
    if "group" in request.POST:
        raw_grp = _sync_group_preference(request.user, request.POST["group"].strip()[:120], info)
        request.session[GROUP_KEY] = raw_grp
        return submode, request.session.get(REGION_KEY, ""), raw_grp

    saved = fact_game.player_focus_group(request.user, info=info)
    if saved:
        clean_saved = _allowed_group(saved, info)
        request.session[GROUP_KEY] = clean_saved
        return submode, request.session.get(REGION_KEY, ""), clean_saved

    # No active GamePreference focus: clear any stale or locked session group
    if request.session.get(GROUP_KEY):
        request.session[GROUP_KEY] = ""
    return submode, request.session.get(REGION_KEY, ""), ""


def _focus_label(region, group):
    parts = []
    if region and region in _BODY_GROUP_LABELS:
        parts.append(_BODY_GROUP_LABELS[region])
    if group and ":" in group:
        parts.append(group.partition(":")[2])
    return " · ".join(parts) if parts else "Focus"


def _stats_html(request):
    return render_to_string("beetles/includes/morph_game_stats.html", morph_game.player_stats(request.user), request)


def _question_html(request, note="", info=None, submode=None, region=None, group=None, locked_submode=False):
    if info is None:
        info = game_levels.for_player(request.user)
    if submode is None or region is None or group is None:
        submode, region, group = _filters(request, info=info)
    row = morph_game.next_question(request.user, submode=submode, region=region, group=group, info=info)
    is_locked = bool(locked_submode or request.POST.get("locked_submode"))
    has_filter = bool(region or group or (submode and not is_locked))
    context = {
        "q": morph_game.question(row, info=info) if row is not None else None,
        "note": note,
        "has_filter": has_filter,
    }
    return render_to_string("beetles/includes/morph_game_question.html", context, request), _focus_label(region, group)


def _result_html(request, row, info=None):
    return render_to_string("beetles/includes/morph_game_result.html", morph_game.look(row, info=info), request)


def _row_beetle_id(row, slot):
    """Resolve the Beetles UUID string for ``slot`` on ``row`` strictly server-side, or None if invalid."""
    shown = row.shown or {}
    if row.format == MorphGameAnswer.Format.CHECK_PHOTO:
        if slot != 0:
            return None
        return row.beetle_id or shown.get("beetle_id") or None
    if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
        entries = shown.get("slots") or shown.get("tiles") or []
        if not (0 <= slot < len(entries)):
            return None
        entry = entries[slot]
        return entry.get("beetle_id") if isinstance(entry, dict) else None
    return None


def _serve_crop(roi, size):
    size = game_crops.size_name(size)
    if size is None:
        raise Http404("Unknown size.")
    if roi is None or roi.is_deleted or not roi.has_bbox():
        raise Http404("Unknown beetle.")
    path = game_crops.ensure(roi, size)
    if path is None:
        raise Http404("No crop.")
    response = FileResponse(open(path, "rb"), content_type=game_crops.file_format()[2])
    response["Cache-Control"] = "private, max-age=31536000, immutable"
    return response


def _render_page(request, *, forced_submode=None):
    """Shared renderer for /game/morphology/, /game/morphology/locate/, and /game/morphology/pair/."""
    info = game_levels.for_player(request.user)
    pair_locked = _morph_pair_locked(info)
    if forced_submode is not None and rules.canonical_submode(forced_submode) == "match" and pair_locked:
        return redirect("game_unlocks")
    submode, region, group = _filters(request, info=info, forced_submode=forced_submode)
    if submode == "match" and pair_locked:
        return redirect("game_unlocks")
    if pair_locked and submode == "":
        submode = "locate"
    active_submode = _active_submode(submode)
    is_available = morph_game.available(submode="locate") if submode == "locate" else morph_game.available()
    active_rank, _, active_value = group.partition(":") if group else ("", "", "")
    available_games = set(game_levels.games(info["perks"]))
    choose_game = game_levels.CHOOSE_GAME in info["perks"]
    play_modes = [
        {
            "key": g,
            "name": game_levels.GAME_NAMES[g],
            "unlocked": g in available_games,
            "level": game_levels.game_level(g),
        }
        for g in game_levels.GAMES
    ]
    focus_ranks = [
        {"rank": r, "unlocked": perk in info["perks"], "level": game_levels.perk_level(perk)}
        for r, perk in game_levels.FOCUS_PERK.items()
    ]
    prog = game_rewards.progress(request.user)
    prog_payload = _progress_payload(prog)
    if is_available:
        initial_card, focus_label = _question_html(
            request,
            info=info,
            submode=submode,
            region=region,
            group=group,
            locked_submode=bool(forced_submode is not None or pair_locked),
        )
    else:
        initial_card = ""
        focus_label = _focus_label(region, group)
    orient_url, orient_on = _orient_nav_context()
    pts = morph_scores.point_values()
    morph_pts = {
        "open_large": f"{rules.scale_part_points(pts['open_pin'], rules.RADIUS_LARGE):g}",
        "open_med": f"{rules.scale_part_points(pts['open_pin'], rules.RADIUS_MEDIUM):g}",
        "open_fine": f"{rules.scale_part_points(pts['open_pin'], rules.RADIUS_FINE):g}",
        "check_large": f"{rules.scale_part_points(pts['work'], rules.RADIUS_LARGE):g}",
        "check_med": f"{rules.scale_part_points(pts['work'], rules.RADIUS_MEDIUM):g}",
        "check_fine": f"{rules.scale_part_points(pts['work'], rules.RADIUS_FINE):g}",
        "bonus_large": f"{rules.scale_part_points(pts['consensus_bonus'], rules.RADIUS_LARGE):g}",
        "bonus_med": f"{rules.scale_part_points(pts['consensus_bonus'], rules.RADIUS_MEDIUM):g}",
        "bonus_fine": f"{rules.scale_part_points(pts['consensus_bonus'], rules.RADIUS_FINE):g}",
        "not_visible": f"{pts['not_visible']:g}",
        "match": f"{pts['match']:g}",
        "match_wrong": f"{round(0.5 * pts['match'], 2):g}",
    }
    context = {
        "page_title": _page_title(submode),
        "active_submode": active_submode,
        "locked_submode": active_submode if (forced_submode is not None or pair_locked) else "",
        "morph_pair_locked": pair_locked,
        "morph_pair_unlock_level": game_levels.morph_pair_level(),
        "available": is_available,
        "morph_pts": morph_pts,
        "initial_card": initial_card,
        "level_pct": prog_payload["level_pct"],
        "today_done": prog_payload["today"],
        "today_goal": prog_payload["goal"],
        "goal_met": prog_payload["goal_met"],
        "streak_days": prog_payload["streak"],
        "streak_step": prog_payload["streak_step"],
        "progress_chip": prog_payload,
        "submode": submode,
        "region": region,
        "group": group,
        "active_focus": (
            {"rank": active_rank, "value": active_value}
            if active_rank in game_levels.FOCUS_PERK and active_value
            else None
        ),
        "focus_ranks": focus_ranks,
        "body_groups": rules.MAP_BODY_GROUPS if submode == "locate" else rules.BODY_GROUPS,
        "focus_label": focus_label,
        "focus_summary": "" if focus_label == "Focus" else focus_label,
        "orient_url": orient_url,
        "orient_on": orient_on,
        "play_modes": play_modes,
        "choose_game": choose_game,
        "choose_game_level": game_levels.perk_level(game_levels.CHOOSE_GAME),
        "source_on": fact_game.available(),
        "can_flag_photo": has_area(request.user, GAME_FLAG),
        "report_reasons": morph_game.IMAGE_REPORT_REASONS,
        "review_report_reasons": morph_game.IMAGE_REVIEW_REPORT_REASONS,
        "report_note_max": game_views.REPORT_NOTE_MAX,
        "tour": request.GET.get("tour") == "1",
        "report_tip": False,
        **morph_game.player_stats(request.user),
    }
    return render(request, "beetles/morph_game.html", context)


@area_required(GAME_PLAY)
def page(request):
    """Main Morphology game page (honors ?submode=locate|match|pair)."""
    return _render_page(request)


@area_required(GAME_PLAY)
def locate_page(request):
    """Dedicated Morphology Map game page (check_photo)."""
    return _render_page(request, forced_submode="locate")


@area_required(GAME_PLAY)
def pair_page(request):
    """Dedicated Morphology Picker game page (match_beetle)."""
    return _render_page(request, forced_submode="pair")


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def next_question(request):
    info = game_levels.for_player(request.user)
    pair_locked = _morph_pair_locked(info)
    if "submode" in request.POST:
        req_submode = rules.canonical_submode(request.POST["submode"])
        if req_submode == "match" and pair_locked:
            return JsonResponse(
                {"error": f"{game_levels.MORPH_PAIR_NAME} unlocks at level {game_levels.morph_pair_level()}."},
                status=403,
            )
    submode, region, group = _filters(request, info=info)
    if submode == "match" and pair_locked:
        return JsonResponse(
            {"error": f"{game_levels.MORPH_PAIR_NAME} unlocks at level {game_levels.morph_pair_level()}."},
            status=403,
        )
    if pair_locked and submode == "":
        submode = "locate"
    card, label = _question_html(
        request, info=info, submode=submode, region=region, group=group, locked_submode=pair_locked,
    )
    return JsonResponse({"card": card, "focus_label": label})


def _morph_celebrate(row, points_val, *, agreement_score=None):
    """Build the classic confetti payload for one judged Morphology answer."""
    if points_val <= 0:
        return None
    if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
        target_slots, picked_slots, nv_slots, none_match, is_multi = morph_scores._match_row_meta(row)
        if none_match:
            if row.right is False:
                return None
            is_verified = bool(row.right is True)
            if not is_verified and agreement_score is None:
                p_agree, p_disagree = morph_scores.peer_agreement_for_row(row, for_points=False)
                agreement_score = game_agreement.agreement_score(p_agree, p_disagree)
            return game_answer_review.celebrate_points(
                points_val,
                verified=is_verified,
                complete=True,
                players=bool(not is_verified and agreement_score is not None and agreement_score > 0.5),
            )
        if row.right is False:
            return None
        if is_multi:
            cons_nv = morph_scores._consensus_not_visible_slots(row, target_slots)
            visible_targets = set(target_slots) - (set(nv_slots) | cons_nv)
            picked_set = set(picked_slots) - set(nv_slots)
            wrong_picks = picked_set - set(target_slots)
            complete = bool(picked_set and not wrong_picks and visible_targets <= picked_set)
        else:
            complete = row.right is True
        return game_answer_review.celebrate_points(
            points_val,
            verified=True,
            complete=complete,
        )
    if row.right is False or row.pin_hit is False:
        return None
    is_verified_win = bool(row.right is True or row.pin_hit is True)
    players_agreed = False
    complete = True
    if row.format == MorphGameAnswer.Format.CHECK_PHOTO and (
        row.pin_hit is True or (row.choice == MorphGameAnswer.Choice.NOT_VISIBLE and row.right is True)
    ):
        beetle_id = row.beetle_id or (row.shown.get("beetle_id") if isinstance(row.shown, dict) else None)
        cons = (
            MorphPartConsensus.objects.filter(
                beetle_id=beetle_id,
                body_part=row.body_part,
                settled=True,
            ).first()
            if (beetle_id and row.body_part)
            else None
        )
        curator_gold = bool(cons is not None and cons.curator_verified)
        is_pin_mode = morph_scores.is_pin_only(row) or morph_scores.is_pin_review(row)
        # Community-settled pin/not-visible matches celebrate in player purple; curator gold targets celebrate in green
        is_verified_win = curator_gold or (
            row.choice == MorphGameAnswer.Choice.MATCH
            and row.right is True
            and not row.pin_check
            and not is_pin_mode
        )
        players_agreed = not is_verified_win
        if (
            morph_scores.is_pin_review(row)
            and row.choice == MorphGameAnswer.Choice.MATCH
            and row.pin_hit is True
            and cons is not None
            and not cons.not_visible
            and cons.x is not None
            and cons.y is not None
        ):
            shown = row.shown if isinstance(row.shown, dict) else {}
            chosen_slots = rules.parse_review_slot_picks(shown.get("chosen_slots"))
            if not chosen_slots and shown.get("chosen_slot") is not None:
                chosen_slots = rules.parse_review_slot_picks(shown.get("chosen_slot"))
            if not chosen_slots:
                chosen_slots = rules.parse_review_slot_picks(row.picked)
            if len(chosen_slots) > 1:
                cx, cy = float(cons.x), float(cons.y)
                pin_dists = []
                for idx, p in enumerate(shown.get("review_pins") or ()):
                    if not isinstance(p, dict) or p.get("x") is None or p.get("y") is None:
                        continue
                    sl = int(p["slot"]) if p.get("slot") is not None else idx
                    px, py = float(p["x"]), float(p["y"])
                    d = ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5
                    pin_dists.append((d, sl, rules.pin_within_radius(px, py, cx, cy, row.body_part, row.body_region)))
                in_rad = {sl for _, sl, ok in pin_dists if ok}
                if in_rad:
                    target_slots = in_rad
                elif pin_dists:
                    min_d = min(d for d, _, _ in pin_dists)
                    target_slots = {sl for d, sl, _ in pin_dists if d <= min_d + 1e-4}
                else:
                    target_slots = set()
                hit_count = sum(1 for sl in chosen_slots if sl in target_slots)
                if 0 < hit_count < len(chosen_slots):
                    complete = False
    if not is_verified_win and not players_agreed:
        if agreement_score is None:
            p_agree, p_disagree = morph_scores.peer_agreement_for_row(row, for_points=False)
            agreement_score = game_agreement.agreement_score(p_agree, p_disagree)
        players_agreed = bool(agreement_score is not None and agreement_score > 0.5)
    return game_answer_review.celebrate_points(
        points_val,
        verified=is_verified_win,
        complete=complete,
        players=players_agreed,
    )


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def answer(request):
    """Record one Morphology answer and return the result card (or next question after Skip)."""
    info = game_levels.for_player(request.user)
    sent = request.POST.get("id", "")
    if _row_is_locked_pair(request.user, sent, info):
        return JsonResponse(
            {"error": f"{game_levels.MORPH_PAIR_NAME} unlocks at level {game_levels.morph_pair_level()}."},
            status=403,
        )
    pick = request.POST.get("pick", "")
    pick_slots = request.POST.getlist("pick_slots")
    not_visible_slots = request.POST.getlist("not_visible_slots")
    is_skip = pick.strip().lower() == MorphGameAnswer.Choice.SKIP
    before = game_rewards.progress(request.user) if not is_skip else None
    try:
        if not sent.isdigit() or len(sent) > 15:
            raise morph_game.Gone()
        row, fresh = morph_game.answer(
            request.user,
            int(sent),
            pick,
            pin_x=request.POST.get("pin_x"),
            pin_y=request.POST.get("pin_y"),
            text=request.POST.get("text", ""),
            seconds=request.POST.get("seconds"),
            pick_slots=pick_slots or None,
            not_visible_slots=not_visible_slots or None,
        )
    except morph_game.Gone:
        submode, region, group = _filters(request, info=info)
        if _morph_pair_locked(info) and submode != "locate":
            submode = "locate"
        card, label = _question_html(request, GONE, info=info, submode=submode, region=region, group=group)
        return JsonResponse({"card": card, "focus_label": label})
    except Refused as exc:
        return JsonResponse({"error": _safe_refused_message(exc)}, status=400)

    looked = None
    if row.choice in rules.JUDGED:
        looked = morph_game.look(row, info=info)
        card = render_to_string("beetles/includes/morph_game_result.html", looked, request)
    else:
        submode, region, group = _filters(request, info=info)
        if _morph_pair_locked(info) and submode != "locate":
            submode = "locate"
        card, _ = _question_html(request, info=info, submode=submode, region=region, group=group)

    events = []
    progress_payload = None
    points_val = None
    celebrate = None
    if row.choice in rules.JUDGED:
        now = game_rewards.progress(request.user)
        progress_payload = _progress_payload(now)
        points_val = round(float(row.points or 0.0), 2)
        if fresh:
            if before is not None:
                events = game_rewards.play_events(
                    request.user, before, now=now, answered_at=row.answered_at, source="morph",
                )
                events += game_views._late_level_events(request.user, before, events, now["level"], now=now)
            celebrate = _morph_celebrate(
                row,
                points_val,
                agreement_score=looked.get("agreement_score") if looked else None,
            )

    payload = {"card": card, "stats": _stats_html(request), "events": events, "celebrate": celebrate}
    if points_val is not None:
        payload["points"] = points_val
    if progress_payload is not None:
        payload["progress"] = progress_payload
    return JsonResponse(payload)


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def flag(request):
    """Post-answer flag on the question's morphology KnowledgeFact."""
    info = game_levels.for_player(request.user)
    sent = request.POST.get("id", "")
    if _row_is_locked_pair(request.user, sent, info):
        return JsonResponse(
            {"error": f"{game_levels.MORPH_PAIR_NAME} unlocks at level {game_levels.morph_pair_level()}."},
            status=403,
        )
    try:
        row = morph_game.flag(
            request.user,
            int(sent) if sent.isdigit() and len(sent) <= 15 else 0,
            request.POST.get("reason", ""),
            request.POST.get("text", ""),
        )
    except Refused as exc:
        logger.warning(
            "Morph flag refused for user=%s, id=%r",
            getattr(request.user, "pk", None),
            sent,
            exc_info=True,
        )
        return JsonResponse({"error": _safe_flag_error(exc)}, status=400)
    html = render_to_string(
        "beetles/includes/fact_game_flagged.html",
        {"species": morph_game.species_link(row)},
        request,
    )
    return JsonResponse({"ok": True, "flag": html})


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def report_image(request):
    """
    Report a specimen photo from Morphology via the shared GameReport workflow.
    Resolves the Beetles ROI strictly server-side from the player's own MorphGameAnswer row.
    Unanswered questions auto-skip cleanly and return a fresh question card; answered questions stay on screen.
    """
    info = game_levels.for_player(request.user)
    if (request.content_type or "").startswith("application/json"):
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"error": "Invalid JSON payload."}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({"error": "Invalid JSON object."}, status=400)
    else:
        data = request.POST

    raw_id = str(data.get("id", "")).strip()
    if _row_is_locked_pair(request.user, raw_id, info):
        return JsonResponse(
            {"error": f"{game_levels.MORPH_PAIR_NAME} unlocks at level {game_levels.morph_pair_level()}."},
            status=403,
        )
    if not raw_id.isdigit() or len(raw_id) > 15:
        return JsonResponse({"error": "Unknown question."}, status=404)
    row = MorphGameAnswer.objects.filter(pk=int(raw_id), player=request.user).first()
    if row is None:
        return JsonResponse({"error": "Unknown question."}, status=404)

    raw_slot = data.get("slot", 0)
    if raw_slot in (None, ""):
        slot = 0
    elif isinstance(raw_slot, bool):
        return JsonResponse({"error": "Unknown image."}, status=400)
    elif isinstance(raw_slot, int):
        slot = raw_slot
    else:
        slot_str = str(raw_slot).strip()
        if not slot_str.isdigit():
            return JsonResponse({"error": "Unknown image."}, status=400)
        slot = int(slot_str)

    photo_idx = game.parse_photo_index(data.get("photo", 0))
    if photo_idx is None:
        return JsonResponse({"error": "Unknown photo."}, status=400)

    beetle_id = _row_beetle_id(row, slot)
    if not beetle_id:
        return JsonResponse({"error": "Unknown image."}, status=400)
    parsed_bid = morph_game._parse_uuid(beetle_id)
    if parsed_bid is None:
        return JsonResponse({"error": "Unknown beetle."}, status=404)
    roi = Beetles.objects.select_related("image_asset").filter(pk=parsed_bid, is_deleted=False).first()
    if roi is None:
        return JsonResponse({"error": "Unknown beetle."}, status=404)

    target_roi = roi
    if photo_idx > 0:
        if not game.has_specimen_photos(request.user, info=info):
            return JsonResponse({"error": "Other specimen photos are not unlocked yet."}, status=403)
        others = game.specimen_photos(roi)
        if photo_idx > len(others):
            return JsonResponse({"error": "Unknown photo."}, status=400)
        target_roi = others[photo_idx - 1]

    reason = str(data.get("reason") or "").strip()
    feed_reasons = {k for k, _lbl, _hint in morph_game.IMAGE_REPORT_REASONS}
    review_reasons = {k for k, _lbl, _hint in morph_game.IMAGE_REVIEW_REPORT_REASONS}
    if reason not in feed_reasons and reason not in review_reasons:
        return JsonResponse({"error": "Please choose a reason."}, status=400)
    if reason in review_reasons and row.choice not in rules.JUDGED:
        return JsonResponse({"error": "Please choose a reason."}, status=400)

    raw_note = data.get("note")
    note = raw_note.replace("\x00", "").strip()[:game_views.REPORT_NOTE_MAX] if isinstance(raw_note, str) else ""

    report = game_feedback.create_report(request.user, target_roi, reason, note)
    if report.reason != reason or report.note != note:
        report.reason = reason
        report.note = note
        report.save(update_fields=["reason", "note"])
    morph_game.clear_cache()

    if photo_idx == 0 and row.choice == "":
        if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
            shown = dict(row.shown or {})
            slots = shown.get("slots") or []
            n_slots = len(slots)
            raw_flagged = shown.get("flagged_slots") or []
            flagged_slots = sorted({
                int(s) for s in raw_flagged
                if (isinstance(s, int) or (isinstance(s, str) and s.isdigit())) and 0 <= int(s) < n_slots
            } | ({slot} if 0 <= slot < n_slots else set()))
            shown["flagged_slots"] = flagged_slots
            if n_slots > 0 and 2 * len(flagged_slots) < n_slots:
                updated = MorphGameAnswer.objects.filter(
                    pk=row.pk, player=request.user, choice="",
                ).update(shown=shown)
                if updated:
                    return JsonResponse({
                        "ok": True,
                        "reported": True,
                        "advance": False,
                        "slot": slot,
                        "flagged_slots": flagged_slots,
                        "photo": photo_idx,
                        "reason": report.get_reason_display(),
                    })
            updated = MorphGameAnswer.objects.filter(pk=row.pk, player=request.user, choice="").update(
                shown=shown,
                choice=MorphGameAnswer.Choice.SKIP,
                picked="",
                text="",
                paid=True,
                right=None,
                pin_hit=None,
                points=0.0,
                answered_at=timezone.now(),
            )
        else:
            updated = MorphGameAnswer.objects.filter(pk=row.pk, player=request.user, choice="").update(
                choice=MorphGameAnswer.Choice.SKIP,
                picked="",
                text="",
                paid=True,
                right=None,
                pin_hit=None,
                points=0.0,
                answered_at=timezone.now(),
            )
        if updated:
            submode, region, group = _filters(request, info=info)
            if _morph_pair_locked(info) and submode != "locate":
                submode = "locate"
            card, focus_label = _question_html(
                request, info=info, submode=submode, region=region, group=group, locked_submode=_morph_pair_locked(info),
            )
            prog = game_rewards.progress(request.user)
            return JsonResponse({
                "ok": True,
                "reported": True,
                "advance": True,
                "slot": slot,
                "photo": photo_idx,
                "reason": report.get_reason_display(),
                "card": card,
                "focus_label": focus_label,
                "stats": _stats_html(request),
                "progress": _progress_payload(prog),
            })

    return JsonResponse({
        "ok": True,
        "reported": True,
        "advance": False,
        "slot": slot,
        "photo": photo_idx,
        "reason": report.get_reason_display(),
    })


@area_required((GAME_PLAY, GAME_HISTORY))
@require_GET
def crop(request, row_id, slot, size):
    """
    Serve one specimen crop belonging to ``request.user``'s own MorphGameAnswer row.
    Verifies ``row.player_id == request.user.pk`` and never accepts a raw beetle UUID from the client.
    When ``?photo=n`` (n >= 1) is requested, strictly requires the ``SPECIMEN_PHOTOS`` perk.
    """
    row = get_object_or_404(MorphGameAnswer, pk=row_id, player=request.user)
    beetle_id = _row_beetle_id(row, slot)
    if not beetle_id:
        raise Http404("Unknown beetle.")
    photo_idx = game.parse_photo_index(request.GET.get("photo"))
    if photo_idx is None:
        raise Http404("Unknown photo.")
    roi = Beetles.objects.select_related("image_asset").filter(pk=beetle_id, is_deleted=False).first()
    if roi is None:
        raise Http404("Unknown beetle.")
    if photo_idx > 0:
        if not game.has_specimen_photos(request.user):
            return HttpResponseForbidden("Other specimen photos are not unlocked yet.")
        others = game.specimen_photos(roi)
        if photo_idx > len(others):
            raise Http404("Unknown photo.")
        roi = others[photo_idx - 1]
    return _serve_crop(roi, size)


# --- Scientific Export Views ---------------------------------------------------------------------------------------------

class _Echo:
    def write(self, value):
        return value


def _export_csv_stream():
    writer = csv.writer(_Echo(), lineterminator="\r\n")
    yield "\ufeff" + writer.writerow(morph_game.EXPORT_FIELDS)
    for row in morph_game.export_rows():
        values = []
        for field in morph_game.EXPORT_FIELDS:
            val = row.get(field)
            if field == "traits":
                val = cell(" | ".join(val or ()))
            elif isinstance(val, str):
                val = cell(val)
            elif val is None:
                val = ""
            values.append(val)
        yield writer.writerow(values)


@area_required(TAXONOMY_DOWNLOAD)
@require_GET
def export_csv(request):
    """Download settled anatomical landmark alignments joined with bbox and KG traits as CSV."""
    stamp = timezone.localtime().strftime("%Y%m%d")
    response = StreamingHttpResponse(_export_csv_stream(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="morphology_alignments_{stamp}.csv"'
    return response


@area_required(TAXONOMY_DOWNLOAD)
@require_GET
def export_json(request):
    """Download settled anatomical landmark alignments joined with bbox and KG traits as JSON."""
    rows = list(morph_game.export_rows())
    stamp = timezone.localtime().strftime("%Y%m%d")
    payload = {
        "version": 1,
        "generated_at": timezone.now().isoformat(),
        "count": len(rows),
        "annotations": rows,
    }
    response = HttpResponse(json.dumps(payload, indent=2), content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="morphology_alignments_{stamp}.json"'
    return response
