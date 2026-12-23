"""The pages of the Samples section (docs/samples.md)."""
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE, area_required, has_area

from . import browse, shown
from .models import Sample, Update
from .visible import visible_samples

PER_PAGE = 50


def is_public(sample):
    return sample.public_from is not None and sample.public_from <= timezone.now().date()


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def samples(request):
    """The list of samples, with a search box and filters that are all kept in the address."""
    private = has_area(request.user, SAMPLES_PRIVATE)
    visible = visible_samples(request.user)
    asked = browse.read(request.GET)
    if not private:
        asked.pop("private", None)
    sort = request.GET.get("sort", "")
    sort = sort if sort in browse.SORTS else "newest"

    rows, problems = browse.narrow(visible, asked, private)
    if "q" in asked:   # looking through all the text is the slow part: do it once, not for every count and page
        rows = visible.filter(pk__in=list(rows.values_list("pk", flat=True)))
    counts = rows.aggregate(samples=Count("id"), vials=Count("uffeVialID", distinct=True))
    if not counts["samples"] and not asked:
        return render(request, "lab/samples.html", {"nothing_loaded": True})

    page = Paginator(browse.ordered(rows, sort, asked).select_related("taxon"), PER_PAGE).get_page(request.GET.get("page"))
    names = shown.people()
    lines = []
    for sample in page:
        italic, rest = shown.species(sample)
        lines.append({"sample": sample, "italic": italic, "rest": rest, "place": shown.place(sample),
                      "when": shown.when(sample), "collector": shown.collector(sample, names),
                      "host": shown.filled(sample.associatedTaxa), "private": private and not is_public(sample)})

    chips = []
    for name in browse.FILTERS:
        if name in asked:
            without = request.GET.copy()
            without.pop(name, None)
            without.pop("page", None)
            said = "" if name == "private" else asked[name]
            chips.append({"label": browse.LABELS[name], "value": said, "without": without.urlencode()})

    return render(request, "lab/samples.html", {
        "counts": counts, "page": page, "lines": lines, "asked": asked, "chips": chips, "problems": problems,
        "choices": browse.choices(visible, asked), "private": private,
        "sorts": [(key, label) for key, (label, _) in browse.SORTS.items()], "sort": sort,
    })


def found(request, **which):
    """The visible samples with this number, or "not found": the same answer as for one this person may not see."""
    if max(which.values()) > browse.LARGEST:
        raise Http404
    rows = list(visible_samples(request.user).filter(**which).select_related("taxon").order_by("uffeID"))
    if not rows:
        raise Http404
    return rows


def vial_page(request, rows, title):
    """
    What the samples of a vial share on top, and below it each one. A value that is not the same in all of them is shown
    at each, marked. Only the samples this person may see are compared.
    """
    private = has_area(request.user, SAMPLES_PRIVATE)
    names = shown.people()
    shared, differing = [], []
    for label, read in shown.SHARED:
        values = [read(sample, names) for sample in rows]
        if len(set(values)) > 1:
            differing.append((label, values))
        elif values[0]:
            shared.append((label, values[0]))
    beetles = []
    for index, sample in enumerate(rows):
        italic, rest = shown.species(sample)
        beetles.append({
            "sample": sample, "italic": italic, "rest": rest, "private": private and not is_public(sample),
            "said": shown.one_beetle(sample, names, private),
            "differs": [(label, values[index]) for label, values in differing],
            "groups": shown.all_fields(sample, names, private),
        })
    updates = Update.objects.filter(table=Sample.LAB_TABLE, number__in=[sample.uffeID for sample in rows])
    return render(request, "lab/vial.html", {
        "title": title, "vial": rows[0].uffeVialID, "shared": shared, "beetles": beetles,
        "updates": shown.history(updates.order_by("made_at", "id"), names, private),
    })


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def vial(request, number):
    return vial_page(request, found(request, uffeVialID=number), f"Vial {number}")


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def record(request, number):
    rows = found(request, uffeID=number)
    if rows[0].uffeVialID is not None:
        return redirect(f"{reverse('samples_vial', args=[rows[0].uffeVialID])}#record-{number}")
    return vial_page(request, rows, f"Record {number}")
