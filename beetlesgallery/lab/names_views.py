"""Samples, Names: the beetles that the lab and the gallery call something else (docs/samples.md). Nothing here changes a name."""
from collections import defaultdict

from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, area_required
from beetlesgallery.beetles_app.models import Taxon

from . import links, shown
from .names import RANKS
from .views import is_public

PER_PAGE = 50
VIEWS = {   # {view: (its label, what is in it)}
    links.DIFFERENT: ("Different", "Beetles with one species at the lab and another one in the gallery."),
    links.ONLY_LAB: ("Only at the lab", "Beetles that have a species at the lab, but not in the gallery."),
    links.ONLY_HERE: ("Only here", "Beetles that have a species in the gallery, but not at the lab."),
}
NEEDED = ("uffeID", "uffeVialID", "scientificName", "identifiedBy", "identificationByID", "dateIdentified", "public_from",
          *(f"taxon__{field}" for field in ("scientificName", "taxonRank", "acceptedNameUsage", "originalNameUsage",
                                            "taxonGenus", "taxonSubtribe", "taxonTribe", "taxonSubfamily")))


def compare_all(user, comparison):
    """
    {view: its rows}, with a row for each specimen ID that has images and samples this person may see. A sample they may not
    see is not compared: a row that is gone because of one would say that it is there.
    """
    here, written = defaultdict(lambda: defaultdict(set)), defaultdict(set)   # {number: {our name: images}}, {number: IDs}
    images = links.visible_images(user).filter(Q(specimen__startswith=links.VIAL) | Q(specimen__startswith=links.RECORD))
    for specimen_id, taxon, image in images.values_list("depicts_specimen", "taxon", "image_asset"):
        if number := links.read(specimen_id):
            here[number][taxon].add(image)
            written[number].add(specimen_id.strip())
    taxa = Taxon.objects.only("scientific_name", *RANKS).in_bulk({taxon for names in here.values() for taxon in names if taxon})

    at_lab = defaultdict(list)
    for sample in links.samples_with(here, user).only(*NEEDED):
        for number in ((links.VIAL, sample.uffeVialID), (links.RECORD, sample.uffeID)):
            if number in here:
                at_lab[number].append(sample)

    rows = {view: [] for view in VIEWS}
    for number, samples in at_lab.items():
        found = defaultdict(set)
        for taxon in here[number]:
            found[comparison.compare(taxa.get(taxon), samples)].add(taxon)
        for view in rows.keys() & found.keys():
            rows[view].append({
                "number": number, "samples": samples, "written": sorted(written[number]),
                "here": sorted(taxa[taxon].scientific_name if taxon else "" for taxon in found[view]),
                "lab": sorted({" ".join(shown.species(sample)).strip() for sample in samples}),
                "images": len(set().union(*(here[number][taxon] for taxon in found[view]))),
            })
    for view, found in rows.items():   # the same names together, by the side that has a species
        one, other = ("lab", "here") if view == links.ONLY_LAB else ("here", "lab")
        found.sort(key=lambda row: (row[one], row[other], row["number"]))
    return rows


def line(row, comparison, people):
    """A row as it is shown."""
    names = {}
    for sample in row["samples"]:
        answer, name = comparison.at_lab(sample), shown.species(sample)
        by, on = shown.identifier(sample, people), shown.day(sample.dateIdentified)
        names[name, by, on] = {"name": name, "by": by, "on": on, "not_in_our_list": answer.is_species and not answer.species}
    kind, number = row["number"]
    return {"here": row["here"], "lab": names.values(), "images": row["images"], "is_vial": kind == links.VIAL, "number": number,
            "private": not all(map(is_public, row["samples"])),
            "search": " OR ".join(f'specimen:"{specimen_id}"' for specimen_id in row["written"])}


@never_cache
@area_required(SAMPLES_BROWSE)
@require_GET
def names(request):
    comparison = links.Comparison()
    rows = compare_all(request.user, comparison)
    view = request.GET.get("show")
    view = view if view in VIEWS else links.DIFFERENT
    page, people = Paginator(rows[view], PER_PAGE).get_page(request.GET.get("page")), shown.people()
    return render(request, "lab/names.html", {
        "views": [(key, label, len(rows[key])) for key, (label, _) in VIEWS.items()], "view": view, "about": VIEWS[view][1],
        "page": page, "lines": [line(row, comparison, people) for row in page],
    })
