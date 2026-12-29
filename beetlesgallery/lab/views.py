"""The pages of the Samples section (docs/samples.md)."""
from collections import defaultdict
from itertools import groupby

from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import (
    SAMPLES_BROWSE, SAMPLES_BULK, SAMPLES_EDIT, SAMPLES_PRIVATE, TAXONOMY_BROWSE, area_required, has_area)

from . import browse, editing, elsewhere, links, shown
from .at_the_lab import RECORDS
from .models import Identification, Load, Sample, Update, Vial
from .rows import rows_with
from .visible import read, visible_samples, with_everything

PER_PAGE = 50   # in the list; the table for Excel (export_views.py) has all of them
OTHER_VIALS = 20   # of the same collecting event, on the page of a vial; the list has all of them


def may_add(user):
    """Whether this person can add samples here now, and put them in another vial."""
    return has_area(user, SAMPLES_EDIT) and editing.entered_here()


def asked_for(request):
    """
    What the address of the list asks for: (the search and the filters, the samples to look among, the ones found, what could not be
    understood, the order).
    """
    private, asked = has_area(request.user, SAMPLES_PRIVATE), browse.read(request.GET)
    for name in (() if private else browse.FOR_INSIDERS) + (() if has_area(request.user, SAMPLES_EDIT) else browse.FOR_EDITORS):
        asked.pop(name, None)
    if not links.sees_images(request.user):
        asked.pop("images", None)
    visible = removed_samples(request.user) if "removed" in asked else visible_samples(request.user)
    rows, problems = browse.narrow(visible, asked, visible, private, request.user)
    sort = request.GET.get("sort", "")
    return asked, visible, rows, problems, sort if sort in sorts_for(private) else "newest"


def sorts_for(private):
    """The orders that are offered: {name: (its label, the columns)}."""
    return {name: order for name, order in browse.SORTS.items() if private or name not in browse.SORTS_FOR_INSIDERS}


def no_such_vial(user, asked, private):
    """
    What a search for a number says when there is no vial with it that the person may see: the record with that number is easily
    taken for that vial. Of several numbers it says which ones nothing has. None else. For who may not see private samples, nothing
    here depends on them.
    """
    kind, numbers = browse.asked_numbers(asked.get("q", "")) or ("uffe", [0])
    here, number = visible_samples(user), numbers[0]
    if len(numbers) > 1:
        there = {one for vial, record in browse.search(here, asked["q"], private).values_list("vial__number", "pk")
                 for one in {"vial": [vial], "uffe": [record]}.get(kind, [vial, record])}
        missing = [str(one) for one in dict.fromkeys(numbers) if one not in there]
        return {"vial": f"Not found: {', '.join(missing)}."} if missing else None
    if kind == "uffe":
        return None
    if here.filter(vial__number=number).exists():
        return None
    said = {"vial": "No public vial has this number.", "url": "", "record": ""}
    if private:
        vial = Vial.objects.filter(number=number).first()
        said["vial"] = f"There is no vial {number}."
        if vial:
            said["url"] = reverse("samples_vial", args=[number])
            said["vial"] = f"Everything in vial {number} was removed." if vial.samples.exists() else f"Vial {number} is empty now."
    for in_vial in [] if kind else here.filter(pk=number).values_list("vial__number", flat=True):
        said["record"] = f"Record {number} is not in a vial." if in_vial is None else f"Record {number} is in vial {in_vial}."
    return said


def removed_samples(user):
    return visible_samples(user, removed=True).filter(gone_since__isnull=False)


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def samples(request):
    """The list of samples, with a search box and filters that are all kept in the address."""
    private, images = has_area(request.user, SAMPLES_PRIVATE), links.sees_images(request.user)
    link, can_add = has_area(request.user, TAXONOMY_BROWSE), may_add(request.user)
    asked, visible, rows, problems, sort = asked_for(request)
    unread = browse.unread_days(asked)   # then there is no list: not one of everything else either
    if asked:   # searching and filtering is the slow part: do it once, then count and page what it found
        found_here = list(rows.values_list("pk", "vial__number"))
        rows = visible.filter(pk__in=[pk for pk, _ in found_here])
        counts = {"samples": len(found_here), "vials": len({number for _, number in found_here} - {None})}
    else:
        counts = rows.aggregate(samples=Count("id"), vials=Count("vial__number", distinct=True))
        if not counts["samples"]:
            return render(request, "lab/samples.html", {"nothing_loaded": True, "can_add": can_add, "private": private})

    # First which ones are on the page, then everything about those: sorting whole rows is three times as slow
    pages = Paginator(browse.ordered(rows, sort, asked).values_list("pk", flat=True), PER_PAGE)
    pages.count = counts["samples"]   # counted already
    page = pages.get_page(request.GET.get("page"))
    numbers = list(page.object_list)
    by_number = {sample.pk: sample for sample in read(with_everything(visible.filter(pk__in=numbers)))}
    pictures = links.count_images(by_number.values(), request.user)
    lines = [{"sample": sample, "images": pictures[sample.pk], "place": shown.place(sample.vial.event),
              "when": shown.day(sample.vial.event.eventDate), "how_many": shown.how_many(sample),
              "not_public": shown.not_public(sample.vial)}
             for sample in (by_number[pk] for pk in numbers if pk in by_number)]   # a load in between can have hidden one

    offered = browse.choices(visible, asked)
    chips = []
    for name in ("q", *browse.FILTERS):
        if name in asked:
            without = request.GET.copy()
            without.pop(name, None)
            without.pop("page", None)
            said = "" if name in ("removed", "mine") else asked[name]
            if name == "private":
                said = browse.NOT_PUBLIC.get(said, browse.NOT_PUBLIC["1"])
            elif name in ("from", "until"):
                said = shown.day(shown.read_day(said) or said)
            elif name == "project":
                said = dict(offered[name]).get(said, said)
            elif name == "identification":
                said = browse.IDENTIFICATION.get(said, said)
            elif name == "event":
                of_it = visible.filter(pk=browse.a_number(said)).select_related("vial__event").first()
                event = of_it and of_it.vial.event
                said = event and ", ".join(filter(None, (event.locality or event.country, shown.day(event.eventDate))))
            elif name == "table":
                said = Load.objects.filter(pk=browse.a_number(said), kind__in=Load.TABLES).values_list("file_name", flat=True).first() or said
            elif name == "name":   # only when they may see a sample with it
                said = visible.filter(current__name=browse.a_number(said)).values_list("current__name__name", flat=True).first() or said
            chips.append({"label": browse.LABELS[name], "value": said, "without": without.urlencode()})

    here = request.GET.copy()
    here.pop("page", None)

    def instead(among, name, value):
        """The same address with this in it, when that finds something among these samples. Only for a list that is empty."""
        address, asked_too = here.copy(), asked | {name: value}
        address[name] = value
        return browse.narrow(among, asked_too, among, private, request.user)[0].exists() and address.urlencode()

    meant = not lines and browse.did_you_mean(asked.get("q", ""), offered)
    _, numbers = browse.asked_numbers(asked.get("q", "")) or ("", [])
    return render(request, "lab/samples.html", {
        "counts": counts, "page": page, "lines": lines, "asked": asked, "chips": chips, "filter_count": len(asked.keys() - {"q"}), "problems": problems,
        "here": here.urlencode(), "among_removed": not lines and instead(removed_samples(request.user), "removed", "1"),
        "meant": meant, "among_meant": meant and instead(visible, "q", meant), "numbers": numbers,
        "choices": offered, "private": private, "images": images, "link": link, "can_add": can_add,
        "sorts": [(key, label) for key, (label, _) in sorts_for(private).items()], "sort": sort,
        "about": elsewhere.of_filters(asked, request.user), "unread": unread, "day_note": browse.day_note(asked.get("q", "")),
        "no_vial": no_such_vial(request.user, asked, private), "year": browse.as_a_year(asked.get("q", ""), visible), "not_public_choices": list(browse.NOT_PUBLIC.items()),
        "can_mine": has_area(request.user, SAMPLES_EDIT),
    })


@never_cache
@area_required(SAMPLES_BROWSE, on_denied="json")
@require_GET
def samples_of(request):
    """What has this specimen ID at the lab, in a line: for who types one in Annotate (static/js/lab_sample.js)."""
    number = links.read(request.GET.get("specimen"))
    samples = links.samples_with([number], request.user) if number else []
    event = samples and samples[0].vial.event
    gone = ""   # who sees private samples is told what is there when it is not one to show
    if number and not samples and has_area(request.user, SAMPLES_PRIVATE):
        if number[0] == links.VIAL:
            gone = f"Vial {number[1]} is empty." if Vial.objects.filter(number=number[1]).exists() else ""
        elif Sample.objects.filter(pk=number[1], gone_since__isnull=False).exists():
            gone = f"Record {number[1]} was removed."
    return render(request, "lab/includes/sample_there.html", {
        "one": samples and links.in_short(number, samples), "gone": gone,
        "number": number and number[1], "is_vial": number and number[0] == links.VIAL,
        "where": event and ", ".join(filter(None, (shown.place(event), shown.day(event.eventDate))))})


def found(request, removed=False, **which):
    """The visible samples with this number, or "not found": the same answer as for one this person may not see."""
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


def came_from(found):
    """
    {record number: [(where it was before, its page)]} from these updates, the latest first: the vial that a beetle was in, and
    the record that it was taken from.
    """
    before, of_record = {}, {}
    for update in found:
        if "vial" in update.values:   # only a beetle that was moved here has these: a vial has "moved"
            before.setdefault(update.number, update.values["vial"][0])   # "Vial 5", or "Not in a vial"
        if "taken" in update.values:
            of_record[update.number] = update.values["taken"][1]         # "Record 12"
    numbers = {number: int(said.split()[1]) for number, said in before.items() if said.startswith("Vial ")}
    there = set(Vial.objects.filter(number__in=numbers.values()).values_list("number", flat=True)) if numbers else set()
    said = {record: [(f"Was in vial {vial}", reverse("samples_vial", args=[vial]) if vial in there else "")] for record, vial in numbers.items()}
    for record, taken in of_record.items():
        said.setdefault(record, []).append((f"Taken from {taken.lower()}", reverse("samples_record", args=[int(taken.split()[1])])))
    return said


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
    earlier = defaultdict(list)
    for said in Identification.objects.filter(sample__in=numbers, is_current=False).select_related("taxon").order_by("-id"):
        earlier[said.sample_id].append({"said": said, "on": shown.day(said.dateIdentified)})
    for beetle in beetles:
        beetle["before"] = earlier[beetle["sample"].pk]
    others, listed = other_vials(request, vial)
    context = {"title": title, "vial": vial, "not_public": shown.not_public(vial), "beetles": beetles, "where": shown.where_when_who(vial.event),
               "event": shown.of_event(vial.event), "own": shown.of_vial(vial, private),
               "others": listed, "other_count": others, "count": len(there), "event_record": there[0] if there else None,
               "link": has_area(request.user, TAXONOMY_BROWSE), "can_edit": has_area(request.user, SAMPLES_EDIT), "can_add": may_add(request.user)}
    if private:
        found = list(Update.objects.filter(Q(table__in=(RECORDS, Update.BEETLE), number__in=numbers) | Q(table=Update.VIAL, number=vial.pk))
                     .select_related("by").order_by("-made_at", "-id"))
        pages = {}   # of the tables that something came with
        if has_area(request.user, SAMPLES_BULK):
            tables = Load.objects.only("kind").filter(kind__in=Load.TABLES, pk__in={update.load_id for update in found} - {None})
            pages = {load.pk: load.page for load in tables}
        context["updates"], moves = shown.updates(found, pages), came_from(found)
        for beetle in beetles:
            beetle["came_from"] = moves.get(beetle["sample"].pk)
        context["at_the_lab"] = [{"record": number, "values": shown.of_row(row.values)}
                                 for number, row in sorted(rows_with(RECORDS, numbers).items())]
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
