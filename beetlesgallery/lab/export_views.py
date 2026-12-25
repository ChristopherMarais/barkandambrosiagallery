"""Take samples out: as a Darwin Core Archive (darwin_core.py), for the lab's old site (old_site.py), or as a table (table.py)."""
import io
import tempfile

from django.contrib import messages
from django.http import FileResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_DOWNLOAD, SAMPLES_LOAD, area_required

from . import browse, old_site
from .darwin_core import write_archive
from .links import page_of
from .locking import one_moment
from .models import SwitchDay
from .table import in_order, write_table
from .views import asked_for
from .visible import public_samples, visible_samples


def to_take_out(user):
    """
    {"public": samples to share with others, "all": private ones too, for the lab itself}. A sample that was removed is in neither.
    """
    here = visible_samples(user)
    return {"public": public_samples(here), "all": here}


@never_cache
@area_required(SAMPLES_LOAD)
@require_GET
def samples_darwin_core(request):
    which = request.GET.get("samples", "public")
    samples = to_take_out(request.user).get(which)
    if samples is None:
        return HttpResponseBadRequest("Choose the public samples or all samples.")
    day = timezone.localdate()
    # A temporary file that goes away by itself, never in a folder or bucket that others can read
    out = tempfile.TemporaryFile()
    write_archive(out, samples, day=day, with_private=which == "all", site=request.build_absolute_uri("/"))
    out.seek(0)
    return FileResponse(out, as_attachment=True, filename=f"samples_darwin_core_{which}_{day.isoformat()}.zip",
                        content_type="application/zip")


@never_cache
@area_required(SAMPLES_LOAD)
@require_GET
def samples_old_site(request):
    switch_day, day = SwitchDay.objects.first(), timezone.localdate()
    if switch_day is None:
        messages.error(request, "Samples are still entered at the lab's own site, so it has all of them.")
        return redirect("samples_data")
    out = io.TextIOWrapper(tempfile.TemporaryFile(), encoding="utf-8", newline="\n")
    old_site.write(out, visible_samples(request.user, removed=True), since=timezone.localdate(switch_day.since), day=day)
    out.seek(0)
    return FileResponse(out.detach(), as_attachment=True, filename=f"samples_for_the_old_site_{day.isoformat()}.sql",
                        content_type="application/sql")


@never_cache
@area_required(SAMPLES_DOWNLOAD)
@require_GET
def samples_table(request):
    """What the list of samples has for this address, with all of its pages, as a table for Excel."""
    asked, visible, rows, _, sort = asked_for(request)
    if browse.unread_days(asked):   # the list says what is wrong; a file without that filter would have everything
        return redirect(reverse("samples") + "?" + request.GET.urlencode())
    out = tempfile.TemporaryFile()
    with one_moment():
        numbers = list(browse.ordered(rows, sort, asked).values_list("pk", flat=True))
        write_table(out, in_order(visible, numbers), lambda sample: request.build_absolute_uri(page_of(sample)))
    out.seek(0)
    return FileResponse(out, as_attachment=True, filename=f"samples_{timezone.localdate().isoformat()}.xlsx",
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
