"""
Samples, Names: which entry of our species list a name on a sample is (docs/samples.md). The work is done in names.py. The people who
decide need not see any sample: of private ones they get the names and how many there are, and nothing else.
"""
import json
from collections import defaultdict
from datetime import UTC, datetime

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, SAMPLES_NAMES, TAXONOMY_BROWSE, area_required, has_area
from beetlesgallery.beetles_app.models import Synonym, Taxon

from . import elsewhere, names
from .at_the_lab import NAMES
from .locking import BUSY, Busy
from .models import Name
from .rows import rows_with
from .visible import visible_samples

PER_PAGE = 50
LISTS = {   # {which: (its label, what is in it)}
    "decide": ("To decide", "Names that were not found in our species list for sure. Say once which species one is, and all its samples follow."),
    "decided": ("Decided", "What people decided, the latest first. Undo takes a decision back."),
    "found": ("Found", "Names that were found in our species list for sure. One that is wrong all the same can be changed."),
}

# How many samples have a name now: all of them, because they all follow what somebody decides
SAMPLES = Count("identifications", filter=Q(identifications__is_current=True, identifications__sample__gone_since=None))


def in_list(which, since=None):
    """
    The names in one of the lists. What somebody decides goes to "Decided". For a person who opened a list and is still in it,
    `since` keeps what was decided after that in its place, or the next page would skip as many names as they decided.
    """
    found = Name.objects.select_related("decided_by").annotate(samples=SAMPLES)
    if which == "decided":
        return found.exclude(decided_at=None).order_by("-decided_at", "id")
    here = Q(decided_at=None, taxon__isnull=which == "decide")
    found = found.filter(here | Q(decided_at__gte=since) if since else here, samples__gt=0)   # nobody used it: nothing to decide
    return found.order_by("name", "id") if which == "found" else found.order_by("-samples", "name", "id")


def counts():
    return {which: in_list(which).count() for which in LISTS}


def with_entries(found, user):
    """
    These names, each with the lab's own row, its entry in our list, the entries that it can be with the reason why, and how many of its
    samples this person may see.
    """
    found = list(found)
    seen = dict(visible_samples(user).filter(current__name__in=found).values_list("current__name").annotate(Count("pk")))
    at_lab = rows_with(NAMES, [name.pk for name in found])
    ours = Taxon.objects.in_bulk({one for name in found for one in (name.taxon_id, *name.candidates) if one}, field_name="valid_species_id")
    older = defaultdict(list)
    for species_id, *name in Synonym.objects.filter(taxon__valid_species_id__in={one for name in found for one in name.candidates}).values_list(
            "taxon__valid_species_id", "described_scientific_name", "described_scientific_name_authority"):
        older[species_id].append(" ".join(filter(None, name)))
    for name in found:
        row = at_lab[name.pk].values if name.pk in at_lab else {}
        name.rank, name.seen = names.filled(row, "taxonRank").lower(), seen.get(name.pk, 0)
        name.entry = ours.get(name.taxon_id)
        name.offers = [(ours[one], names.older_name(name.name, ours[one], older[one])) for one in name.candidates
                       if one in ours and one != name.taxon_id]
        accepted = names.filled(row, "acceptedNameUsage")
        name.also = accepted if names.as_species(accepted) != names.as_species(name.name) else ""
    return found


def opened_at(request):
    """When somebody opened this list. The links to its other pages say it: ?since=, in seconds."""
    try:
        return datetime.fromtimestamp(int(request.GET["since"]), UTC)
    except (KeyError, ValueError, OverflowError, OSError):
        return timezone.now()


@never_cache
@area_required(SAMPLES_NAMES)
@require_GET
def samples_names(request):
    which, said = request.GET.get("show"), " ".join(request.GET.get("q", "").replace("\0", "").split())
    which, since, request.GET = which if which in LISTS else "decide", opened_at(request), request.GET.copy()
    request.GET["since"] = int(since.timestamp())   # the links to the other pages are made from this
    found = in_list(which, since)
    page = Paginator(found.filter(names.typed("name", said)) if said else found, PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "lab/names.html", {
        "lists": [(key, LISTS[key][0], count) for key, count in counts().items()], "which": which, "about": LISTS.values(),
        "said": said, "page": page, "names": with_entries(page, request.user), "link": has_area(request.user, TAXONOMY_BROWSE),
    })


@area_required(SAMPLES_NAMES)
@require_POST
def samples_name(request, pk):
    """Somebody says what a name is. The answer is the name as it is now, to take its place in the list."""
    species_id, problem = request.POST.get("taxon"), ""   # "" is an answer too: it is not in our list
    if "undo" not in request.POST and (species_id is None or species_id and not Taxon.objects.filter(valid_species_id=species_id).exists()):
        return HttpResponseBadRequest("That is not in our species list.")
    try:
        if "undo" in request.POST:
            names.undo(pk, request.POST.get("stamp", ""))
        else:
            names.decide(pk, species_id or None, request.user, request.POST.get("stamp", ""))
    except Name.DoesNotExist:
        raise Http404 from None
    except names.TooLate:
        problem = "This was decided in the meantime."
    except Busy:
        problem = BUSY
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        if problem:
            messages.error(request, problem)
        return redirect("samples_names")
    [name] = with_entries(Name.objects.select_related("decided_by").annotate(samples=SAMPLES).filter(pk=pk), request.user)
    return render(request, "lab/includes/name.html", {
        "name": name, "problem": problem, "counts": json.dumps(counts()), "link": has_area(request.user, TAXONOMY_BROWSE)})


@area_required((SAMPLES_NAMES, SAMPLES_EDIT))   # the forms ask here too
@require_GET
def samples_species(request):
    """
    What somebody types in a search box, looked up in our species list: a button for every entry, and links to what there is about the
    species or the genus that is there already.
    """
    said = " ".join(request.GET.get("q", "").replace("\0", "").split())
    decide = request.GET.get("decide") == "1"   # on Names a click decides, so there it is a button of its own
    entry = names.entry_called(said)
    is_chosen = entry and not decide and said == names.full_name(entry)   # what a click on a button has written
    found = [] if is_chosen else names.search(said)
    almost = [] if found or is_chosen else names.written_almost_like(said)
    return render(request, "lab/includes/species_found.html", {
        "found": found or almost, "is_almost": bool(almost), "said": said, "is_chosen": is_chosen, "decide": decide,
        "about": elsewhere.of_a_name(said, request.user, entry)})
