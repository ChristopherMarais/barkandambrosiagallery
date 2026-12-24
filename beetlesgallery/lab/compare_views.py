"""Samples, Compare: the beetles that are something else at the lab than in the gallery (docs/samples.md). Nothing is changed here."""
from collections import defaultdict

from django.core.paginator import Paginator
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, TAXONOMY_BROWSE, area_required, has_area
from beetlesgallery.beetles_app.models import Taxon

from . import links, shown
from .models import Identification
from .templatetags.lab_names import species
from .visible import visible_samples

PER_PAGE = 50
VIEWS = {   # {view: (its label, what is in it)}
    links.DIFFERENT: ("Different", "Beetles that have a species in the gallery, and another species or group at the lab."),
    links.ONLY_LAB: ("Only at the lab", "Beetles that have a species at the lab, and in the gallery no name or only a group."),
    links.ONLY_HERE: ("Only here", "Beetles that have a species in the gallery, and at the lab no name, only a group, or a name that is "
                                   "not in our species list."),
}


def name(entry):
    return entry.scientific_name if entry else ""


def compare_all(user):
    """
    {view: its rows}, with a row for each specimen ID that has images and samples this person may see. A sample they may not
    see is not compared: a row that is gone because of one would say that it is there.
    """
    here, at_lab = defaultdict(lambda: defaultdict(set)), defaultdict(set)   # {number: {entry of our list: images}}, {number: entries}
    for specimen_id, entry, image in links.lab_images(user).values_list("depicts_specimen", "taxon", "image_asset"):
        here[links.read(specimen_id)][entry].add(image)
    samples = visible_samples(user).filter(gone_since=None)
    for vial, record, entry in samples.values_list("vial__number", "pk", "current__taxon__id"):
        for number in here.keys() & {(links.VIAL, vial), (links.RECORD, record)}:
            at_lab[number].add(entry)
    entries = Taxon.objects.in_bulk({entry for some in (*here.values(), *at_lab.values()) for entry in some if entry})

    rows = {view: [] for view in VIEWS}
    for number in at_lab:
        lab_has, found = [entries.get(entry) for entry in at_lab[number]], defaultdict(list)
        for entry in here[number]:   # the images of one specimen can have several
            found[links.compare(entries.get(entry), lab_has)].append(entry)
        for view in rows.keys() & found.keys():
            rows[view].append({"number": number, "images": len(set().union(*(here[number][entry] for entry in found[view]))),
                               "here": sorted(map(entries.get, found[view]), key=name), "at_lab": sorted(lab_has, key=name)})
    for view, found in rows.items():   # the same names together, by the side that has a species
        sides = ("at_lab", "here") if view == links.ONLY_LAB else ("here", "at_lab")
        found.sort(key=lambda row: (*(list(map(name, row[side])) for side in sides), row["number"]))
    return rows


def line(row, samples):
    """A row as it is shown, with the samples that have its number."""
    at_lab = defaultdict(dict)   # {(who identified it, when): {name: the identification}}
    for sample in samples:
        said = sample.current
        at_lab[(said.identifiedBy, shown.day(said.dateIdentified)) if said else ("", "")][species(said)] = said
    return {"sample": samples[0], "is_vial": row["number"][0] == links.VIAL, "images": row["images"],
            "here": [Identification(taxon=entry) for entry in row["here"]],   # like the lab's, to write both in the same way
            "at_lab": [(by, on, names.values()) for (by, on), names in at_lab.items()]}


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def samples_compare(request):
    rows, view = compare_all(request.user), request.GET.get("show")
    view = view if view in VIEWS else links.DIFFERENT
    page = Paginator(rows[view], PER_PAGE).get_page(request.GET.get("page"))
    samples = defaultdict(list)
    for sample in links.samples_with([row["number"] for row in page], request.user):
        for number in links.numbers_of(sample):
            samples[number].append(sample)
    lines = [line(row, samples[row["number"]]) for row in page if samples[row["number"]]]   # a load in between can have hidden them
    return render(request, "lab/compare.html", {
        "views": [(key, label, len(rows[key])) for key, (label, _) in VIEWS.items()], "view": view, "about": VIEWS[view][1],
        "page": page, "lines": lines, "link": has_area(request.user, TAXONOMY_BROWSE),
    })
