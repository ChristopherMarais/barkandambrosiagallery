"""
Samples, Data (docs/samples.md): the page, any file that somebody uploads there, and loading a copy of the lab's database. The work is done in
loading.py. A table goes on in table_views.py.
"""
from django.conf import settings
from django.contrib import messages
from django.core.files.uploadhandler import MemoryFileUploadHandler
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app import chunked_upload
from beetlesgallery.beetles_app.areas import SAMPLES_BULK, SAMPLES_DOWNLOADS, SAMPLES_LOAD, area_required, has_area

from . import adding, editing, files, loading, old_site, tables
from .at_the_lab import FIELDS, TABLES
from .export_views import to_take_out
from .models import Load, SwitchDay, Update, days_in
from .visible import visible_samples

MB = 1024 * 1024
ASKED_AT_ONCE = 200   # questions on one page: Django refuses a form with more than a thousand fields
EARLIER = 20   # files of each kind in the lists
FOR = {Load.Kind.COPY: SAMPLES_LOAD, Load.Kind.TABLE: SAMPLES_BULK, Load.Kind.NEW: SAMPLES_BULK}   # who may upload one, and see what came of it
NOT_THEIRS = {True: "This is a copy of the lab's database. To load it, ask an administrator for “Load samples”.",
              False: "This is a table. To edit samples with it, ask an administrator for “Edit many samples”."}


@never_cache
@area_required((SAMPLES_BULK, SAMPLES_LOAD, SAMPLES_DOWNLOADS))
@require_GET
def samples_data(request):
    there = Load.objects.defer("content", "report", "answers")
    loads, edits, adds = (earlier(there.filter(kind=kind), request.user) if has_area(request.user, area) else [] for kind, area in FOR.items())
    waiting = [Q(kind=kind) if kind == Load.Kind.COPY else Q(kind=kind, by=request.user)   # each person has tables of their own
               for kind, area in FOR.items() if has_area(request.user, area)]
    about = {"loads": loads, "edits": edits, "adds": adds,
             "open_loads": there.filter(Q(*waiting, _connector=Q.OR), state__in=Load.OPEN) if waiting else [],
             "max_bytes": settings.MAX_UPLOAD_SIZE_SAMPLES, "max_mb": settings.MAX_UPLOAD_SIZE_SAMPLES // MB, "chunk_bytes": chunked_upload.CHUNK_BYTES,
             "columns_to_edit": tables.TO_EDIT, "columns_to_read": tables.TO_READ, "columns_to_add": adding.columns_in_words(),
             "switch_day": SwitchDay.objects.first()}
    if not has_area(request.user, SAMPLES_LOAD):
        return render(request, "lab/data.html", about)
    here = loading.samples_here()
    return render(request, "lab/data.html", {
        **about, "samples": here["count"], "as_of": day(here["newest"]),
        "take_out": {which: samples.count() for which, samples in to_take_out(request.user).items()}, "can_go_back": editing.can_go_back(),
        "touched": old_site.touched(visible_samples(request.user, removed=True)).count(),
        "staging": settings.STAGING,
    })


def earlier(files, user):
    """
    The last of these files that were loaded or saved: somebody can want to undo one. When the last file of this person could not be used, that
    one too, because its page says why.
    """
    last = files.filter(by=user).first()
    wrong = [last] if last and last.state == Load.State.FAILED else []
    return sorted([*wrong, *files.filter(state__in=(Load.State.LOADED, Load.State.UNDONE))[:EARLIER]], key=lambda load: -load.pk)


class InMemory(MemoryFileUploadHandler):
    """
    Keeps the file off the disk while it comes in: it has the passwords and email addresses of the lab in it, and the folder for
    uploads goes into the backups. One that is too big is not kept at all.
    """
    def handle_raw_input(self, input_data, META, content_length, *args, **kwargs):
        self.activated = content_length <= settings.MAX_UPLOAD_SIZE_SAMPLES + MB   # the form around the file is a part of it


@csrf_exempt   # that check reads the form, so it has to wait until it is said where the file goes: take_file() does it
@area_required((SAMPLES_BULK, SAMPLES_LOAD))
@require_POST
def samples_load_file(request):
    """A copy of the lab's database arrives, or a table with edits or new samples. The answer is the page that says what is in it."""
    request.upload_handlers = [InMemory(request)]
    return take_file(request)


@csrf_protect
def take_file(request):
    file, limit = request.FILES.get("file"), settings.MAX_UPLOAD_SIZE_SAMPLES
    size = file.size if file else int(request.META.get("CONTENT_LENGTH") or 0)
    if size > limit:
        return JsonResponse({"success": False, "error": f"The file must be under {limit // MB} MB."}, status=400)
    if file is None:
        return JsonResponse({"success": False, "error": "Choose a file first."}, status=400)
    is_for_tables = not {"adds", "edits"}.isdisjoint(request.POST)   # the window where they chose it
    try:
        kind, data = files.opened(file.read(), files.A_TABLE if is_for_tables else files.WHAT_TO_CHOOSE)
        is_a_copy = kind in files.COPIES
        if not has_area(request.user, SAMPLES_LOAD if is_a_copy else SAMPLES_BULK):
            raise files.Unknown(NOT_THEIRS[is_a_copy])
        if is_a_copy and editing.entered_here():
            raise loading.Unusable(loading.ENDED)
        if is_a_copy:
            load = loading.receive(file.name, data, request.user, kind)
        else:
            load = (adding if request.POST.get("adds") else tables).receive(file.name, data, request.user)
    except files.Unknown as problem:   # loading.Unusable is one too
        return JsonResponse({"success": False, "error": problem.text}, status=400)
    return JsonResponse({"success": True, "url": load.page})


@never_cache
@area_required(SAMPLES_LOAD)
@require_http_methods(["GET", "POST"])
def samples_load(request, pk):
    """One copy: what loading it would do or did, what somebody has to decide before that, and the buttons to load or discard it."""
    load = get_object_or_404(Load.objects.defer("content").filter(kind=Load.Kind.COPY).select_related("by"), pk=pk)
    if request.method == "POST":
        if request.POST.get("do") == "load":
            answers = {name.removeprefix("answer-"): answer for name, answer in request.POST.items() if name.startswith("answer-")}
            if still_open := loading.say_yes(pk, answers, request.user):
                messages.error(request, f"Nothing is loaded yet: there {'is 1 more question' if still_open == 1 else f'are {still_open} more questions'}.")
        elif request.POST.get("do") == "discard":
            Load.move(pk, Load.OPEN, Load.State.DISCARDED)
        return redirect("samples_load", pk)
    tables = [{"name": table["table"], "label": TABLES[table["table"]].label, "rows": table["rows"],
               "counts": [table[kind] for kind in Update.Kind]} for table in load.report.get("tables", [])]
    questions = load.report.get("questions", []) if load.state == Load.State.CHECKED else []
    return render(request, "lab/load.html", {
        "load": load, "as_of": day(load.report.get("newest")), "tables": tables, "kinds": Update.Kind.labels,
        "nothing_new": not any(count for table in tables for count in table["counts"]),
        "fields": [(FIELDS[name], count) for name, count in load.report.get("fields", [])],
        "questions": sorted(questions, key=lambda one: one["answer"] is not None)[:ASKED_AT_ONCE], "question_count": len(questions),
    })


@never_cache
@area_required(SAMPLES_LOAD)
@require_GET
def samples_load_state(request, pk):
    return state_of([Load.Kind.COPY], pk)


def state_of(kinds, pk):
    """Asked every few seconds by the page of a load that is busy."""
    load = get_object_or_404(Load.objects.only("state", "state_since"), kind__in=kinds, pk=pk)
    return JsonResponse({"state": load.state, "takes_long": load.takes_long})


def day(value):
    """The day in the lab's "2026-05-02 10:00:00", or None."""
    days = days_in((value or "")[:10])
    return days and days[0]
