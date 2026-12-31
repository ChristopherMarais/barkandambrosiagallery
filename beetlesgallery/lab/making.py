"""
The table for Excel of a list (table.py). A long one is made by the background worker, while the person who asked for it goes on working.

That one stands only in the cache, under the number of the account and for a day at most: never in a folder, a bucket or the database. Each
person has one, and a new one takes the place of the one before. The page and the worker each write a part of their own, so neither of them
can undo what the other has just written:

    asked   which list it is, and how many samples it had then (the page)
    made    how far it is (the worker, and the page when they have taken it)
    file    the file, and what to write down when it goes to the person (the worker)
"""
import io
import logging
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.http import HttpRequest, JsonResponse, QueryDict
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app import taxonomy_cache
from beetlesgallery.beetles_app.areas import SAMPLES_DOWNLOAD, area_required, has_area

from . import browse, downloads
from .locking import one_moment
from .models import Download
from .table import moment, write_table
from .views import asked_for

logger = logging.getLogger(__name__)

AT_ONCE = 10_000                  # samples that somebody waits for: a table of them takes about a second
A_DAY, A_WHILE = 24 * 60 * 60, 10 * 60   # seconds that the file is kept: until they take it, and after that, for who clicks once more
A_MOMENT = timedelta(seconds=4)   # the worker begins sooner than this, unless it is busy with something else
JUST_NOW = timedelta(seconds=15)  # nobody needs that long from one page to the next, also when everything is slow
LONG = {"waiting": timedelta(hours=1), "making": timedelta(minutes=5)}   # after that nobody is making it any more


def table_of(request, found, site):
    """
    The table of what the list has for this address, with all of its pages: (the file, what to write down when it goes to somebody). `found` is
    asked_for(request), and `site` is where the pages of the samples are.
    """
    asked, visible, rows, _, sort = found
    out = io.BytesIO()
    with one_moment():
        when = moment()
        write_table(out, browse.ordered(rows, sort, asked), rows.count(), site, when)
        about = downloads.about(Download.Kind.TABLE, rows, browse.in_words(asked, visible), request.GET)
    return out.getvalue(), about


# --- The page ---

def later(request, count):
    """
    Let the worker make the table for this address, of so many samples. False where there is no worker, as when developing, or when it cannot be
    reached: then it has to be made at once.
    """
    if not taxonomy_cache._warm_enabled():
        return False
    from .tasks import make_table_task
    whose, address = request.user.pk, downloads.address_of(request.GET)
    there = line(request.user)
    if there and there["address"] == address and there["state"] == "making":
        return True   # they asked twice
    forget(whose)   # also of one that still waits: a job can get lost, for example when a new version of the site starts
    which = get_random_string(12)
    asked = {"which": which, "address": address, "samples": count, "since": timezone.now(), "site": request.build_absolute_uri("/"),
             "zone": timezone.get_current_timezone_name()}
    cache.set(_key("asked", whose), asked, A_DAY)
    if cache.get(_key("asked", whose)) is None:   # a cache that cannot be reached says nothing
        return False
    try:
        make_table_task.apply_async((whose, which), retry=False)
    except Exception:
        logger.warning("Could not queue make_table_task", exc_info=True)
        forget(whose)
        return False
    return True


def line(user):
    """
    What the line about it says to this person: {"state": "making", "waiting" (for another job), "ready" or "failed", "new" (since
    just now), "samples", "address"}. None when there is no table for them, or they took it.
    """
    there = _parts_of(user, "asked", "made")
    if not there:
        return None
    asked, made = there["asked"], there.get("made", {})
    state, since = made.get("state", "waiting"), timezone.now() - made.get("since", asked["since"])
    if state in LONG and since > LONG[state]:
        state = "failed"
    elif state == "waiting" and since < A_MOMENT:
        state = "making"
    return None if state == "taken" else asked | {"state": state, "new": since < JUST_NOW}


def ready(user):
    """The table that is ready for this person, or None: {"data": the file, "about": what to write down, "made_at"}."""
    return _parts_of(user, "asked", "file").get("file")


def taken(user, table):
    """They have it now, so there is nothing more to say about it."""
    _say(user.pk, table["which"], "taken")
    for part in ("asked", "file"):
        cache.touch(_key(part, user.pk), A_WHILE)


def forget(whose):
    cache.delete_many([_key(part, whose) for part in ("asked", "made", "file")])


def _key(part, whose):
    return f"lab_table:{part}:{whose}"


def _parts_of(user, *parts):
    """{a part: what is there} of the table that this person asked for last. Whoever may not download any more has none, and it is thrown away."""
    keys = {_key(part, user.pk): part for part in parts}
    found = {keys[key]: value for key, value in cache.get_many(keys).items()}
    if found and not has_area(user, SAMPLES_DOWNLOAD):
        forget(user.pk)
        return {}
    which = found.get("asked", {}).get("which")
    return {part: value for part, value in found.items() if value["which"] == which}


@never_cache
@area_required(SAMPLES_DOWNLOAD, on_denied="json")
@require_GET
def samples_table_line(request):
    """What the line says now (templates/lab/includes/table_follow.html)."""
    said = line(request.user)
    return JsonResponse({"state": said and said["state"], "line": render_to_string("lab/includes/table_line.html", {"table": said})})


# --- The worker ---

def make(whose, which):
    """Make the table that this account asked for, unless they have asked for another one since."""
    user = get_user_model().objects.filter(pk=whose).first()
    there = user and _parts_of(user, "asked")
    if not there or there["asked"]["which"] != which:
        return
    asked, request = there["asked"], HttpRequest()
    request.user, request.GET = user, QueryDict(asked["address"])
    _say(whose, which, "making")
    try:
        with timezone.override(asked["zone"]):
            data, about = table_of(request, asked_for(request), asked["site"])
    except Exception:
        logger.exception("The table for Excel of account %s stopped", whose)
        _say(whose, which, "failed")
        return
    there = _parts_of(user, "asked")
    if there and there["asked"]["which"] == which:
        cache.set(_key("file", whose), {"which": which, "data": data, "about": about, "made_at": timezone.now()}, A_DAY)
        _say(whose, which, "ready" if cache.has_key(_key("file", whose)) else "failed")   # the cache says nothing when it could not keep it


def _say(whose, which, state):
    cache.set(_key("made", whose), {"which": which, "state": state, "since": timezone.now()}, A_DAY)
