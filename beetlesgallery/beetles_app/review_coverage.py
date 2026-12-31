"""
Images -> Coverage: how many subfamilies, tribes, genera, species and pests have a validated photo, what is missing, and
the way into the order that fills the gaps ("Most useful first", review_order.py). Superusers say here which species
count as pests next to those on a pest list.

The counts of the whole site are kept: only the very first visitor waits for them (last_numbers.py). The pests people
added and the state of the order are read every time.
"""
from collections import defaultdict
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.postgres.aggregates import ArrayAgg
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Max, Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from beetlesgallery.tools import ibbi_models

from . import bulk_validate, ibbi_species, last_numbers, review_order
from .areas import BOXES, BULK_VALIDATE, COVERAGE, TAXONOMY_BROWSE, area_required, has_area
from .game import LABEL_PHOTO
from .interaction_names import SpeciesLookup
from .models import Beetles, ImageAsset, ReviewOrder, ReviewPest, Taxon
from .player_names import shown_name
from .taxon_links import taxon_url

RANKS = (("subfamily", "Subfamilies"), ("tribe", "Tribes"), ("genus", "Genera"), ("species", "Species"))
NEW_DAYS = 30
CACHE_KEY, ASKED = "review_coverage:v3", "review_coverage:asked:v1"
FRESH = timedelta(minutes=10)     # older counts are shown too, while the worker counts again


# ---------------------------------------------------------------------------------------------------------------------
# The counts
# ---------------------------------------------------------------------------------------------------------------------
def groups_in_use(can_be_validated=frozenset()):
    """
    {rank: {name: {"validated", "waiting", "ready", "new", and its ranks}}} for every name that people gave a beetle on an
    image. validated: specimens. waiting: images. Each counts once in a group, also when two of its species are on one image.
    ready: those that wait and are in can_be_validated (image ids). new: its first validated photo is at most NEW_DAYS old.
    The database puts together what each species has. Reading a row for every beetle takes far longer.
    """
    listed, since = review_order.names(), timezone.now() - timedelta(days=NEW_DAYS)
    out = {rank: {} for rank, _ in RANKS}
    beetles = Beetles.objects.filter(is_deleted=False, image_asset__is_deleted=False, taxon__isnull=False).exclude(LABEL_PHOTO)
    valid = Q(bbox_is_validated=True)
    species = beetles.values_list("taxon__valid_species_id").order_by("taxon__valid_species_id").annotate(
        specimens=ArrayAgg(review_order.SPECIMEN, filter=valid, distinct=True),
        images=ArrayAgg("image_asset_id", filter=~valid & Q(image_asset__is_validated=False), distinct=True),
        older=Count("pk", filter=valid & ~Q(bbox_validated_at__gte=since)))     # or nobody knows when
    for key, specimens, images, older in species:
        names = listed.get(key, review_order.Name())._asdict()
        for rank, name in names.items():
            if not name:
                continue
            group = out[rank].setdefault(name, {**names, "validated": set(), "waiting": set(), "new": True})
            group["validated"].update(specimens or ())
            group["waiting"].update(images or ())
            group["new"] = group["new"] and not older
    for groups in out.values():
        for group in groups.values():
            group.update(validated=len(group["validated"]), waiting=len(group["waiting"]),
                         ready=len(group["waiting"] & can_be_validated), new=bool(group["validated"]) and group["new"])
    return out


def ready_images():
    """The ids of the images that Multi-validate can take: every beetle has a box, a name and an aspect."""
    return set(bulk_validate.unvalidated_images().order_by().values_list("pk", flat=True))


def counted():
    """
    The counts to show: {"groups", "to_validate": images that Multi-validate can take, "to_finish": the others that wait,
    "at": when that was, "again": the worker is counting again}.
    """
    from .tasks import count_coverage_task

    last = cache.get(CACHE_KEY)
    old = last is not None and timezone.now() - last["at"] > FRESH
    if last is None or (old and not last_numbers.count_later(count_coverage_task, ASKED)):
        last, old = count_again(), False
    return {**last, "again": old}


def count_again():
    """Count, and keep what was found."""
    ready = ready_images()
    waiting = ImageAsset.objects.filter(is_deleted=False, is_validated=False).count()
    found = {"at": timezone.now(), "groups": groups_in_use(ready), "to_validate": len(ready), "to_finish": waiting - len(ready)}
    cache.set(CACHE_KEY, found, last_numbers.LAST_SECONDS)
    return found


def ai_species():
    """The species IBBI-AI can name."""
    return {species for *_, species in ibbi_species.rows(ibbi_models.MODELS[ibbi_models.DEFAULT]["species_list"])}


def line(label, groups, ai):
    """One line of the first table."""
    validated = sum(1 for group in groups if group["validated"])
    return {"label": label, "of": len(groups), "validated": validated, "ai": ai,
            "percent": round(100 * validated / len(groups)) if groups else 0, "new": sum(1 for group in groups if group["new"])}


def pest_rows(species, known_to_ai):
    """One row per pest or intercepted species: (pests, only intercepted), the least validated and most waiting first."""
    places, facts = defaultdict(set), review_order.pest_facts()
    for key, fact in facts:
        if fact.predicate == "regulated_in":
            places[key].add(fact.label)
    added = {pest.species_id: pest for pest in ReviewPest.objects.select_related("added_by")}
    weights = review_order.pests(facts)
    ids = defaultdict(list)   # the species itself before its subspecies
    taxa = Taxon.objects.filter(genus__in={name.split(" ", 1)[0] for name in weights})
    for _, key, genus, epithet in sorted((bool(sub), key, genus, epithet) for sub, key, genus, epithet in
                                         taxa.values_list("subspecies", "valid_species_id", "genus", "species")):
        ids[review_order.species_of(genus, epithet)].append(key)
    rows = {review_order.PEST: [], review_order.STOPPED: []}
    for name, weight in weights.items():
        keys = ids[name]
        by = next((added[key] for key in keys if key in added), None)
        group = species.get(name) or {"validated": 0, "waiting": 0, "ready": 0, "new": False}
        rows[weight].append({
            **group, "name": name, "id": keys[0], "genus": name.split(" ", 1)[0], "epithet": name.split(" ", 1)[1],
            "places": sorted(set().union(*(places[key] for key in keys if key in places))),
            "added": by, "added_by": shown_name(by.added_by.username) if by and by.added_by else "",
            "has_images": name in species, "ai": name in known_to_ai})
    for each in rows.values():
        each.sort(key=lambda row: (not row["has_images"], row["validated"], -row["waiting"], row["name"]))
    return rows[review_order.PEST], rows[review_order.STOPPED]


# ---------------------------------------------------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------------------------------------------------
class ReviewLinks:
    """Where to review a genus or species: Multi-validate when an image is ready for it, else Annotate, and only pages this person may open."""

    def __init__(self, user):
        self.multi, self.annotate = has_area(user, BULK_VALIDATE), has_area(user, BOXES)

    def __call__(self, group, genus, epithet=""):
        if not group["waiting"]:
            return ""
        taxon = {"genus": genus, **({"species": epithet} if epithet else {})}
        if self.multi and group["ready"]:
            return f"{reverse('bulk_validate')}?{urlencode({**taxon, 'sort': review_order.SORT})}"
        if self.annotate:
            return f"{reverse('tool_annotate')}?{urlencode({**taxon, 'ordering': review_order.SORT})}"
        return ""


@require_http_methods(["GET", "HEAD", "POST"])
@area_required(COVERAGE)
def coverage(request):
    if request.method == "POST":
        if not request.user.is_superuser:
            raise PermissionDenied
        return redirect(change(request))

    counts, known_to_ai = counted(), ai_species()
    groups = counts["groups"]
    pests, stopped = pest_rows(groups["species"], known_to_ai)
    ai = ibbi_species.counts(ibbi_models.MODELS[ibbi_models.DEFAULT]["species_list"])
    lines = [line(label, list(groups[rank].values()), ai[rank]) for rank, label in RANKS]
    lines.append(line("Pests", [row for row in pests if row["has_images"]], sum(1 for row in pests if row["ai"])))

    link, browse = ReviewLinks(request.user), has_area(request.user, TAXONOMY_BROWSE)
    tribes = {name for name, group in groups["tribe"].items() if group["validated"]}
    genera = [{"name": name, "tribe": group["tribe"], "new_tribe": bool(group["tribe"]) and group["tribe"] not in tribes,
               "waiting": group["waiting"], "ready": group["ready"], "review": link(group, name),
               "url": taxon_url("genus", subfamily=group["subfamily"], tribe=group["tribe"], genus=name) if browse else ""}
              for name, group in groups["genus"].items() if not group["validated"]]
    genera.sort(key=lambda row: (not row["new_tribe"], -row["waiting"], row["name"]))
    for row in pests + stopped:
        row["url"] = taxon_url("species", species_id=row["id"]) if browse else ""
        row["review"] = link(row, row["genus"], row["epithet"])

    in_pests = {}
    if request.GET.get("open") == "pests":   # after a change there: what it says stands in that section, not above the page
        in_pests = {"open_pests": True, "said": list(messages.get_messages(request)), "messages": []}
    return render(request, "beetles/coverage.html", {
        "lines": lines, "new_days": NEW_DAYS, "genera": genera, "pests": pests, "stopped": stopped, "counts": counts, **in_pests,
        "order_of": ReviewOrder.objects.aggregate(at=Max("worked_out_at"))["at"],
        "multi_url": f"{reverse('bulk_validate')}?sort={review_order.SORT}" if link.multi else "",
        "annotate_url": f"{reverse('tool_annotate')}?ordering={review_order.SORT}" if link.annotate else "",
        "rule": {"pest_first": review_order.PEST_FIRST, "pest_times": review_order.PEST_TIMES, "enough": review_order.ENOUGH,
                 "ai_sure": round(100 * review_order.AI_SURE)},
    })


def change(request):
    """
    What a superuser sent: add pests, take one back, or work the order out now. All of them renew the order.
    Returns the address to go to: after a change of the pests the page with that section open, to go on there.
    """
    from .tasks import refresh_review_order_task

    do, page = request.POST.get("do"), reverse("images_coverage")
    at_pests = f"{page}?open=pests#pests"
    if do == "add":
        added, there, unknown = add_pests(request.POST.get("names", ""), request.user)
        if there:
            messages.info(request, f"Already a pest here: {', '.join(there)}.")
        if unknown:
            messages.error(request, f"Not a species in our list, so not added: {', '.join(unknown)}.")
        if not (added or there or unknown):
            messages.info(request, "No name was given.")
        if not added:
            return at_pests
        messages.success(request, f"Added: {', '.join(added)}. The order follows in a few minutes.")
    elif do == "remove":
        if not ReviewPest.objects.filter(species_id=request.POST.get("species_id", "")).delete()[0]:
            return at_pests
        messages.success(request, "Removed. The order follows in a few minutes.")
    elif do == "refresh":
        messages.success(request, "The order is being worked out. That takes a few minutes.")
    else:
        return page
    refresh_review_order_task.delay()
    return page if do == "refresh" else at_pests


def add_pests(text, user):
    """Names, one per line, old names too. Returns the names (added, already a pest, not a species of ours)."""
    lookup, pests = SpeciesLookup(), review_order.pests()
    added, there, unknown = [], [], []
    for written in dict.fromkeys(" ".join(line.split()) for line in text.splitlines()):
        if not written:
            continue
        taxon, _ = lookup.find(written)
        name = review_order.species_of(taxon.genus, taxon.species) if taxon else ""
        if not name:
            unknown.append(written)
        elif pests.get(name) == review_order.PEST:
            there.append(name)
        else:
            ReviewPest.objects.get_or_create(species_id=taxon.valid_species_id, defaults={"name": name, "added_by": user})
            pests[name] = review_order.PEST
            added.append(name)
    return added, there, unknown
