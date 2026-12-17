"""
Views and JSON/export endpoints for the Morphology game (docs/morph_game.md):
- /game/morphology/                     Main game page (Locate & Check + Match the Beetle)
- /game/morphology/next/                POST: next question card HTML
- /game/morphology/answer/              POST: submit answer + pin, return result card + updated stats + events
- /game/morphology/flag/                POST: post-answer flag on the underlying KG morphology fact
- /game/morphology/report-image/        POST: report a bad photo/box/label via GameReport (GAME_FLAG)
- /game/morphology/crop/<row>/<slot>/<size>/  GET: private specimen crop (verifies row.player == request.user)
- /game/morphology/seed/                Curator gold-pin seeding page (GAME_ADMIN)
- /game/morphology/seed/next/           GET: next photo to seed (JSON)
- /game/morphology/seed/save/           POST: save curator gold pins + rescore (JSON)
- /game/morphology/seed/crop/<beetle>/<size>/ GET: specimen crop for seeding (GAME_ADMIN)
- /game/morphology/export.csv           GET: streaming CSV export of settled alignments (TAXONOMY_DOWNLOAD)
- /game/morphology/export.json          GET: JSON export of settled alignments (TAXONOMY_DOWNLOAD)
"""
import csv
import json
import logging

from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import fact_game, game, game_crops, game_feedback, game_levels, game_rewards, game_views, morph_game
from . import morph_game_rules as rules
from .areas import GAME_ADMIN, GAME_FLAG, GAME_PLAY, TAXONOMY_DOWNLOAD, area_required, has_area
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


def _sync_group_preference(user, raw, info):
    """Sync a Morphology taxon focus change with GamePreference when that rank is unlocked."""
    if not raw:
        GamePreference.objects.filter(player=user).update(focus_rank="", focus_value="")
        return ""
    rank, _, value = raw.partition(":")
    if rank not in game_levels.FOCUS_PERK or not value:
        return raw
    canonical = (
        Taxon.objects.filter(game.COMPLETE_TAXON, **{f"{rank}__iexact": value})
        .values_list(rank, flat=True)
        .first()
    )
    if canonical:
        raw = f"{rank}:{canonical}"
        if game_levels.FOCUS_PERK[rank] in info["perks"]:
            GamePreference.objects.update_or_create(
                player=user,
                defaults={"focus_rank": rank, "focus_value": canonical},
            )
    return raw


def _filters(request, info=None):
    """Resolve (submode, region, group) from POST overrides, session, and shared GamePreference."""
    if info is None:
        info = game_levels.for_player(request.user)

    if "submode" in request.POST:
        raw_sub = request.POST["submode"].strip().lower()
        request.session[SUBMODE_KEY] = raw_sub if raw_sub in ("locate", "match") else ""
    if "region" in request.POST:
        raw_reg = request.POST["region"].strip().lower()
        request.session[REGION_KEY] = raw_reg if raw_reg in _BODY_GROUP_LABELS else ""
    if "group" in request.POST:
        raw_grp = _sync_group_preference(request.user, request.POST["group"].strip()[:120], info)
        request.session[GROUP_KEY] = raw_grp
        return request.session.get(SUBMODE_KEY, ""), request.session.get(REGION_KEY, ""), raw_grp

    saved = fact_game.player_focus_group(request.user, info=info)
    if saved:
        request.session[GROUP_KEY] = saved
        return request.session.get(SUBMODE_KEY, ""), request.session.get(REGION_KEY, ""), saved

    sess_group = request.session.get(GROUP_KEY, "")
    if sess_group:
        sess_rank = sess_group.partition(":")[0]
        if sess_rank in game_levels.FOCUS_PERK and game_levels.FOCUS_PERK[sess_rank] in info["perks"]:
            request.session[GROUP_KEY] = ""
            sess_group = ""
    return request.session.get(SUBMODE_KEY, ""), request.session.get(REGION_KEY, ""), sess_group


def _focus_label(region, group):
    parts = []
    if region and region in _BODY_GROUP_LABELS:
        parts.append(_BODY_GROUP_LABELS[region])
    if group and ":" in group:
        parts.append(group.partition(":")[2])
    return " · ".join(parts) if parts else "Focus"


def _stats_html(request):
    return render_to_string("beetles/includes/morph_game_stats.html", morph_game.player_stats(request.user), request)


def _question_html(request, note=""):
    info = game_levels.for_player(request.user)
    submode, region, group = _filters(request, info=info)
    row = morph_game.next_question(request.user, submode=submode, region=region, group=group)
    context = {"q": morph_game.question(row) if row is not None else None, "note": note}
    return render_to_string("beetles/includes/morph_game_question.html", context, request), _focus_label(region, group)


def _result_html(request, row):
    return render_to_string("beetles/includes/morph_game_result.html", morph_game.look(row), request)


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


@area_required(GAME_PLAY)
def page(request):
    """Main Morphology game page."""
    info = game_levels.for_player(request.user)
    submode, region, group = _filters(request, info=info)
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
    context = {
        "available": morph_game.available(),
        "submode": submode,
        "region": region,
        "group": group,
        "active_focus": (
            {"rank": active_rank, "value": active_value}
            if active_rank in game_levels.FOCUS_PERK and active_value
            else None
        ),
        "focus_ranks": focus_ranks,
        "body_groups": rules.BODY_GROUPS,
        "focus_label": _focus_label(region, group),
        "play_modes": play_modes,
        "choose_game": choose_game,
        "choose_game_level": game_levels.perk_level(game_levels.CHOOSE_GAME),
        "source_on": fact_game.available(),
        "can_seed": has_area(request.user, GAME_ADMIN),
        "can_flag_photo": has_area(request.user, GAME_FLAG),
        "report_reasons": [
            (value, label, game_views.FEED_REPORT_HINTS.get(value, ""))
            for value, label in game_views.FEED_REPORT_REASONS
        ],
        "review_report_reasons": [
            (value, label, game_views.FEED_REPORT_HINTS.get(value, ""))
            for value, label in game_views.REVIEW_REPORT_REASONS
        ],
        "report_note_max": game_views.REPORT_NOTE_MAX,
        **morph_game.player_stats(request.user),
    }
    return render(request, "beetles/morph_game.html", context)


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def next_question(request):
    card, label = _question_html(request)
    return JsonResponse({"card": card, "focus_label": label})


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def answer(request):
    """Record one Morphology answer and return the result card (or next question after Skip)."""
    sent = request.POST.get("id", "")
    pick = request.POST.get("pick", "")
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
        )
    except morph_game.Gone:
        card, label = _question_html(request, GONE)
        return JsonResponse({"card": card, "focus_label": label})
    except Refused:
        return JsonResponse({"error": "Request could not be processed."}, status=400)

    if row.choice in rules.JUDGED:
        card = _result_html(request, row)
    else:
        card, _ = _question_html(request)

    events = []
    if fresh and row.choice in rules.JUDGED and before is not None:
        events = game_rewards.play_events(request.user, before)

    return JsonResponse({"card": card, "stats": _stats_html(request), "events": events})


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def flag(request):
    """Post-answer flag on the question's morphology KnowledgeFact."""
    sent = request.POST.get("id", "")
    try:
        row = morph_game.flag(
            request.user,
            int(sent) if sent.isdigit() and len(sent) <= 15 else 0,
            request.POST.get("reason", ""),
            request.POST.get("text", ""),
        )
    except Refused:
        logger.warning(
            "Morph flag refused for user=%s, id=%r",
            getattr(request.user, "pk", None),
            sent,
            exc_info=True,
        )
        return JsonResponse({"error": "Unable to submit flag."}, status=400)
    html = render_to_string(
        "beetles/includes/fact_game_flagged.html",
        {"species": morph_game.species_link(row)},
        request,
    )
    return JsonResponse({"flag": html})


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def report_image(request):
    """
    Report a specimen photo from Morphology via the shared GameReport workflow.
    Resolves the Beetles ROI strictly server-side from the player's own MorphGameAnswer row.
    Unanswered questions auto-skip cleanly and return a fresh question card; answered questions stay on screen.
    """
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

    beetle_id = _row_beetle_id(row, slot)
    if not beetle_id:
        return JsonResponse({"error": "Unknown image."}, status=400)
    parsed_bid = morph_game._parse_uuid(beetle_id)
    if parsed_bid is None:
        return JsonResponse({"error": "Unknown beetle."}, status=404)
    roi = Beetles.objects.filter(pk=parsed_bid, is_deleted=False).first()
    if roi is None:
        return JsonResponse({"error": "Unknown beetle."}, status=404)

    reason = str(data.get("reason") or "").strip()
    feed_reasons = dict(game_views.FEED_REPORT_REASONS)
    review_reasons = dict(game_views.REVIEW_REPORT_REASONS)
    if reason not in feed_reasons and reason not in review_reasons:
        return JsonResponse({"error": "Please choose a reason."}, status=400)
    if reason in review_reasons and row.choice not in rules.JUDGED:
        return JsonResponse({"error": "Please choose a reason."}, status=400)

    raw_note = data.get("note")
    note = raw_note.replace("\x00", "").strip()[:game_views.REPORT_NOTE_MAX] if isinstance(raw_note, str) else ""

    report = game_feedback.create_report(request.user, roi, reason, note)
    if report.reason != reason or report.note != note:
        report.reason = reason
        report.note = note
        report.save(update_fields=["reason", "note"])
    morph_game.clear_cache()

    if row.choice == "":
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
            card, focus_label = _question_html(request)
            return JsonResponse({
                "ok": True,
                "reported": True,
                "advance": True,
                "slot": slot,
                "reason": report.get_reason_display(),
                "card": card,
                "focus_label": focus_label,
            })

    return JsonResponse({
        "ok": True,
        "reported": True,
        "advance": False,
        "slot": slot,
        "reason": report.get_reason_display(),
    })


@area_required(GAME_PLAY)
@require_GET
def crop(request, row_id, slot, size):
    """
    Serve one specimen crop belonging to ``request.user``'s own MorphGameAnswer row.
    Verifies ``row.player_id == request.user.pk`` and never accepts a raw beetle UUID from the client.
    """
    row = get_object_or_404(MorphGameAnswer, pk=row_id, player=request.user)
    beetle_id = _row_beetle_id(row, slot)
    if not beetle_id:
        raise Http404("Unknown beetle.")
    roi = Beetles.objects.select_related("image_asset").filter(pk=beetle_id, is_deleted=False).first()
    return _serve_crop(roi, size)


# --- Curator Gold Seed Views ---------------------------------------------------------------------------------------------

@area_required(GAME_ADMIN)
def seed(request):
    """Curator gold-pin seeding workspace."""
    seeded_count = MorphPartConsensus.objects.filter(curator_verified=True).values("beetle_id").distinct().count()
    return render(request, "beetles/morph_seed.html", {"seeded_count": seeded_count})


@area_required(GAME_ADMIN, on_denied="json")
@require_GET
def seed_next(request):
    """Return the next specimen photo for curator gold-pin seeding (JSON)."""
    region = request.GET.get("region", "")
    beetle_id = request.GET.get("beetle_id", "")
    raw_skip = request.GET.get("skip", "")
    skip_ids = [part.strip() for part in raw_skip.split(",") if part.strip()] if raw_skip else ()
    item = morph_game.next_seed_photo(region=region, beetle_id=beetle_id, skip_ids=skip_ids)
    seeded_count = (
        item["seeded_count"]
        if item is not None
        else MorphPartConsensus.objects.filter(curator_verified=True).values("beetle_id").distinct().count()
    )
    return JsonResponse({"seeded_count": seeded_count, "item": item})


@area_required(GAME_ADMIN, on_denied="json")
@require_POST
def seed_save(request):
    """Save curator-verified gold pins for one beetle photo and trigger rescoring."""
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": "Invalid JSON object."}, status=400)
    beetle_id = payload.get("beetle_id")
    pins = payload.get("pins")
    if not beetle_id:
        return JsonResponse({"error": "beetle_id is required."}, status=400)
    try:
        saved = morph_game.save_seed_pins(request.user, beetle_id, pins)
    except Refused:
        return JsonResponse({"error": "Request could not be processed."}, status=400)
    seeded_count = MorphPartConsensus.objects.filter(curator_verified=True).values("beetle_id").distinct().count()
    return JsonResponse({"ok": True, "saved": saved, "seeded_count": seeded_count})


@area_required(GAME_ADMIN)
@require_GET
def seed_crop(request, beetle_id, size):
    """Serve a specimen crop for the Curator Seed tool."""
    roi = get_object_or_404(Beetles.objects.select_related("image_asset"), pk=beetle_id, is_deleted=False)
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
