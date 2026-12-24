"""The pages of the Samples section (docs/samples.md)."""
from itertools import groupby

from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE, TAXONOMY_BROWSE, area_required, has_area

from . import browse, shown
from .at_the_lab import RECORDS
from .models import Identification, Row, Update
from .visible import visible_samples

PER_PAGE = 50
OTHER_VIALS = 20   # of the same collecting event, on the page of a vial; the list has all of them


def with_everything(samples):
    """With the vial, where it is from, and what each is said to be, so that a page takes a fixed number of queries."""
    return samples.select_related("vial__event", "vial__project", "current__taxon")


def read(samples):
    """
    The samples of with_everything. Django leaves `current` unset where there is no identification, and then each such
    sample would ask the database again: say that there is none.
    """
    rows = list(samples)
    for sample in rows:
        sample.__dict__.setdefault("current", None)
    return rows


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def samples(request):
    """The list of samples, with a search box and filters that are all kept in the address."""
    private = has_area(request.user, SAMPLES_PRIVATE)
    link = has_area(request.user, TAXONOMY_BROWSE)
    visible = visible_samples(request.user)
    asked = browse.read(request.GET)
    if not private:
        asked.pop("private", None)
    sort = request.GET.get("sort", "")
    sort = sort if sort in browse.SORTS else "newest"

    rows, problems = browse.narrow(visible, asked, visible, private)
    if asked:   # searching and filtering is the slow part: do it once, then count and page what it found
        found_here = list(rows.values_list("pk", "vial__number"))
        rows = visible.filter(pk__in=[pk for pk, _ in found_here])
        counts = {"samples": len(found_here), "vials": len({number for _, number in found_here} - {None})}
    else:
        counts = rows.aggregate(samples=Count("id"), vials=Count("vial__number", distinct=True))
        if not counts["samples"]:
            return render(request, "lab/samples.html", {"nothing_loaded": True})

    # First which ones are on the page, then everything about those: sorting whole rows is three times as slow
    pages = Paginator(browse.ordered(rows, sort, asked).values_list("pk", flat=True), PER_PAGE)
    pages.count = counts["samples"]   # counted already
    page = pages.get_page(request.GET.get("page"))
    here = list(page.object_list)
    by_number = {sample.pk: sample for sample in read(with_everything(visible.filter(pk__in=here)))}
    lines = [{"sample": sample, "name": shown.species(sample.current, link), "place": shown.place(sample.vial.event),
              "when": shown.day(sample.vial.event.eventDate), "private": private and not sample.vial.is_public}
             for sample in (by_number[pk] for pk in here)]

    offered = browse.choices(visible, asked)
    chips = []
    for name in browse.FILTERS:
        if name in asked:
            without = request.GET.copy()
            without.pop(name, None)
            without.pop("page", None)
            said = "" if name == "private" else asked[name]
            if name == "project":
                said = dict(offered[name]).get(said, said)
            elif name == "identification":
                said = browse.IDENTIFICATION.get(said, said)
            elif name == "event":
                of_it = visible.filter(pk=browse.a_number(said)).select_related("vial__event").first()
                event = of_it and of_it.vial.event
                said = event and ", ".join(filter(None, (event.locality or event.country, shown.day(event.eventDate))))
            chips.append({"label": browse.LABELS[name], "value": said, "without": without.urlencode()})

    return render(request, "lab/samples.html", {
        "counts": counts, "page": page, "lines": lines, "asked": asked, "chips": chips, "problems": problems,
        "choices": offered, "private": private,
        "sorts": [(key, label) for key, (label, _) in browse.SORTS.items()], "sort": sort,
    })


def found(request, **which):
    """The visible samples with this number, or "not found": the same answer as for one this person may not see."""
    if max(which.values()) > browse.LARGEST:
        raise Http404
    rows = read(with_everything(visible_samples(request.user).filter(**which)).order_by("id"))
    if not rows:
        raise Http404
    return rows


def other_vials(request, vial, link):
    """The other vials of the same collecting event that this person may see, the first few, each with its beetles."""
    rows = read(with_everything(visible_samples(request.user).filter(vial__event=vial.event_id).exclude(vial=vial.pk))
                .order_by("vial__number", "vial_id", "id"))
    vials = [list(some) for _, some in groupby(rows, key=lambda sample: sample.vial_id)]
    return len(vials), [{"first": some[0], "names": [shown.species(sample.current, link) for sample in some]}
                        for some in vials[:OTHER_VIALS]]


def vial_page(request, rows, title):
    """A vial with its beetles, where it is from, and what else was brought home then. Only what the person may see."""
    private = has_area(request.user, SAMPLES_PRIVATE)
    link = has_area(request.user, TAXONOMY_BROWSE)
    vial, numbers = rows[0].vial, [sample.pk for sample in rows]
    beetles = []
    for sample in rows:
        name = shown.species(sample.current, link)
        beetles.append({"sample": sample, "name": name, "said": shown.of_beetle(sample, name, private),
                        "record": shown.of_record(sample)})
    earlier = [{"record": said.sample_id, "name": shown.species(said, link), "by": said.identifiedBy,
                "on": shown.day(said.dateIdentified), "remarks": said.identificationRemarks}
               for said in Identification.objects.filter(sample__in=numbers, is_current=False)
               .select_related("taxon").order_by("sample_id", "-id")]
    others, listed = other_vials(request, vial, link)
    context = {"title": title, "vial": vial, "private": private and not vial.is_public, "beetles": beetles,
               "event": shown.of_event(vial.event), "own": shown.of_vial(vial, private), "earlier": earlier,
               "others": listed, "other_count": others, "event_record": numbers[0]}
    if private:
        context["updates"] = shown.updates(list(
            Update.objects.filter(table=RECORDS, number__in=numbers).order_by("-made_at", "-id")))
        context["at_the_lab"] = [{"record": row.number, "values": shown.of_row(row.values)} for row in
                                 Row.objects.filter(table=RECORDS, number__in=numbers).order_by("number")]
    return render(request, "lab/vial.html", context)


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def vial(request, number):
    return vial_page(request, found(request, vial__number=number), f"Vial {number}")


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def record(request, number):
    rows = found(request, pk=number)
    if rows[0].vial.number is not None:
        return redirect(f"{reverse('samples_vial', args=[rows[0].vial.number])}#record-{number}")
    return vial_page(request, found(request, vial=rows[0].vial_id), f"Record {number}")
