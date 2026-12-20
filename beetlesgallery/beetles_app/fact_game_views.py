"""
The page of Fact Check, the reading game (docs/fact_game.md), and what it posts: the next statement, an answer,
a flag. The game itself is in fact_game.py.

The server builds and remembers each statement (a FactGameAnswer row). Its card carries the id of that row and the
texts to show, nothing else: not the fact, and not whether it is a fact of ours, a settled one or one we made up.
Everything that changes something is a POST from a signed-in player.
"""
from datetime import timedelta

from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import fact_game, game, game_answer_review, game_levels, game_rewards, game_scale, game_views, morph_game
from .areas import GAME_FLAG, GAME_PLAY, area_required
from .fact_game_models import FactGameAnswer
from .fact_game_rules import JUDGED, SECTIONS
from .knowledge_people import Refused
from .models import GamePreference, Taxon

FOCUS = "fact_game_focus"   # in the session: the kind of fact this player wants to read about, "" for any
GROUP = "fact_game_group"   # in the session (Level 3+): beetle group to focus on, "" for any
GONE = "That one was updated in the meantime. Here is another."
SOURCE_OPEN_REQUIRED = "Open the source first before choosing an answer."

_SAFE_REFUSED = {
    "Please pick one of the answers.": "Please pick one of the answers.",
    "Please answer Yes, No, or Skip.": "Please answer Yes, No, or Skip.",
    "Please answer first.": "Please answer first.",
    "There is no fact to flag here.": "There is no fact to flag here.",
    "You already flagged this fact.": "You already flagged this fact.",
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


def _safe_refused(exc, default="Unable to process your request."):
    """Return only a hardcoded user-facing string for known Refused validation messages."""
    raw = str(exc)
    if raw in _SAFE_REFUSED:
        return _SAFE_REFUSED[raw]
    if raw.startswith("Please keep it under"):
        return "Please keep your comment shorter."
    return default


def _fact_check_locked(info):
    """Defensive server-side perk gate: activates automatically once game_levels.FACT_CHECK is defined."""
    fact_perk = getattr(game_levels, "FACT_CHECK", None)
    return bool(fact_perk is not None and fact_perk not in info["perks"])


def _sync_group_preference(user, raw, info):
    """Sync a Fact Check taxon selection with the player's GamePreference focus when that rank is unlocked."""
    has_any_focus_perk = any(perk in info["perks"] for perk in game_levels.FOCUS_PERK.values())
    if not raw:
        if has_any_focus_perk:
            GamePreference.objects.filter(player=user).update(focus_rank="", focus_value="")
        return ""
    rank, _, value = raw.partition(":")
    if rank not in game_levels.FOCUS_PERK or not value:
        return raw
    canonical = Taxon.objects.filter(game.COMPLETE_TAXON, **{f"{rank}__iexact": value}).values_list(rank, flat=True).first()
    if canonical:
        raw = f"{rank}:{canonical}"
        if game_levels.FOCUS_PERK[rank] in info["perks"]:
            GamePreference.objects.update_or_create(
                player=user,
                defaults={"focus_rank": rank, "focus_value": canonical},
            )
    return raw


def _focus(request, info=None):
    """The kind of fact and taxon focus to ask about. Follows GamePreference focus and updates it when changed."""
    if info is None:
        info = game_levels.for_player(request.user)
    if "focus" in request.POST:
        request.session[FOCUS] = request.POST["focus"] if request.POST["focus"] in SECTIONS else ""
    if "group" in request.POST:
        raw = _sync_group_preference(request.user, request.POST["group"].strip()[:120], info)
        request.session[GROUP] = raw
        return request.session.get(FOCUS, ""), raw

    saved = fact_game.player_focus_group(request.user, info=info)
    if saved:
        request.session[GROUP] = saved
        return request.session.get(FOCUS, ""), saved

    sess_group = request.session.get(GROUP, "")
    if sess_group:
        sess_rank = sess_group.partition(":")[0]
        # If the player's level unlocks GamePreference focus at this rank, clearing Focus elsewhere clears it here too.
        if sess_rank in game_levels.FOCUS_PERK and game_levels.FOCUS_PERK[sess_rank] in info["perks"]:
            request.session[GROUP] = ""
            sess_group = ""
    return request.session.get(FOCUS, ""), sess_group


def _reading(request):
    return render_to_string("beetles/includes/fact_game_reading.html", fact_game.reading(request.user), request)


def _question(request, note="", info=None, focus=None, group=None, unlocks=None, index=None):
    """The card with the statement this player answers next, or the one that says there is none."""
    if info is None:
        info = game_levels.for_player(request.user)
    if focus is None or group is None:
        focus, group = _focus(request, info=info)
    if unlocks is None:
        unlocks = fact_game.unlocks_for(request.user, info=info)
    effective_focus = focus if focus in unlocks["unlocked_sections"] else ""
    effective_group = group if unlocks["can_pick_group"] else ""
    row = fact_game.next_question(
        request.user,
        effective_focus,
        group=effective_group,
        enforce_unlocks=True,
        info=info,
        unlocks=unlocks,
        index=index,
    )
    group_label = ""
    if row is None and effective_group:
        group_label = dict(fact_game.open_groups_for_picker()).get(effective_group) or fact_game.group_label(effective_group)
    context = {"q": fact_game.question(row) if row is not None else None, "note": note,
               "focus": dict(fact_game.FOCUS).get(effective_focus, ""), "group": group_label}
    return render_to_string("beetles/includes/fact_game_question.html", context, request)


def _result(request, row):
    return render_to_string("beetles/includes/fact_game_result.html", fact_game.look(row), request)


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


def _orient_url():
    """Defensively resolve Orientation mode URL when present (activates automatically with Orientation)."""
    try:
        url = reverse("orient_game")
    except NoReverseMatch:
        return ""
    try:
        from . import orient_game

        if hasattr(orient_game, "available") and not orient_game.available():
            return ""
    except ImportError:
        pass
    return url


@area_required(GAME_PLAY)
def page(request):
    info = game_levels.for_player(request.user)
    if _fact_check_locked(info):
        return redirect("game_unlocks")
    unlocks = fact_game.unlocks_for(request.user, info=info)
    focus, group = _focus(request, info=info)
    if focus not in unlocks["unlocked_sections"]:
        focus = ""
    if not unlocks["can_pick_group"]:
        group = ""
    index = fact_game._Index()
    is_available = bool(index)
    groups = list(fact_game.open_groups_for_picker()) if unlocks["can_pick_group"] else []
    if group and group not in {s for s, _ in groups}:
        label = fact_game.group_label(group)
        if label:
            groups.insert(0, (group, label))
    active_rank, _, active_value = group.partition(":") if group else ("", "", "")
    focus_label = dict(fact_game.FOCUS).get(focus, "")
    group_short = active_value
    focus_summary = " \u00b7 ".join(p for p in (group_short, focus_label) if p)
    available_games = set(game_levels.games(info["perks"]))
    choose_game = game_levels.CHOOSE_GAME in info["perks"]
    play_modes = [
        {"key": g, "name": game_levels.GAME_NAMES[g], "unlocked": g in available_games,
         "level": game_levels.game_level(g)}
        for g in game_levels.GAMES
    ]
    prog = game_rewards.progress(request.user)
    prog_payload = _progress_payload(prog)
    initial_card = (
        _question(request, info=info, focus=focus, group=group, unlocks=unlocks, index=index)
        if is_available
        else ""
    )
    context = {
        "available": is_available,
        "initial_card": initial_card,
        "level_pct": round(info["progress"] * 100),
        "today_done": prog["today"],
        "today_goal": prog["goal"],
        "goal_met": prog["goal_met"],
        "streak": prog["streak"],
        "streak_step": game_scale.streak_step(prog["streak"]),
        "progress_chip": prog_payload,
        "orient_url": _orient_url(),
        "morph_on": morph_game.available(),
        "focus": focus,
        "group": group,
        "focus_summary": focus_summary,
        "active_focus": {"rank": active_rank, "value": active_value} if active_rank in game_levels.FOCUS_PERK and active_value else None,
        "kinds": fact_game.FOCUS,
        "unlocks": unlocks,
        "groups": groups,
        "play_modes": play_modes,
        "choose_game": choose_game,
        "choose_game_level": game_levels.perk_level(game_levels.CHOOSE_GAME),
        "tour": request.GET.get("tour") == "1",
        "report_tip": False,
        **fact_game.reading(request.user),
    }
    return render(request, "beetles/fact_game.html", context)


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def next_question(request):
    info = game_levels.for_player(request.user)
    if _fact_check_locked(info):
        return JsonResponse({"error": "Fact Check is not unlocked yet."}, status=403)
    return JsonResponse({"card": _question(request, info=info)})


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def answer(request):
    """One answer to one statement. Sent a second time, it gives the first result again and scores nothing."""
    info = game_levels.for_player(request.user)
    if _fact_check_locked(info):
        return JsonResponse({"error": "Fact Check is not unlocked yet."}, status=403)
    sent = request.POST.get("id", "")
    pick = request.POST.get("pick", "")
    Choice = FactGameAnswer.Choice
    actual_skip = pick in (Choice.SKIP, Choice.NO_ACCESS)
    is_skip = actual_skip or pick == ""
    source_opened = request.POST.get("source_opened")
    if not actual_skip and source_opened is not None and source_opened.strip() != "1":
        if sent.isdigit() and len(sent) <= 15:
            pending_row = (
                FactGameAnswer.objects.filter(pk=int(sent), player=request.user)
                .only("pk", "source_shown", "choice")
                .first()
            )
            if pending_row is not None and pending_row.source_shown and not pending_row.choice:
                return JsonResponse(
                    {"ok": False, "error": SOURCE_OPEN_REQUIRED, "requires_source": True},
                    status=400,
                )
    before = None if is_skip else game_rewards.progress(request.user)
    had_fact_badges = None if is_skip else game_rewards._fact_badges(request.user)
    try:
        if not sent.isdigit() or len(sent) > 15:
            raise fact_game.Gone()
        row, fresh = fact_game.answer(request.user, int(sent), pick, request.POST.get("text", ""),
                                      request.POST.get("seconds"))
    except fact_game.Gone:
        return JsonResponse({"card": _question(request, GONE, info=info)})
    except Refused as e:
        return JsonResponse({"error": _safe_refused(e, "Please pick one of the answers.")}, status=400)
    # A skipped statement shows nothing about itself: straight on to the next one
    looked = fact_game.look(row) if row.choice in JUDGED else None
    card = (
        render_to_string("beetles/includes/fact_game_result.html", looked, request)
        if looked is not None
        else _question(request, info=info)
    )
    events = []
    progress_payload = None
    points_val = round(float(row.points or 0.0), 2) if row.choice in JUDGED else None
    celebrate = None
    if fresh and row.choice in JUDGED and before is not None:
        now = game_rewards.progress(request.user)
        progress_payload = _progress_payload(now)
        events = game_rewards.play_events(
            request.user, before, now=now, answered_at=row.answered_at, source="fact",
        )
        events += game_views._late_level_events(request.user, before, events, now["level"], now=now)
        seen_badges = {e.get("title") for e in events if e.get("kind") == "badge"}
        gained_badges = game_rewards._fact_badges(request.user) - (had_fact_badges or set())
        today_date = timezone.localdate()
        needs_full_badges = (
            (now["goal_met"] and not before["goal_met"])
            or (before["today"] < 200 <= now["today"])
            or (before["next"] is not None and now["next"] is None)
            or (today_date.month == 2 and today_date.day == 29 and before["today"] == 0)
        )
        if needs_full_badges and row.answered_at is not None:
            had_ts = game_rewards.earned_badges(request.user, before=row.answered_at)
            have_ts = game_rewards.earned_badges(request.user, before=row.answered_at + timedelta(microseconds=1))
            gained_badges |= {
                k for k in (have_ts - had_ts)
                if game_rewards.BADGES.get(k, (None, None, None, False))[3]
            }
            if before["next"] is not None and now["next"] is None:
                gained_badges.add("king")
        for key, (name, how, icon, _) in game_rewards.BADGES.items():
            if key in gained_badges and name not in seen_badges:
                tier = game_rewards.badge_tier(key)
                events.append({
                    "kind": "badge",
                    "title": name,
                    "text": how,
                    "icon": icon,
                    "tier": tier,
                    "colour": game_rewards.BADGE_HEX[tier],
                })
        if row.right is not False and row.proof is not False:
            is_reader_settled = row.settled == fact_game.rules.READERS
            is_verified_win = (
                bool(row.right is True or row.proof is True)
                and not is_reader_settled
            )
            agr_score = looked.get("agreement_score") if looked else None
            agrees_with_players = bool(
                (is_reader_settled and row.right is True)
                or (not is_verified_win and agr_score is not None and agr_score > 0.5)
            )
            celebrate = game_answer_review.celebrate_points(
                points_val,
                verified=is_verified_win,
                complete=True,
                players=agrees_with_players,
            )
    payload = {"card": card, "reading": _reading(request), "events": events, "celebrate": celebrate}
    if points_val is not None:
        payload["points"] = points_val
    if progress_payload is not None:
        payload["progress"] = progress_payload
    return JsonResponse(payload)


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def flag(request):
    """"Flag this fact" on a result card: a "Question this" vote on the fact's page, with why."""
    info = game_levels.for_player(request.user)
    if _fact_check_locked(info):
        return JsonResponse({"error": "Fact Check is not unlocked yet."}, status=403)
    sent = request.POST.get("id", "")
    try:
        row = fact_game.flag(request.user, int(sent) if sent.isdigit() and len(sent) <= 15 else 0,
                             request.POST.get("reason", ""), request.POST.get("text", ""))
    except Refused as e:
        return JsonResponse({"error": _safe_refused(e, "Unable to submit flag.")}, status=400)
    return JsonResponse({
        "ok": True,
        "flag": render_to_string(
            "beetles/includes/fact_game_flagged.html",
            {"species": fact_game.species_link(row)},
            request,
        ),
    })
