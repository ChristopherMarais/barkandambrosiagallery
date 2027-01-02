"""Take samples out: as a Darwin Core Archive (darwin_core.py), for the lab's old site (old_site.py), or as a table (table.py)."""
import io
import tempfile
from urllib.parse import urlsplit

from django.contrib import messages
from django.http import FileResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BULK, SAMPLES_DOWNLOAD, SAMPLES_LOAD, area_required, area_switch

from . import adding, browse, downloads, making, old_site
from .darwin_core import write_archive
from .models import Download
from .table import write_empty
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
    downloads.write_down(request.user, downloads.about(Download.Kind(which), samples))
    out.seek(0)
    return FileResponse(out, as_attachment=True, filename=f"samples_darwin_core_{which}_{day.isoformat()}.zip",
                        content_type="application/zip")


@never_cache
@area_required(SAMPLES_LOAD)
@require_GET
def samples_old_site(request):
    out, day = io.TextIOWrapper(tempfile.TemporaryFile(), encoding="utf-8", newline="\n"), timezone.localdate()
    samples = visible_samples(request.user, removed=True)
    if not old_site.write(out, samples, day=day):
        messages.error(request, "Nothing was edited here that the lab's old site does not have.")
        return redirect("samples_data")
    downloads.write_down(request.user, downloads.about(Download.Kind.OLD_SITE, old_site.touched(samples)))
    out.seek(0)
    return FileResponse(out.detach(), as_attachment=True, filename=f"samples_for_the_old_site_{day.isoformat()}.sql",
                        content_type="application/sql")


@never_cache
@area_required(SAMPLES_DOWNLOAD)
@require_GET
def samples_table(request):
    """What the list of samples has for this address, with all of its pages, as a table for Excel. A long one is made by the worker (making.py)."""
    found = asked_for(request)
    asked, _, rows, _, _ = found
    if browse.unread_days(asked):   # the list says what is wrong; a file without that filter would have everything
        return redirect(reverse("samples") + "?" + request.GET.urlencode())
    if (count := rows.count()) > making.AT_ONCE and making.later(request, count):
        return redirect(where_the_line_is(request))
    data, about = making.table_of(request, found, request.build_absolute_uri("/"))
    downloads.write_down(request.user, about)
    return table_for_excel(data, timezone.now())


def where_the_line_is(request):
    """The page that they came from, if it says how far their table is, or else the list."""
    came_from = request.META.get("HTTP_REFERER", "")
    if url_has_allowed_host_and_scheme(came_from, {request.get_host()}) and urlsplit(came_from).path in (reverse("samples"), reverse("samples_data")):
        return came_from
    return reverse("samples") + "?" + request.GET.urlencode()


@never_cache
@area_switch(SAMPLES_DOWNLOAD)
def samples_table_made(request):
    """The table that the worker has made for this person. Whoever may not have it any more gets nothing, and it is thrown away (making.py)."""
    return send_what_is_made(request, making.ready(request.user))


@area_required(SAMPLES_DOWNLOAD)
@require_GET
def send_what_is_made(request, table):
    if table is None:
        messages.error(request, "This table is not kept any more. Please download it again.")
        return redirect("samples")
    downloads.write_down(request.user, table["about"])
    making.taken(request.user, table)
    return table_for_excel(table["data"], table["made_at"])


@never_cache
@area_required(SAMPLES_BULK)
@require_GET
def samples_empty_table(request):
    """The table that people fill in for new samples, and upload on Data."""
    out = io.BytesIO()
    write_empty(out, {column: adding.ABOUT[column] for column in adding.columns_to_fill_in()})
    return for_excel(out, "new_samples.xlsx")


def table_for_excel(data, made_at):
    return for_excel(io.BytesIO(data), f"samples_{timezone.localdate(made_at).isoformat()}.xlsx")


def for_excel(out, name):
    out.seek(0)
    return FileResponse(out, as_attachment=True, filename=name, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
