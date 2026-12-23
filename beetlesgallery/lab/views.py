"""The pages of the Samples section (docs/samples.md)."""
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, area_required

from .visible import visible_samples


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def samples(request):
    counts = visible_samples(request.user).aggregate(
        samples=Count("id"), vials=Count("uffeVialID", distinct=True), names=Count("taxon", distinct=True))
    return render(request, "lab/samples.html", {"counts": counts})


def found(request, **which):
    """The visible samples with this number, or "not found": the same answer as for one this person may not see."""
    if max(which.values()) > 2**31 - 1:   # more than the column can hold
        raise Http404
    rows = list(visible_samples(request.user).filter(**which).order_by("uffeID"))
    if not rows:
        raise Http404
    return rows


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def vial(request, number):
    return render(request, "lab/vial.html", {"number": number, "rows": found(request, uffeVialID=number)})


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def record(request, number):
    sample = found(request, uffeID=number)[0]
    if sample.uffeVialID is not None:
        return redirect(f"{reverse('samples_vial', args=[sample.uffeVialID])}#record-{number}")
    return render(request, "lab/vial.html", {"number": number, "rows": [sample]})
