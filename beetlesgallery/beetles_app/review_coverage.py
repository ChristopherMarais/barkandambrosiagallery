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
def groups_in_use():
    """
    {rank: {name: {"validated", "waiting", "new", and its ranks}}} for every name that people gave a beetle on an image.
    validated: specimens. waiting: images. Each counts once in a group, also when two of its species are on one image.
    new: its first validated photo is at most NEW_DAYS old.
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
            group.update(validated=len(group["validated"]), waiting=len(group["waiting"]), new=bool(group["validated"]) and group["new"])
    return out


def to_do():
    """How many images wait that Multi-validate can take, and how many still lack a box, a name or an aspect for that."""
    ready = bulk_validate.unvalidated_images().count()
    return {"to_validate": ready, "to_finish": ImageAsset.objects.filter(is_deleted=False, is_validated=False).count() - ready}


def counted():
    """The counts to show: {"groups", "to_do", "at": when that was, "again": the worker is counting again}."""
    from .tasks import count_coverage_task

    last = cache.get(CACHE_KEY)
    old = last is not None and timezone.now() - last["at"] > FRESH
    if last is None or (old and not last_numbers.count_later(count_coverage_task, ASKED)):
        last, old = count_again(), False
    return {**last, "again": old}


def count_again():
    """Count, and keep what was found."""
    found = {"at": timezone.now(), "groups": groups_in_use(), "to_do": to_do()}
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
        group = species.get(name) or {"validated": 0, "waiting": 0, "new": False}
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
    """
    Where to review one of these genera or species: Multi-validate when an image is ready for it, else Annotate, and only
    pages this person may open.
    """

    def __init__(self, user, genera, species):
        self.multi, self.annotate = has_area(user, BULK_VALIDATE), has_area(user, BOXES)
        ready = review_order.standing().filter(Q(genus__in=genera) | Q(species__in=species), ready=True)
        self.ready = set(ready.values_list("genus", "species").distinct()) if self.multi else set()
        self.ready_genera = {genus for genus, _ in self.ready}

    def __call__(self, genus, epithet=""):
        ready = (genus, f"{genus} {epithet}") in self.ready if epithet else genus in self.ready_genera
        taxon = {"genus": genus, **({"species": epithet} if epithet else {})}
        if self.multi and ready:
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
        change(request)
        return redirect("images_coverage")

    counts, known_to_ai = counted(), ai_species()
    groups = counts["groups"]
    pests, stopped = pest_rows(groups["species"], known_to_ai)
    ai = ibbi_species.counts(ibbi_models.MODELS[ibbi_models.DEFAULT]["species_list"])
    lines = [line(label, list(groups[rank].values()), ai[rank]) for rank, label in RANKS]
    lines.append(line("Pests", [row for row in pests if row["has_images"]], sum(1 for row in pests if row["ai"])))

    gaps = {name: group for name, group in groups["genus"].items() if not group["validated"]}
    link = ReviewLinks(request.user, list(gaps), [row["name"] for row in pests + stopped])
    browse = has_area(request.user, TAXONOMY_BROWSE)
    tribes = {name for name, group in groups["tribe"].items() if group["validated"]}
    genera = [{"name": name, "tribe": group["tribe"], "new_tribe": bool(group["tribe"]) and group["tribe"] not in tribes,
               "waiting": group["waiting"], "review": link(name) if group["waiting"] else "",
               "url": taxon_url("genus", subfamily=group["subfamily"], tribe=group["tribe"], genus=name) if browse else ""}
              for name, group in gaps.items()]
    genera.sort(key=lambda row: (not row["new_tribe"], -row["waiting"], row["name"]))
    for row in pests + stopped:
        row["url"] = taxon_url("species", species_id=row["id"]) if browse else ""
        row["review"] = link(row["genus"], row["epithet"]) if row["waiting"] else ""

    order = {**counts["to_do"], **ReviewOrder.objects.aggregate(at=Max("worked_out_at"))}
    return render(request, "beetles/coverage.html", {
        "lines": lines, "new_days": NEW_DAYS, "genera": genera, "pests": pests, "stopped": stopped, "order": order,
        "counted_at": counts["at"], "counting_again": counts["again"],
        "multi_url": f"{reverse('bulk_validate')}?sort={review_order.SORT}" if link.multi else "",
        "annotate_url": f"{reverse('tool_annotate')}?ordering={review_order.SORT}" if link.annotate else "",
        "rule": {"pest_first": review_order.PEST_FIRST, "pest_times": review_order.PEST_TIMES, "enough": review_order.ENOUGH,
                 "ai_sure": round(100 * review_order.AI_SURE)},
    })


def change(request):
    """What a superuser sent: add pests, take one back, or work the order out now. All of them renew the order."""
    from .tasks import refresh_review_order_task

    do = request.POST.get("do")
    if do == "add":
        added, there, unknown = add_pests(request.POST.get("names", ""), request.user)
        if there:
            messages.info(request, f"Already a pest here: {', '.join(there)}.")
        if unknown:
            messages.error(request, f"Not a species in our list, so not added: {', '.join(unknown)}.")
        if not added:
            return
        messages.success(request, f"Added: {', '.join(added)}. The order follows in a few minutes.")
    elif do == "remove":
        if not ReviewPest.objects.filter(species_id=request.POST.get("species_id", "")).delete()[0]:
            return
        messages.success(request, "Removed. The order follows in a few minutes.")
    elif do == "refresh":
        messages.success(request, "The order is being worked out. That takes a few minutes.")
    else:
        return
    refresh_review_order_task.delay()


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
