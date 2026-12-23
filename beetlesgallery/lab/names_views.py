"""Samples, Names: the beetles that the lab and the gallery call something else (docs/samples.md). Nothing here changes a name."""
from collections import defaultdict

from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, area_required
from beetlesgallery.beetles_app.models import Taxon

from . import links, models as lab, shown
from .names import RANKS
from .views import is_public

PER_PAGE = 50
VIEWS = {   # {view: (its label, what is in it)}
    links.DIFFERENT: ("Different", "Beetles with one species at the lab and another one in the gallery."),
    links.ONLY_LAB: ("Only at the lab", "Beetles that have a species at the lab, but not in the gallery."),
    links.ONLY_HERE: ("Only here", "Beetles that have a species in the gallery, but not at the lab."),
}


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

    lab_list, at_lab = lab.Taxon.objects.in_bulk(), defaultdict(list)   # {number: the lab's names}
    for vial, record, name, said in links.samples_with(here, user).values_list("uffeVialID", "uffeID", "taxon", "scientificName"):
        for number in ((links.VIAL, vial), (links.RECORD, record)):
            if number in here:
                at_lab[number].append(lab_list.get(name) or lab.Taxon(scientificName=said))

    rows = {view: [] for view in VIEWS}
    for number, names in at_lab.items():
        found = defaultdict(set)
        for taxon in here[number]:
            found[comparison.compare(taxa.get(taxon), names)].add(taxon)
        for view in rows.keys() & found.keys():
            rows[view].append({
                "number": number, "written": sorted(written[number]),
                "here": sorted(taxa[taxon].scientific_name if taxon else "" for taxon in found[view]),
                "lab": sorted({shown.filled(name.scientificName) for name in names}),
                "images": len(set().union(*(here[number][taxon] for taxon in found[view]))),
            })
    for view, found in rows.items():   # the same names together, by the side that has a species
        one, other = ("lab", "here") if view == links.ONLY_LAB else ("here", "lab")
        found.sort(key=lambda row: (row[one], row[other], row["number"]))
    return rows


def line(row, samples, comparison, people):
    """A row as it is shown, with the samples that have its number."""
    at_lab = defaultdict(dict)   # {(who identified it, when): {name: whether it is a species that we do not have}}
    for sample in samples:
        answer = comparison.find(links.name_at_lab(sample))
        names = at_lab[shown.identifier(sample, people), shown.day(sample.dateIdentified)]
        names[shown.species(sample)] = answer.is_species and not answer.species
    kind, number = row["number"]
    return {"here": row["here"], "lab": [(by, on, names.items()) for (by, on), names in at_lab.items()],
            "images": row["images"], "is_vial": kind == links.VIAL, "number": number,
            "private": not all(map(is_public, samples)),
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
    samples = defaultdict(list)
    for sample in links.samples_with([row["number"] for row in page], request.user):
        samples[links.VIAL, sample.uffeVialID].append(sample)
        samples[links.RECORD, sample.uffeID].append(sample)
    return render(request, "lab/names.html", {
        "views": [(key, label, len(rows[key])) for key, (label, _) in VIEWS.items()], "view": view, "about": VIEWS[view][1],
        "page": page, "lines": [line(row, samples[row["number"]], comparison, people) for row in page],
    })
