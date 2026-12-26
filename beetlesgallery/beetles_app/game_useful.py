"""
The beetles the gallery needs most, in Naming (owner, 26 Dec 2026). The game's part of "Most useful first":
docs/review_order.md says why, review_order.py works the order out every night.

Of the beetles nobody has validated in a batch, GAME_USEFUL_SHARE (2 in a batch of 10) come from the top of that order
and not by chance, each to a player who can help with it:

* everybody: a genus without a validated photo. Its subfamily or its tribe is a step forward too;
* players who name the species of a genus reliably (knows): the pests and the species with few validated photos in it.

The others are picked as before, so a batch is never a row of beetles that are hard to name (#374). Nothing says that a
beetle is one of these before the answer; the review after it says why it matters (why).
"""
import random
from datetime import timedelta

from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from . import game, game_trust, review_order
from .areas import TAXONOMY_BROWSE, has_area
from .game import game_setting
from .models import GameAnswer, GameRound, PlayerSkill, ReviewOrder, Taxon

LOOK = 300   # rows of the order looked at first
WHY = {
    "genus": "This could be the first checked photo of its genus.",
    "none": "This could be the first checked photo of its species.",
    "few": "This could be a species with few checked photos.",
}
WHY_PEST = {
    "none": "This could be a pest without a checked photo.",
    "few": "This could be a pest with few checked photos.",
}


def pick(player, open_pool, n, target):
    """
    Items for a batch in which ``n`` beetles of ``open_pool`` are still to be named: GAME_USEFUL_SHARE of them, or
    fewer when the order has no more for this player. Of the beetles at the top, the ones near ``target`` in difficulty.
    """
    n = share_of(n, game_setting("GAME_USEFUL_SHARE", 0.25))
    if n <= 0:
        return []
    most, focus = n * game_setting("GAME_CANDIDATE_OVERSAMPLE", 6), _in_focus(player)
    gaps, known = _gaps(player, open_pool, most, focus), _species(player, open_pool, most, focus)
    # half of each kind to choose from, or more of one when the other runs short
    half = most // 2
    rows = known[:max(half, most - len(gaps))] + gaps[:max(most - half, most - len(known))]
    marks = {row.roi_id: _mark(row) for row in rows}
    return [{"a": str(roi), "b": None, "check": False, "useful": marks[roi]} for roi in game._pick_near(list(marks), n, target)]


def share_of(n, share):
    """``share`` of ``n`` as a whole number that is right on average, so that a batch of two beetles gets its part too."""
    whole = n * share
    return int(whole) + (random.random() < whole % 1)


def knows(player):
    """The genera whose species this player names reliably (as every Naming expert there does)."""
    skills = PlayerSkill.objects.filter(player=player, rank="species").values_list("branch", "correct", "judged")
    return {genus for genus, correct, judged in skills if game_trust.is_reliable(correct, judged)}


def _in_focus(player):
    """Q for the part of the order in the player's focus, so that it is not searched to the end in vain."""
    focus = game.player_focus(player)
    if not focus:
        return Q()
    genera = Taxon.objects.filter(**{f"{focus[0]}__iexact": focus[1]}).values_list("genus", flat=True)
    return Q(genus__in=set(genera))   # the names, not a subquery: with that the database took 15 times as long


def _gaps(player, open_pool, most, focus):
    """The first beetles of a genus without a validated photo."""
    shown = GameAnswer.objects.filter(mode="classify")
    return _first(Q(new_genus=True) & focus, most, _can_have(player, open_pool, shown))


def _species(player, open_pool, most, focus):
    """The first beetles whose species has few validated photos, in the genera this player knows."""
    genera = knows(player)
    if not genera:
        return []
    named = GameAnswer.objects.filter(mode="classify", skipped=False).exclude(species="")
    few = Q(genus__in=genera, validated__lt=review_order.ENOUGH) & ~Q(species="")
    return _first(few & focus, most, _can_have(player, open_pool, named))


def _can_have(player, open_pool, answers):
    """
    The beetles of ``open_pool`` this player can be shown: none they have had in Naming or still have in a batch, and
    none on which enough others (GAME_PEER_MAX_OTHERS) gave one of these ``answers``: then it is the next one's turn.
    """
    had = GameAnswer.objects.filter(player=player, mode="classify").values("roi_id")
    given = answers.filter(roi=OuterRef("pk")).order_by().values("roi").annotate(n=Count("player", distinct=True))
    enough = given.filter(n__gt=game_setting("GAME_PEER_MAX_OTHERS", 4))
    return open_pool.exclude(game.among(_in_hand(player))).exclude(id__in=had).exclude(Exists(enough))


def _first(kind, most, beetles):
    """
    The first ``most`` rows of the stored order of this ``kind`` (a Q) with one of these ``beetles``. It looks at the top
    of the order (LOOK rows) and goes on only when that is not enough: asked for all at once, the database puts tens of
    thousands of rows in order for every batch.
    """
    found, after, look = [], 0, LOOK
    while len(found) < most:
        places = list(ReviewOrder.objects.filter(kind, place__gt=after).order_by("place").values_list("place", flat=True)[:look])
        if not places:
            break
        rows = review_order.standing().filter(kind, place__gt=after, place__lte=places[-1], roi__in=beetles)
        found += rows.order_by("place")[:most - len(found)]
        if len(places) < look:
            break
        after, look = places[-1], look * 10
    return found


def _in_hand(player):
    """
    The beetles in the player's batches that are not finished. The next batch is built while they answer the current
    one, and without this it would start with the same beetles from the top of the order.
    """
    since = timezone.now() - timedelta(hours=game_setting("GAME_RESUME_HOURS", 12))
    batches = GameRound.objects.filter(player=player, finished_at__isnull=True, started_at__gte=since)
    ids = {str(roi) for roi in game.avoiding.get()}
    for items in batches.values_list("items", flat=True):
        for item in items:
            ids |= game._item_ids(item)
    return ids


def _mark(row):
    """Why this beetle is in the batch, kept with its item for the review (why)."""
    if row.new_genus:
        return {"why": "genus"}
    return {"why": "few" if row.validated else "none", "pest": row.pest == review_order.PEST}


def why(player, item):
    """
    One sentence for the review after the answer, "" for a beetle that was picked as before. "Pest" is a fact, so only
    those who may read the facts (the taxon pages) see that word.
    """
    mark = item.get("useful") or {}
    words = WHY_PEST if mark.get("pest") and has_area(player, TAXONOMY_BROWSE) else WHY
    return words.get(mark.get("why"), "")
