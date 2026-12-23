"""The pages of the Samples section (docs/samples.md)."""
from django.db.models import Count
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, area_required

from .visible import visible_samples


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def samples(request):
    counts = visible_samples(request.user).aggregate(
        samples=Count("id"), vials=Count("vial__number", distinct=True), names=Count("current__taxon", distinct=True))
    return render(request, "lab/samples.html", {"counts": counts})
