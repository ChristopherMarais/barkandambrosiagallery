"""The pages of the Samples section (docs/samples.md)."""
from itertools import groupby

from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import (
    SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_PRIVATE, TAXONOMY_BROWSE, area_required, has_area)

from . import browse, editing, elsewhere, links, shown
from .at_the_lab import RECORDS
from .models import Identification, Row, Update, Vial
from .visible import read, visible_samples, with_everything

PER_PAGE = 50   # in the list; the table for Excel (export_views.py) has all of them
OTHER_VIALS = 20   # of the same collecting event, on the page of a vial; the list has all of them


def may_edit(user):
    """Whether this person can change samples here now, and add them."""
    return has_area(user, SAMPLES_EDIT) and editing.is_open()


def asked_for(request):
    """
    What the address of the list asks for: (the search and the filters, the samples to look among, the ones found, what could not be
    understood, the order).
    """
    private, asked = has_area(request.user, SAMPLES_PRIVATE), browse.read(request.GET)
    if not private:
        for name in browse.FOR_INSIDERS:
            asked.pop(name, None)
    if not links.sees_images(request.user):
        asked.pop("images", None)
    visible = removed_samples(request.user) if "removed" in asked else visible_samples(request.user)
    rows, problems = browse.narrow(visible, asked, visible, private, request.user)
    sort = request.GET.get("sort", "")
    return asked, visible, rows, problems, sort if sort in browse.SORTS else "newest"


def removed_samples(user):
    return visible_samples(user, removed=True).filter(gone_since__isnull=False)


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def samples(request):
    """The list of samples, with a search box and filters that are all kept in the address."""
    private, images = has_area(request.user, SAMPLES_PRIVATE), links.sees_images(request.user)
    link, can_edit = has_area(request.user, TAXONOMY_BROWSE), may_edit(request.user)
    asked, visible, rows, problems, sort = asked_for(request)
    if asked:   # searching and filtering is the slow part: do it once, then count and page what it found
        found_here = list(rows.values_list("pk", "vial__number"))
        rows = visible.filter(pk__in=[pk for pk, _ in found_here])
        counts = {"samples": len(found_here), "vials": len({number for _, number in found_here} - {None})}
    else:
        counts = rows.aggregate(samples=Count("id"), vials=Count("vial__number", distinct=True))
        if not counts["samples"]:
            return render(request, "lab/samples.html", {"nothing_loaded": True, "can_edit": can_edit})

    # First which ones are on the page, then everything about those: sorting whole rows is three times as slow
    pages = Paginator(browse.ordered(rows, sort, asked).values_list("pk", flat=True), PER_PAGE)
    pages.count = counts["samples"]   # counted already
    page = pages.get_page(request.GET.get("page"))
    numbers = list(page.object_list)
    by_number = {sample.pk: sample for sample in read(with_everything(visible.filter(pk__in=numbers)))}
    pictures = links.count_images(by_number.values(), request.user)
    lines = [{"sample": sample, "images": pictures[sample.pk], "place": shown.place(sample.vial.event),
              "when": shown.day(sample.vial.event.eventDate), "private": private and not sample.vial.is_public}
             for sample in (by_number[pk] for pk in numbers if pk in by_number)]   # a load in between can have hidden one

    offered = browse.choices(visible, asked)
    chips = []
    for name in browse.FILTERS:
        if name in asked:
            without = request.GET.copy()
            without.pop(name, None)
            without.pop("page", None)
            said = "" if name in browse.FOR_INSIDERS else asked[name]
            if name == "project":
                said = dict(offered[name]).get(said, said)
            elif name == "identification":
                said = browse.IDENTIFICATION.get(said, said)
            elif name == "event":
                of_it = visible.filter(pk=browse.a_number(said)).select_related("vial__event").first()
                event = of_it and of_it.vial.event
                said = event and ", ".join(filter(None, (event.locality or event.country, shown.day(event.eventDate))))
            elif name == "name":   # only when they may see a sample with it
                said = visible.filter(current__name=browse.a_number(said)).values_list("current__name__name", flat=True).first() or said
            chips.append({"label": browse.LABELS[name], "value": said, "without": without.urlencode()})

    here = request.GET.copy()
    here.pop("page", None)
    among_removed, removed = here.copy(), removed_samples(request.user)
    among_removed["removed"] = "1"
    is_there = not lines and browse.narrow(removed, asked, removed, private, request.user)[0].exists()
    return render(request, "lab/samples.html", {
        "counts": counts, "page": page, "lines": lines, "asked": asked, "chips": chips, "problems": problems,
        "here": here.urlencode(), "among_removed": is_there and among_removed.urlencode(),
        "choices": offered, "private": private, "images": images, "link": link, "can_edit": can_edit,
        "sorts": [(key, label) for key, (label, _) in browse.SORTS.items()], "sort": sort,
        "about": elsewhere.of_filters(asked, request.user),
    })


@never_cache
@area_required(SAMPLES_BROWSE, on_denied="json")
@require_GET
def samples_of(request):
    """What has this specimen ID at the lab, in a line: for who types one in Annotate (static/js/lab_sample.js)."""
    number = links.read(request.GET.get("specimen"))
    samples = links.samples_with([number], request.user) if number else []
    event = samples and samples[0].vial.event
    return render(request, "lab/includes/sample_there.html", {
        "one": samples and links.in_short(number, samples), "number": number and number[1], "is_vial": number and number[0] == links.VIAL,
        "where": event and ", ".join(filter(None, (shown.place(event), shown.day(event.eventDate))))})


def found(request, removed=False, **which):
    """The visible samples with this number, or "not found": the same answer as for one this person may not see."""
    if max(which.values()) > browse.LARGEST:
        raise Http404
    rows = list(read(with_everything(visible_samples(request.user, removed).filter(**which)).order_by("id")))
    if not rows:
        raise Http404
    return rows


def other_vials(request, vial):
    """How many other vials of the same collecting event this person may see, and the samples in each of the first few."""
    rows = read(with_everything(visible_samples(request.user).filter(vial__event=vial.event_id).exclude(vial=vial.pk))
                .order_by("vial__number", "vial_id", "id"))
    vials = [list(some) for _, some in groupby(rows, key=lambda sample: sample.vial_id)]
    return len(vials), vials[:OTHER_VIALS]


def vial_page(request, vial, rows, title):
    """
    A vial with its beetles, where it is from, and what else was brought home then. Only what the person may see. The beetles that
    were removed come last.
    """
    private = has_area(request.user, SAMPLES_PRIVATE)
    rows = sorted(rows, key=lambda sample: bool(sample.gone_since))
    numbers, there = [sample.pk for sample in rows], [sample.pk for sample in rows if not sample.gone_since]
    removals = {update.number: update for update in Update.objects.filter(
        table__in=(RECORDS, Update.BEETLE), number__in=numbers[len(there):], kind=Update.Kind.GONE).select_related("by").order_by("made_at", "id")}
    entries = [sample.current.taxon for sample in rows if sample.current and sample.current.taxon]
    known = elsewhere.of_entries(entries, request.user)
    beetles = [{"sample": sample, "said": shown.of_beetle(sample, private), "record": shown.of_record(sample), "removal": removals.get(sample.pk),
                "about": known.get(sample.current and sample.current.taxon_id)} for sample in rows]
    earlier = [{"said": said, "on": shown.day(said.dateIdentified)}
               for said in Identification.objects.filter(sample__in=numbers, is_current=False)
               .select_related("taxon").order_by("sample_id", "-id")]
    others, listed = other_vials(request, vial)
    context = {"title": title, "vial": vial, "private": private and not vial.is_public, "beetles": beetles,
               "event": shown.of_event(vial.event), "own": shown.of_vial(vial, private), "earlier": earlier,
               "others": listed, "other_count": others, "count": len(there), "event_record": there[0] if there else None,
               "link": has_area(request.user, TAXONOMY_BROWSE), "can_edit": may_edit(request.user)}
    if private:
        context["updates"] = shown.updates(list(
            Update.objects.filter(Q(table__in=(RECORDS, Update.BEETLE), number__in=numbers) | Q(table=Update.VIAL, number=vial.pk))
            .select_related("by").order_by("-made_at", "-id")))
        context["at_the_lab"] = [{"record": row.number, "values": shown.of_row(row.values)} for row in
                                 Row.objects.filter(table=RECORDS, number__in=numbers).order_by("number")]
    return render(request, "lab/vial.html", context)


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def vial(request, number):
    """Also one that is empty now, for who sees private samples: its updates say where the beetles are."""
    empty = has_area(request.user, SAMPLES_PRIVATE) and Vial.objects.select_related("event", "project").filter(number=number, samples=None).first()
    rows = [] if empty else found(request, removed=True, vial__number=number)
    return vial_page(request, empty or rows[0].vial, rows, f"Vial {number}")


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def record(request, number):
    rows = found(request, removed=True, pk=number)
    if rows[0].vial.number is not None:
        return redirect(f"{reverse('samples_vial', args=[rows[0].vial.number])}#record-{rows[0].pk}")
    return vial_page(request, rows[0].vial, found(request, removed=True, vial=rows[0].vial_id), f"Record {number}")
