"""Samples, Data: take samples out, as a Darwin Core Archive (darwin_core.py, docs/samples.md)."""
import tempfile

from django.http import FileResponse, HttpResponseBadRequest
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_LOAD, area_required

from .darwin_core import write_archive
from .visible import public_samples, visible_samples


def to_take_out(user):
    """
    {"public": samples to share with others, "all": private ones too, for the lab itself}. A sample that is no longer at the lab
    is in neither: the lab took it out of its database.
    """
    here = visible_samples(user).filter(gone_since=None)
    return {"public": public_samples(here), "all": here}


@never_cache
@area_required(SAMPLES_LOAD)
@require_GET
def samples_darwin_core(request):
    which = request.GET.get("samples", "public")
    samples = to_take_out(request.user).get(which)
    if samples is None:
        return HttpResponseBadRequest("Choose the public samples or all samples.")
    day = timezone.now().date()
    # A temporary file that goes away by itself, never in a folder or bucket that others can read
    out = tempfile.TemporaryFile()
    write_archive(out, samples, day=day, with_private=which == "all", site=request.build_absolute_uri("/"))
    out.seek(0)
    return FileResponse(out, as_attachment=True, filename=f"samples_darwin_core_{which}_{day.isoformat()}.zip",
                        content_type="application/zip")
