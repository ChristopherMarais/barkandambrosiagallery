"""Who took samples out as a file, and when (docs/samples.md, "Downloads"): the note about each, and the page that lists them."""
from django.core.paginator import Paginator
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_DOWNLOADS, area_required, has_area

from .models import Download
from .visible import public_samples

PER_PAGE = 50


def about(kind, samples, searched=(), asked=None):
    """
    What there is to write down about these samples. `searched` and `asked` say what the list was showing, in words (browse.in_words) and as
    it stands in the address.
    """
    count = samples.count()
    return {"kind": str(kind), "samples": count, "private": count - public_samples(samples).count(), "address": address_of(asked) if asked else "",
            "searched": "; ".join(f"{label}: {said}" if said else label for _, label, said in searched)}


def address_of(asked):
    """The address of a list, whatever page of it they were on."""
    asked = asked.copy()
    asked.pop("page", None)
    return asked.urlencode()


def write_down(user, about):
    """The samples that this is about are going to this person as a file now. Every view that sends samples calls this before it answers."""
    return Download.objects.create(by=user, **about)


@never_cache
@area_required(SAMPLES_DOWNLOADS)
@require_GET
def samples_downloads(request):
    found, who = Download.objects.all(), request.GET.get("who")
    people = sorted(found.order_by().values_list("by_name", flat=True).distinct(), key=str.casefold)
    return render(request, "lab/downloads.html", {
        "page": Paginator(found.filter(by_name=who) if who in people else found, PER_PAGE).get_page(request.GET.get("page")),
        "who": who, "people": people, "may_open": has_area(request.user, SAMPLES_BROWSE),
    })
