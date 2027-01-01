"""
Small labels for vials, to print and cut by hand (docs/samples.md): the number, a code to scan that opens the vial's page, and where, when
and by whom it was collected. And the address in that code.
"""
from django.conf import settings
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_safe

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, area_required

from . import browse, shown
from .darwin_core import country_code
from .models import Vial, days_in
from .views import asked_for

ACROSS = {"small": 6, "large": 4}     # labels next to each other: what fits on A4, which is narrower than Letter
LINES = {"small": 5, "large": 6}      # of text under the number
MOST = {"small": 456, "large": 396}   # labels on one page of the site: whole sheets of Letter
COPIES = ("1", "2", "3")
ONE_LINE = 16   # letters of a day: "28 Jun-14 Jul 2017" can take two lines


@require_safe
def samples_scanned(request, number):
    """
    The address in the code on a label. Labels stay in vials for decades, so this address must never go away or lead somewhere else. It
    answers the same for every number and everybody: whether there is such a vial, and who may see it, is up to the vial's page.
    """
    return redirect("samples_vial", number=int(number))


def address_on_label(number):
    """In capitals, because a code stores those in fewer and so larger squares. Of the live site, also when somebody prints on staging."""
    site = settings.LIVE_URL if settings.STAGING else settings.SITE_URL
    return f"{site.rstrip('/')}{reverse('samples_scanned', args=[number])}".upper()


def code_for(number):
    """
    The code to scan, as an SVG without a margin: the label leaves the room around it. Error correction L gives the largest squares in the same
    room, and those count most for a phone. Trying all 8 masks takes five times as long, and 1 is the best one for most numbers.
    """
    import segno   # only here: no other page needs it
    code = segno.make(address_on_label(number), error="L", mask=1, micro=False)
    return mark_safe(code.svg_inline(border=0, omitsize=True, svgclass=None, lineclass=None))


def place_on_label(event):
    """
    The largest first, as on the labels of insects: of a long one only the end is cut off, and never the country. The county is only there when
    nothing else says where in the state it is.
    """
    country = "USA" if country_code(event.country) == "US" else event.country
    return ", ".join(dict.fromkeys(filter(None, (country, event.stateProvince, event.locality or event.county))))


def day_on_label(when):
    """"14-28 Jun 2017" and "28 Jun-14 Jul 2017", so that there is more room for the place. Else as everywhere."""
    days = [day.split(" ") for day in shown.day(when).split(" to ")]
    if not days_in(when) or len(days) == 1 or len(days[0]) != len(days[1]) or days[0][-1] != days[1][-1]:   # of two years, or "after the rain"
        return shown.day(when)
    first, last = days
    while first[-1] == last[len(first) - 1]:
        first = first[:-1]
    return f"{' '.join(first)}-{' '.join(last)}"


def label_for(vial, size):
    """What stands on a label. The place gets the lines that the day and the collector leave."""
    when, who = day_on_label(vial.event.eventDate), vial.event.recordedBy
    days = [day if len(day) > ONE_LINE else day.replace(" ", "\N{NO-BREAK SPACE}") for day in when.split(" to ")]   # a line ends between two days, not inside one
    return {"number": vial.number, "code": code_for(vial.number), "place": place_on_label(vial.event), "when": " to ".join(days), "who": who,
            "lines": LINES[size] - (2 if len(when) > ONE_LINE else bool(when)) - bool(who)}


@never_cache
@area_required(SAMPLES_EDIT)
@require_GET
def samples_labels(request):
    """A sheet of labels: for one vial (?vial=12), or for all vials of what the list has for this address."""
    size, copies = request.GET.get("size"), request.GET.get("copies")
    size, copies = size if size in ACROSS else "small", int(copies) if copies in COPIES else 1
    one = None
    if "vial" in request.GET:   # who may edit samples sees every vial
        one = get_object_or_404(Vial, number=browse.a_number(request.GET["vial"]))
        found = [one.number]
    else:
        asked, _, rows, _, _ = asked_for(request)
        if browse.unread_days(asked):   # the list says what is wrong; labels without that filter would be for everything
            return redirect(reverse("samples") + "?" + request.GET.urlencode())
        found = list(rows.values_list("vial__number", flat=True))
    page = Paginator(sorted({*found} - {None}), MOST[size] // copies).get_page(request.GET.get("page"))
    vials = Vial.objects.filter(number__in=page.object_list).select_related("event").order_by("number")
    labels = [label for vial in vials for label in [label_for(vial, size)] * copies]
    here = request.GET.copy()
    for name in ("size", "copies", "page"):
        here.pop(name, None)
    return render(request, "lab/labels.html", {
        "rows": [labels[start:start + ACROSS[size]] for start in range(0, len(labels), ACROSS[size])], "page": page, "one": one,
        "no_vial": found.count(None), "size": size, "sizes": [*ACROSS], "copies": copies, "all_copies": COPIES, "here": here.urlencode()})
