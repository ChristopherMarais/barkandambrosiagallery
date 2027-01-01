"""
IBBI-AI's calls, for the AI beetles of the grid games (game._ai_beetles), kept in memory.

A grid looks for unvalidated beetles IBBI-AI puts in its group (a sure one, an unsure one, more as the player rises).
Asked in SQL, that joined every prediction and filtered on numbers inside JSON that Postgres can't estimate, so it
collected and sorted every match before taking a dozen: about a third of a second a query on a large collection, and
three or four queries a grid. Predictions only change when they are uploaded, so each process keeps them in memory,
indexed by rank and name, and looks once per grid build whether there are newer ones (refresh). A draw then takes
candidates from memory and checks just those against the beetles the grid may use.

Reading a large collection's predictions takes seconds, and no player waits for that: the grid is built with the calls
that were read last, and the background worker reads the new ones and leaves them in the cache for every process.

What counts as a call is what it always was: at each rank above species, what the model said for that rank
(rank_confidence), or, where it said nothing for it, what its species implies, with the species' confidence; at
species, its species. Any of a beetle's predictions may make the call.
"""
import random
from array import array

from django.core.cache import cache
from django.db.models import Count, Max, QuerySet

from .game_count_later import count_later

RANKS = ("subfamily", "tribe", "genus", "species")
CHUNK = 200   # candidates checked against the grid's pool in one query
KEY = "game:ai-calls:v2"                   # the calls that were read last. Only those: they can take 10 MB
KEY_VERSION = "game:ai-calls:v2:version"   # which ones they are, to know without fetching them
ASKED = "game:ai-calls:asked"              # the worker was asked to read them again
ASK_AGAIN = 10 * 60                        # s: not more often than this, also while predictions are being uploaded
AT_ONCE = 5000                             # so many predictions are read in a moment, without the worker

_calls = {"version": None, "rois": [], "by_name": {}, "by_rank": {}}


def _number(value):
    """A confidence as stored in JSON: a number (never a bool, which Postgres orders apart from numbers), else None."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def call(rank, confidence, said, names):
    """(name, confidence) of one prediction at ``rank``, as game._ai_beetles reads it, or None when it makes none."""
    if rank == "species":
        return names["species"], confidence
    if rank in said:
        at = said[rank]
        if not isinstance(at, dict) or _number(at.get("confidence")) is None:
            return None
        return str(at.get("value") or ""), _number(at.get("confidence"))
    return names[rank], confidence


def _key(rank, name):
    """A name as the calls are looked up by: in any case; a species as its genus and epithet (game.rank_q)."""
    if rank == "species":
        genus, _, species = name.partition(" ")
        return rank, f"{genus} {species}".upper()
    return rank, name.upper()


def _load():
    from .models import ModelPrediction

    rois, where, by_name, by_rank = [], {}, {}, {}
    rows = ModelPrediction.objects.values_list("roi_id", "confidence", "rank_confidence", "taxon__subfamily",
                                               "taxon__tribe", "taxon__genus", "taxon__species")
    for roi_id, confidence, said, subfamily, tribe, genus, species in rows.iterator(chunk_size=5000):
        at = where.setdefault(roi_id, len(rois))
        if at == len(rois):
            rois.append(roi_id)
        names = {"subfamily": subfamily or "", "tribe": tribe or "", "genus": genus or "",
                 "species": f"{genus} {species or ''}" if genus else ""}
        for rank in RANKS:
            made = call(rank, confidence, said if isinstance(said, dict) else {}, names)
            if made is None:
                continue
            name, sure = made
            for key, index in ((_key(rank, name), by_name), (rank, by_rank)):
                index.setdefault(key, []).append((sure, at))
    return rois, _shuffled(by_name), _shuffled(by_rank)


def _shuffled(index):
    """Each list of calls in a random order, once: a draw then reads a stretch of it from a random place."""
    out = {}
    for key, found in index.items():
        random.shuffle(found)
        out[key] = (array("d", (sure for sure, _ in found)), array("l", (at for _, at in found)))
    return out


def _newest():
    """What the predictions are now, in one small query: their number and the newest upload."""
    from .models import ModelPrediction

    found = ModelPrediction.objects.aggregate(n=Count("id"), last=Max("created_at"))
    return found["n"], found["last"]


def _use(kept):
    """Take calls from the cache into this process. False when there are none."""
    if kept is None:
        return False
    version, rois, by_name, by_rank = kept
    _calls.update(version=version, rois=rois, by_name=by_name, by_rank=by_rank)
    return True


def refresh():
    """
    The grid builder calls it per build: newer calls when there are any. New predictions only add beetles to choose
    from, so until the worker has read them the grid is built with the last ones.
    """
    from .tasks import read_game_ai_calls_task

    newest = _newest()
    if newest == _calls["version"]:
        return
    kept = cache.get(KEY_VERSION)
    if kept != newest and (newest[0] <= AT_ONCE or not count_later(read_game_ai_calls_task, ASKED, ASK_AGAIN)):
        read_again()
        return
    if kept is not None and kept != _calls["version"]:
        _use(cache.get(KEY))
    if _calls["version"] is None:   # none at all yet, here or in the cache
        read_again()


def read_again():
    """Read the calls from the database and leave them for every process, unless another one just did."""
    newest = _newest()
    if cache.get(KEY_VERSION) == newest and _use(cache.get(KEY)):
        return
    calls = (newest, *_load())
    cache.set(KEY, calls, None)
    cache.set(KEY_VERSION, newest, None)
    _use(calls)


def draw(pool, rank, value, low, high, n, avoid=()):
    """
    Up to ``n`` ids, in random order, of beetles in ``pool`` (a Beetles queryset, or {id as text: its specimen's name} of
    one already read, game._Pools), none in ``avoid`` (ids, some as text, and game.Specimens), that IBBI-AI puts at
    ``value`` at ``rank`` (at any name when ``value`` is None) with a confidence in [low, high).
    """
    from .game import ID_TEXT, SPECIMEN_NAME, Specimen

    found = _calls["by_name"].get(_key(rank, value)) if value else _calls["by_rank"].get(rank)
    if n <= 0 or not found:
        return []
    confidences, places = found
    rois, avoid = _calls["rois"], set(avoid)
    out, chunk, taken = [], [], set()

    def check():
        usable = pool
        if isinstance(pool, QuerySet):
            usable = dict(pool.filter(id__in=chunk).annotate(text=ID_TEXT, name=SPECIMEN_NAME).values_list("text", "name"))
        for roi in chunk:
            text = str(roi)
            if text in usable and text not in avoid and Specimen(usable[text]) not in avoid:
                out.append(roi)
        chunk.clear()

    # From a random place in the list, which was shuffled once (_shuffled), as far as needed: random like a walk from a
    # random id (game._random_ids), without shuffling thousands of calls for every draw
    start = random.randrange(len(places))
    for step in range(len(places)):
        at = (start + step) % len(places)
        roi = rois[places[at]]
        if not low <= confidences[at] < high or roi in avoid or roi in taken:
            continue
        taken.add(roi)
        chunk.append(roi)
        if len(chunk) >= CHUNK:
            check()
            if len(out) >= n:
                break
    if chunk and len(out) < n:
        check()
    return out[:n]
