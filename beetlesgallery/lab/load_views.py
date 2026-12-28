"""Samples, Data: the page, and loading a copy of the lab's database from it (docs/samples.md). The work is done in loading.py."""
from django.conf import settings
from django.contrib import messages
from django.core.files.uploadhandler import MemoryFileUploadHandler
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app import chunked_upload
from beetlesgallery.beetles_app.areas import SAMPLES_LOAD, area_required

from . import editing, files, loading, old_site
from .at_the_lab import FIELDS, TABLES
from .export_views import to_take_out
from .models import Load, SwitchDay, Update, days_in
from .visible import visible_samples

MB = 1024 * 1024
ASKED_AT_ONCE = 200   # questions on one page: Django refuses a form with more than a thousand fields


@never_cache
@area_required(SAMPLES_LOAD)
@require_GET
def samples_data(request):
    loads = list(Load.objects.defer("content", "report", "answers").select_related("by")[:20])
    switch_day = SwitchDay.objects.select_related("by").first()
    here = loading.samples_here()
    return render(request, "lab/data.html", {
        "samples": here["count"], "as_of": day(here["newest"]),
        "loads": loads, "open_load": next((load for load in loads if load.state in Load.OPEN), None),
        "take_out": {which: samples.count() for which, samples in to_take_out(request.user).items()},
        "switch_day": switch_day, "can_go_back": editing.can_go_back(),
        "touched": old_site.touched(visible_samples(request.user, removed=True)).count(),
        "staging": settings.STAGING, "max_bytes": settings.MAX_UPLOAD_SIZE_SAMPLES,
        "max_mb": settings.MAX_UPLOAD_SIZE_SAMPLES // MB, "chunk_bytes": chunked_upload.CHUNK_BYTES,
    })


class InMemory(MemoryFileUploadHandler):
    """
    Keeps the file off the disk while it comes in: it has the passwords and email addresses of the lab in it, and the folder for
    uploads goes into the backups. One that is too big is not kept at all.
    """
    def handle_raw_input(self, input_data, META, content_length, *args, **kwargs):
        self.activated = content_length <= settings.MAX_UPLOAD_SIZE_SAMPLES + MB   # the form around the file is a part of it


@csrf_exempt   # that check reads the form, so it has to wait until it is said where the file goes: take_file() does it
@area_required(SAMPLES_LOAD)
@require_POST
def samples_load_file(request):
    """A copy of the lab's database arrives. The answer is the page that says what is in it."""
    request.upload_handlers = [InMemory(request)]
    return take_file(request)


@csrf_protect
def take_file(request):
    if editing.entered_here():
        return JsonResponse({"success": False, "error": loading.ENDED}, status=400)
    file, limit = request.FILES.get("file"), settings.MAX_UPLOAD_SIZE_SAMPLES
    size = file.size if file else int(request.META.get("CONTENT_LENGTH") or 0)
    if size > limit:
        return JsonResponse({"success": False, "error": f"The file must be under {limit // MB} MB."}, status=400)
    if file is None:
        return JsonResponse({"success": False, "error": "Choose a file first."}, status=400)
    try:
        kind, data = files.opened(file.read())
        load = loading.receive(file.name, data, request.user, kind)
    except (files.Unknown, loading.Unusable) as problem:
        return JsonResponse({"success": False, "error": str(problem)}, status=400)
    return JsonResponse({"success": True, "url": reverse("samples_load", args=[load.pk])})


@never_cache
@area_required(SAMPLES_LOAD)
@require_http_methods(["GET", "POST"])
def samples_load(request, pk):
    """One load: what it would do or did, what somebody has to decide before that, and the buttons to load or discard it."""
    if request.method == "POST":
        if request.POST.get("do") == "load":
            answers = {name.removeprefix("answer-"): answer for name, answer in request.POST.items() if name.startswith("answer-")}
            if still_open := loading.say_yes(pk, answers, request.user):
                messages.error(request, f"Nothing is loaded yet: there {'is 1 more question' if still_open == 1 else f'are {still_open} more questions'}.")
        elif request.POST.get("do") == "discard":
            Load.move(pk, Load.OPEN, Load.State.DISCARDED)
        return redirect("samples_load", pk)
    load = get_object_or_404(Load.objects.defer("content").select_related("by"), pk=pk)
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
    """Asked every few seconds by the page of a load that is busy."""
    load = get_object_or_404(Load.objects.only("state", "state_since"), pk=pk)
    return JsonResponse({"state": load.state, "takes_long": load.takes_long})


def day(value):
    """The day in the lab's "2026-05-02 10:00:00", or None."""
    days = days_in((value or "")[:10])
    return days and days[0]
