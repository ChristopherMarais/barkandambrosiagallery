"""
The page of Fact Check, the reading game (docs/fact_game.md), and what it posts: the next statement, an answer,
a flag. The game itself is in fact_game.py.

The server builds and remembers each statement (a FactGameAnswer row). Its card carries the id of that row and the
texts to show, nothing else: not the fact, and not whether it is a fact of ours, a settled one or one we made up.
Everything that changes something is a POST from a signed-in player.
"""
from django.http import JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.views.decorators.http import require_POST

from . import fact_game, game, game_levels, game_rewards
from .areas import GAME_FLAG, GAME_PLAY, area_required
from .fact_game_models import FactGameAnswer
from .fact_game_rules import JUDGED, SECTIONS
from .knowledge_people import Refused
from .models import GamePreference, Taxon

FOCUS = "fact_game_focus"                      # in the session: the kind of fact this player wants to read about, "" for any
GROUP = "fact_game_group"                      # in the session (Level 3+): beetle group to focus on, "" for any
SUBMODE = "fact_game_submode"                  # in the session: "" (All), "verify", or "spot"
SKIPPED_SOURCES = "fact_game_skipped_sources"  # in the session: source_ids skipped during this session (capped at 200)
MAX_SKIPPED_SOURCES = 200
GONE = "That one was updated in the meantime. Here is another."


def _sync_group_preference(user, raw, info):
    """Sync a Fact Check taxon selection with the player's GamePreference focus when that rank is unlocked."""
    if not raw:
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


def _submode(request):
    """The selected Fact Check sub-mode in the session: '' (All), 'verify', or 'spot'."""
    if "submode" in request.POST:
        raw = request.POST.get("submode", "").strip()
        request.session[SUBMODE] = raw if raw in fact_game.SUBMODES else ""
    saved = request.session.get(SUBMODE, "")
    return saved if saved in fact_game.SUBMODES else ""


def _skipped_sources(request):
    raw = request.session.get(SKIPPED_SOURCES)
    return [str(s) for s in raw if s] if isinstance(raw, list) else []


def _record_skipped_source(request, source_id):
    if not source_id:
        return
    seen = _skipped_sources(request)
    if source_id in seen:
        seen.remove(source_id)
    seen.append(source_id)
    if len(seen) > MAX_SKIPPED_SOURCES:
        seen = seen[-MAX_SKIPPED_SOURCES:]
    request.session[SKIPPED_SOURCES] = seen


def _reading(request):
    return render_to_string("beetles/includes/fact_game_reading.html", fact_game.reading(request.user), request)


def _question(request, note=""):
    """The card with the statement this player answers next, or the one that says there is none."""
    info = game_levels.for_player(request.user)
    focus, group = _focus(request, info=info)
    submode = _submode(request)
    unlocks = fact_game.unlocks_for(request.user, info=info)
    effective_focus = focus if focus in unlocks["unlocked_sections"] else ""
    effective_group = group if unlocks["can_pick_group"] else ""
    row = fact_game.next_question(
        request.user,
        effective_focus,
        group=effective_group,
        enforce_unlocks=True,
        submode=submode,
        extra_closed=_skipped_sources(request),
        info=info,
    )
    group_label = ""
    if row is None and effective_group:
        group_label = dict(fact_game.open_groups_for_picker()).get(effective_group) or fact_game.group_label(effective_group)
    context = {"q": fact_game.question(row) if row is not None else None, "note": note,
               "focus": dict(fact_game.FOCUS).get(effective_focus, ""), "group": group_label}
    return render_to_string("beetles/includes/fact_game_question.html", context, request)


def _result(request, row):
    return render_to_string("beetles/includes/fact_game_result.html", fact_game.look(row), request)


@area_required(GAME_PLAY)
def page(request):
    info = game_levels.for_player(request.user)
    unlocks = fact_game.unlocks_for(request.user, info=info)
    focus, group = _focus(request, info=info)
    submode = _submode(request)
    if focus not in unlocks["unlocked_sections"]:
        focus = ""
    if not unlocks["can_pick_group"]:
        group = ""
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
    context = {
        "available": fact_game.available(),
        "focus": focus,
        "group": group,
        "submode": submode,
        "focus_summary": focus_summary,
        "active_focus": {"rank": active_rank, "value": active_value} if active_rank in game_levels.FOCUS_PERK and active_value else None,
        "kinds": fact_game.FOCUS,
        "unlocks": unlocks,
        "groups": groups,
        "play_modes": play_modes,
        "choose_game": choose_game,
        "choose_game_level": game_levels.perk_level(game_levels.CHOOSE_GAME),
        **fact_game.reading(request.user),
    }
    return render(request, "beetles/fact_game.html", context)


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def next_question(request):
    return JsonResponse({"card": _question(request)})


@area_required(GAME_PLAY, on_denied="json")
@require_POST
def answer(request):
    """One answer to one statement. Sent a second time, it gives the first result again and scores nothing."""
    sent = request.POST.get("id", "")
    pick = request.POST.get("pick", "")
    Choice = FactGameAnswer.Choice
    is_skip = pick in (Choice.SKIP, Choice.NO_ACCESS, "")
    before = None if is_skip else game_rewards.progress(request.user)
    had_badges = None if is_skip else game_rewards.earned_badges(request.user)
    try:
        if not sent.isdigit() or len(sent) > 15:
            raise fact_game.Gone()
        row, fresh = fact_game.answer(request.user, int(sent), pick, request.POST.get("text", ""),
                                      request.POST.get("seconds"))
    except fact_game.Gone:
        return JsonResponse({"card": _question(request, GONE)})
    except Refused as e:
        return JsonResponse({"error": str(e)}, status=400)
    if fresh and row.choice == Choice.SKIP and row.source_shown:
        _record_skipped_source(request, row.source_id)
    # A skipped statement shows nothing about itself: straight on to the next one
    card = _result(request, row) if row.choice in JUDGED else _question(request)
    events = []
    if fresh and row.choice in JUDGED and before is not None:
        events = game_rewards.play_events(request.user, before)
        seen_badges = {e.get("title") for e in events if e.get("kind") == "badge"}
        now_badges = game_rewards.earned_badges(request.user)
        for key, (name, how, icon, _) in game_rewards.BADGES.items():
            if key in now_badges and key not in had_badges and name not in seen_badges:
                tier = game_rewards.badge_tier(key)
                events.append({
                    "kind": "badge",
                    "title": name,
                    "text": how,
                    "icon": icon,
                    "tier": tier,
                    "colour": game_rewards.BADGE_HEX[tier],
                })
    return JsonResponse({"card": card, "reading": _reading(request), "events": events})


@area_required(GAME_FLAG, on_denied="json")
@require_POST
def flag(request):
    """"Flag this fact" on a result card: a "Question this" vote on the fact's page, with why."""
    sent = request.POST.get("id", "")
    try:
        row = fact_game.flag(request.user, int(sent) if sent.isdigit() and len(sent) <= 15 else 0,
                             request.POST.get("reason", ""), request.POST.get("text", ""))
    except Refused as e:
        return JsonResponse({"error": str(e)}, status=400)
    return JsonResponse({"flag": render_to_string("beetles/includes/fact_game_flagged.html", {"species": fact_game.species_link(row)}, request)})
