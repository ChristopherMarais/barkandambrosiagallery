"""
Views and JSON endpoints for the Orientation game:
- /game/orientation/                               Main full-viewport game page
- /game/orientation/next/                          POST: next question card HTML + preload URLs
- /game/orientation/answer/                        POST: submit orientation choice, return result card + stats + events
- /game/orientation/report-image/                  POST: flag a bad photo/box (GameReport) and advance
- /game/orientation/crop/<row_id>/<size>/          GET: owner-scoped specimen crop (404 for other users)
- /game/api/orient-proposals/                      GET: orientation proposals & applied orientations for one image_asset
- /game/api/orient-proposals/<roi_id>/review/      POST: curator Accept / Dismiss orientation proposal (VALIDATE)
- /game/api/orient-applied/<roi_id>/revert/        POST: curator Revert game-applied orientation (VALIDATE)
"""
import json
import uuid

from django.db import transaction
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.views.decorators.http import require_GET, require_POST

from . import (
    fact_game,
    game,
    game_answer_review,
    game_crops,
    game_levels,
    game_rewards,
    game_scale,
    game_views,
    morph_game,
    orient_applied,
    orient_game,
    orient_game_scores,
)
from . import orient_game_rules as rules
from .areas import ANNOTATE, GAME_FLAG, GAME_HISTORY, GAME_PLAY, VALIDATE, area_required
from .knowledge_people import Refused
from .models import Beetles, ImageLock, OrientGameAnswer, OrientReview

GONE_NOTE = "That specimen photo is no longer active. Here is another."


def _payload(request):
    """Read parameters from either a JSON body or form-encoded POST."""
    if request.content_type and "application/json" in request.content_type:
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}
    return request.POST


def _chip(player, state=None):
    state = game_rewards.progress(player) if state is None else state
    streak = state["streak"]
    streak_step = game_scale.streak_step(streak)
    level_progress = float(state["level_progress"])
    return {
        "today": state["today"],
        "goal": state["goal"],
        "goal_met": state["goal_met"],
        "streak": streak,
        "streak_step": streak_step,
        "level": state["level"],
        "level_name": state["level_name"],
        "level_icon": game_levels.level_icon(state["level"]),
        "level_progress": round(level_progress, 3),
        "level_pct": round(level_progress * 100),
        "score": state["score"],
        "next_at": state["next_at"],
    }


def _question_card(request, row, note="", *, info=None):
    q = orient_game.question(row, info=info) if row is not None else None
    html = render_to_string(
        "beetles/includes/orient_game_question.html",
        {"q": q, "note": note},
        request,
    )
    return html, q


def _result_card(request, row, *, info=None):
    res = orient_game.result(row, info=info)
    html = render_to_string(
        "beetles/includes/orient_game_result.html",
        {"r": res},
        request,
    )
    return html, res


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


@area_required(GAME_PLAY)
def page(request):
    """Full-viewport Orientation game page with server-rendered initial question."""
    info = game_levels.for_player(request.user)
    rewards = game_rewards.progress(request.user)
    available = orient_game.available()
    initial_row = orient_game.next_question(request.user) if available else None
    initial_q = orient_game.question(initial_row, info=info) if initial_row is not None else None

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
    morph_pair_unlocked = game_levels.MORPH_PAIR in info["perks"]
    source_unlocked = game_levels.FACT_CHECK in info["perks"]
    orient_pts = orient_game_scores.point_values()

    context = {
        "available": available,
        "q": initial_q,
        "note": "",
        "orientations": rules.ORIENTATIONS,
        "tilted_hint": rules.TILTED_HINT,
        "report_reasons": orient_game.REPORT_REASONS,
        "play_modes": play_modes,
        "choose_game": choose_game,
        "choose_game_level": game_levels.perk_level(game_levels.CHOOSE_GAME),
        "morph_on": morph_game.available(),
        "morph_locked": not morph_pair_unlocked,
        "morph_locate_locked": False,
        "morph_pair_locked": not morph_pair_unlocked,
        "morph_unlock_level": game_levels.morph_pair_level(),
        "source_on": fact_game.available(),
        "source_locked": not source_unlocked,
        "source_unlock_level": game_levels.fact_check_level(),
        "orient_in_mixed": orient_game.include_in_all_modes(request.user, info=info),
        "beginner_max_level": rules.BEGINNER_MAX_LEVEL,
        "proven_min_checks": orient_game_scores.proven_thresholds()[0],
        "proven_accuracy_pct": round(orient_game_scores.proven_thresholds()[1] * 100),
        "orient_pts": orient_pts,
        "chip": _chip(request.user, state=rewards),
        "rewards": rewards,
        "tour": request.GET.get("tour") == "1",
        "report_tip": False,
    }
    return render(request, "beetles/orient_game.html", context)


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def next_question(request):
    """Return the next Orientation question card HTML and preload URLs (zero leakage)."""
    info = game_levels.for_player(request.user)
    row = orient_game.next_question(request.user)
    html, q = _question_card(request, row, info=info)
    return JsonResponse({"card": html, "q": q})


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def answer(request):
    """Record one Orientation choice and return the result card (or next card on Skip)."""
    data = _payload(request)
    sent = str(data.get("id", "")).strip()
    choice = str(data.get("choice", "")).strip().lower()
    is_skip = choice == rules.SKIP
    before = game_rewards.progress(request.user) if not is_skip else None

    try:
        if not sent.isdigit() or len(sent) > 15:
            raise orient_game.Gone()
        row, fresh = orient_game.answer(
            request.user,
            int(sent),
            choice,
            seconds=data.get("seconds"),
        )
    except orient_game.Gone:
        info = game_levels.for_player(request.user)
        next_row = orient_game.next_question(request.user)
        html, q = _question_card(request, next_row, note=GONE_NOTE, info=info)
        return JsonResponse({"card": html, "q": q, "chip": _chip(request.user)})
    except Refused:
        return JsonResponse({"error": "Please choose a valid aspect."}, status=400)

    info = game_levels.for_player(request.user)
    if row.choice == rules.SKIP:
        skipped_card, skipped_res = _result_card(request, row, info=info)
        next_row = orient_game.next_question(request.user)
        html, q = _question_card(request, next_row, info=info)
        return JsonResponse({
            "card": html,
            "q": q,
            "skipped": True,
            "skipped_card": skipped_card,
            "result": skipped_res,
            "celebrate": None,
            "chip": _chip(request.user),
            "events": [],
        })

    after = game_rewards.progress(request.user)
    events = []
    if fresh and before is not None:
        events = game_rewards.play_events(
            request.user, before, now=after, answered_at=row.answered_at, source="orient",
        )
        events += game_views._late_level_events(request.user, before, events, after["level"], now=after)
    html, res = _result_card(request, row, info=info)
    is_verified_aspect = row.kind == OrientGameAnswer.Kind.CHECK and res["verdict"] in ("right", "partly")
    agr_score = res.get("agreement_score")
    agrees_with_players = (
        row.kind == OrientGameAnswer.Kind.OPEN
        and (
            res["verdict"] in ("right", "partly")
            or (res["verdict"] == "open" and agr_score is not None and agr_score > 0.5)
        )
    )
    celebrate = (
        game_answer_review.celebrate_points(
            res["points"],
            verified=is_verified_aspect,
            complete=res["verdict"] == "right",
            players=agrees_with_players,
        )
        if fresh and res["verdict"] != "wrong"
        else None
    )
    return JsonResponse({
        "card": html,
        "result": res,
        "celebrate": celebrate,
        "chip": _chip(request.user, state=after),
        "events": events,
    })


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def report_image(request):
    """Flag a bad photo or bad box from Orientation (creates an open GameReport) and advance if unanswered."""
    data = _payload(request)
    sent = str(data.get("id", "")).strip()
    reason = data.get("reason", "")
    note = data.get("note", "")
    raw_photo = data.get("photo", 0)
    photo_idx = game.parse_photo_index(raw_photo)
    if photo_idx is None:
        return JsonResponse({"error": "Unknown photo."}, status=400)
    try:
        if not sent.isdigit() or len(sent) > 15:
            raise orient_game.Gone()
        report, _, was_pending = orient_game.report_image(
            request.user, int(sent), reason, note, photo=photo_idx,
        )
    except orient_game.Gone:
        return JsonResponse({"error": "Unknown aspect question."}, status=404)
    except orient_game.Locked:
        return JsonResponse({"error": "Other specimen photos are not unlocked yet."}, status=403)
    except Refused:
        return JsonResponse({"error": "Please choose a reason."}, status=400)

    out = {
        "ok": True,
        "status": report.status,
        "reason": report.get_reason_display(),
        "advanced": was_pending,
        "photo": photo_idx or 0,
    }
    if was_pending:
        info = game_levels.for_player(request.user)
        next_row = orient_game.next_question(request.user)
        html, q = _question_card(request, next_row, note="Photo flagged for curators. Here is the next one.", info=info)
        out["card"] = html
        out["q"] = q
        out["chip"] = _chip(request.user)
    return JsonResponse(out)


@area_required((GAME_PLAY, GAME_HISTORY))
@require_GET
def crop(request, row_id, size):
    """Serve one specimen crop belonging strictly to ``request.user``'s own OrientGameAnswer row."""
    row = get_object_or_404(
        OrientGameAnswer.objects.select_related("beetle__image_asset"),
        pk=row_id,
        player=request.user,
    )
    photo_idx = game.parse_photo_index(request.GET.get("photo"))
    if photo_idx is None:
        raise Http404("Unknown photo.")
    target_roi = row.beetle
    if photo_idx > 0:
        if not game.has_specimen_photos(request.user):
            return HttpResponseForbidden("Other specimen photos are not unlocked yet.")
        others = game.specimen_photos(row.beetle)
        if photo_idx > len(others):
            raise Http404("Unknown photo.")
        target_roi = others[photo_idx - 1]
    return _serve_crop(target_roi, size)


# ---------------------------------------------------------------------------
# Curator APIs for /tools/annotate/ and Game Settings
# ---------------------------------------------------------------------------
def _serialize_proposal(entry):
    return {
        "aspect": entry["aspect"],
        "label": entry["label"],
        "support": entry["support"],
        "answers": entry["answers"],
        "reliable_answers": entry["reliable_answers"],
        "expert_answers": entry["expert_answers"],
        "proven": entry["proven"],
        "settled": entry["settled"],
        "current_aspect": entry["current_aspect"],
    }


@area_required((ANNOTATE, VALIDATE), on_denied="json")
@require_GET
def api_orient_proposals(request):
    """Orientation proposals and game-applied orientations for the ROIs of one image_asset."""
    image_id = request.GET.get("image_asset", "").strip()
    if not image_id:
        return JsonResponse({"error": "image_asset is required"}, status=400)
    try:
        uuid.UUID(image_id)
    except ValueError:
        return JsonResponse({"error": "Invalid image id"}, status=400)

    roi_ids = list(Beetles.objects.filter(image_asset_id=image_id, is_deleted=False).values_list("id", flat=True))
    raw_proposals = orient_game_scores.orient_proposals(roi_ids=roi_ids, include_reviewed=False, only_settled=True)
    proposals = {str(rid): _serialize_proposal(entry) for rid, entry in raw_proposals.items()}

    applied = {
        str(rid): {
            "automatic": review.reviewed_by_id is None,
            "by": review.reviewed_by.username if review.reviewed_by else "",
            "at": review.reviewed_at.isoformat(),
            "aspect": review.aspect,
            "label": rules.orientation_label(review.aspect),
            "answers": review.answers,
            "support": round(review.support, 3),
            "current": rules.canonical_orientation(review.roi.aspect) == rules.canonical_orientation(review.aspect),
        }
        for rid, review in orient_applied.applied_for(roi_ids).items()
    }
    return JsonResponse({"proposals": proposals, "applied": applied})


@area_required(VALIDATE, on_denied="json")
@require_POST
def api_review_orient_proposal(request, roi_id):
    """Curator Accept or Dismiss for an ROI's orientation proposal."""
    data = _payload(request)
    decision = str(data.get("decision", "")).strip().lower()
    if decision not in ("accept", "dismiss"):
        return JsonResponse({"error": "decision must be accept or dismiss"}, status=400)

    with transaction.atomic():
        roi = Beetles.objects.select_for_update().filter(id=roi_id, is_deleted=False).first()
        if roi is None:
            raise Http404("Unknown ROI.")

        lock = ImageLock.objects.filter(image_asset_id=roi.image_asset_id).select_related("locked_by").first()
        if lock and lock.locked_by_id != request.user.id and not lock.is_expired():
            return JsonResponse({"error": f"{lock.locked_by.username} is editing this image."}, status=409)

        found = orient_game_scores.orient_proposals(roi_ids=[roi.id], include_reviewed=True, only_settled=False)
        entry = found.get(roi.id)
        if entry is None:
            return JsonResponse({"error": "There is no aspect proposal for this ROI."}, status=404)

        if decision == "accept":
            roi.aspect = entry["aspect"]
            roi.last_updated_by = request.user
            roi._change_reason = "Aspect accepted from Beetle Detective"
            roi.save(update_fields=["aspect", "last_updated_by", "last_updated_at"])
            review = OrientReview.objects.create(
                roi=roi,
                decision=OrientReview.Decision.ACCEPTED,
                aspect=entry["aspect"],
                answers=entry["answers"],
                support=entry["support"],
                reviewed_by=request.user,
            )
        else:
            review = OrientReview.objects.create(
                roi=roi,
                decision=OrientReview.Decision.DISMISSED,
                aspect=entry["aspect"],
                answers=entry["answers"],
                support=entry["support"],
                reviewed_by=request.user,
            )
        orient_game_scores.settle_roi(roi.id)
    orient_game.clear_cache()
    from . import bulk_validate
    bulk_validate.bump_bulk_validate_cache()
    return JsonResponse({
        "decision": review.decision,
        "aspect": roi.aspect or "",
        "label": rules.orientation_label(roi.aspect or ""),
    })


@area_required(VALIDATE, on_denied="json")
@require_POST
def api_revert_orient_applied(request, roi_id):
    """Curator Revert for an orientation written by the Orientation game."""
    roi = get_object_or_404(Beetles, id=roi_id, is_deleted=False)
    lock = ImageLock.objects.filter(image_asset_id=roi.image_asset_id).select_related("locked_by").first()
    if lock and lock.locked_by_id != request.user.id and not lock.is_expired():
        return JsonResponse({"error": f"{lock.locked_by.username} is editing this image."}, status=409)
    try:
        before = orient_applied.revert(roi, request.user)
    except orient_applied.RevertError as e:
        return JsonResponse(
            {"error": orient_applied.REVERT_MESSAGES.get(e.code, "This aspect cannot be reverted.")},
            status=409,
        )
    return JsonResponse({
        "aspect": before or "",
        "label": rules.orientation_label(rules.canonical_orientation(before) or before or ""),
    })
