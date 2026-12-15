"""
The page of Check the Source, the reading game (docs/fact_game.md), and what it posts: the next statement, an answer,
a flag. The game itself is in fact_game.py.

The server builds and remembers each statement (a FactGameAnswer row). Its card carries the id of that row and the
texts to show, nothing else: not the fact, and not whether it is a fact of ours, a settled one or one we made up.
Everything that changes something is a POST from a signed-in player.
"""
from django.http import JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.views.decorators.http import require_POST

from . import fact_game
from .areas import GAME_FLAG, GAME_PLAY, area_required
from .fact_game_rules import JUDGED, SECTIONS
from .knowledge_people import Refused

FOCUS = "fact_game_focus"   # in the session: the kind of fact this player wants to read about, "" for any
GROUP = "fact_game_group"   # in the session (Level 3+): beetle group to focus on, "" for any
GONE = "That one was updated in the meantime. Here is another."


def _focus(request):
    """The kind of fact to ask about. A page that sends one sets it."""
    if "focus" in request.POST:
        request.session[FOCUS] = request.POST["focus"] if request.POST["focus"] in SECTIONS else ""
    if "group" in request.POST:
        request.session[GROUP] = request.POST["group"].strip()[:120]
    return request.session.get(FOCUS, ""), request.session.get(GROUP, "")


def _reading(request):
    return render_to_string("beetles/includes/fact_game_reading.html", fact_game.reading(request.user), request)


def _question(request, note=""):
    """The card with the statement this player answers next, or the one that says there is none."""
    focus, group = _focus(request)
    mode = request.POST.get("mode", "")
    row = fact_game.next_question(request.user, focus, group=group, mode=mode, enforce_unlocks=True)
    context = {"q": fact_game.question(row) if row is not None else None, "note": note,
               "focus": dict(fact_game.FOCUS).get(focus, "")}
    return render_to_string("beetles/includes/fact_game_question.html", context, request)


def _result(request, row):
    return render_to_string("beetles/includes/fact_game_result.html", fact_game.look(row), request)


@area_required(GAME_PLAY)
def page(request):
    unlocks = fact_game.unlocks_for(request.user)
    context = {
        "available": fact_game.available(),
        "focus": request.session.get(FOCUS, ""),
        "group": request.session.get(GROUP, ""),
        "kinds": fact_game.FOCUS,
        "unlocks": unlocks,
        "groups": fact_game.open_groups_for_picker() if unlocks["can_pick_group"] else [],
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
    try:
        if not sent.isdigit() or len(sent) > 15:
            raise fact_game.Gone()
        row, _ = fact_game.answer(request.user, int(sent), request.POST.get("pick", ""), request.POST.get("text", ""),
                                  request.POST.get("seconds"))
    except fact_game.Gone:
        return JsonResponse({"card": _question(request, GONE)})
    except Refused as e:
        return JsonResponse({"error": str(e)}, status=400)
    # A skipped statement shows nothing about itself: straight on to the next one
    card = _result(request, row) if row.choice in JUDGED else _question(request)
    return JsonResponse({"card": card, "reading": _reading(request)})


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
