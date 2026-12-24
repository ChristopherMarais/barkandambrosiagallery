"""
What the rest of the website has about the species of a sample, to link to it (docs/samples.md, "Links to the rest of the website"): its
groups in the Taxonomy Browser, its images, its other samples, and the tools to identify a beetle with. Only what the person may open.
"""
from functools import reduce
from operator import or_
from urllib.parse import urlencode

from django.db.models import Count, Q
from django.urls import reverse

from beetlesgallery.beetles_app.areas import TAXONOMY_BROWSE, has_area
from beetlesgallery.beetles_app.models import Taxon
from beetlesgallery.beetles_app.site_sections import BY_KEY, may_open
from beetlesgallery.beetles_app.taxon_links import RANKS, taxon_url

from . import browse, links, names
from .visible import visible_samples

IDENTIFY, KEY = (next(tab for tab in BY_KEY["ai"].tabs if tab.key == key) for key in ("identify", "key"))


def taxon_page(rank, entry, user):
    """The page of an entry of our list, or of a group that it is in. "" for who may not open it."""
    if not has_area(user, TAXONOMY_BROWSE):
        return ""
    return taxon_url(rank, entry.valid_species_id, entry.subfamily, entry.tribe, entry.genus)


def groups_of(entry, user):
    """
    [(rank, name, its page)], from the subfamily down. A row for a group has that as its genus too: each name once. A row for a
    subtribe has it there as well, and that is no genus.
    """
    names = {}
    for rank in RANKS:
        names.setdefault(getattr(entry, rank), rank)
    return [(rank, name, taxon_page(rank, entry, user)) for name, rank in names.items() if name and name != entry.subtribe]


def as_images(entry):
    """What to ask the Image browser for, to see the images of a species: the same as on the page of the species."""
    return {rank: getattr(entry, rank) for rank in ("genus", "species", "subspecies") if getattr(entry, rank)}


def count_each(rows, what, wanted):
    """How many different `what` each of these filters finds: [numbers]. In one query for all of them."""
    if not wanted:
        return []
    return list(rows.filter(reduce(or_, wanted)).aggregate(
        **{f"n{n}": Count(what, filter=one, distinct=True) for n, one in enumerate(wanted)}).values())


def of_entries(entries, user):
    """
    {species ID: {"groups", "images": (how many, where), "samples": (how many, where)}} for these entries of our list. The numbers are
    those of the Image browser and of the list of samples; a row for a group has none.
    """
    entries = list({entry.pk: entry for entry in entries}.values())
    found = {entry.valid_species_id: {"groups": groups_of(entry, user)} for entry in entries}
    species = [entry for entry in entries if links.is_species(entry)]
    with_images = [entry for entry in species if as_images(entry)]   # without genus and species, every image would be counted
    images = count_each(links.visible_images(user), "image_asset", [
        Q(**{f"taxon__{rank}": name for rank, name in as_images(entry).items()}) for entry in with_images])
    samples = count_each(visible_samples(user), "pk", [browse.of_entry(entry.scientific_name) for entry in species])
    for entry, number in zip(with_images, images):
        found[entry.valid_species_id]["images"] = (number, f"{reverse('beetles_image_browser')}?{urlencode(as_images(entry))}")
    for entry, number in zip(species, samples):
        found[entry.valid_species_id]["samples"] = (number, f"{reverse('samples')}?{urlencode({'species': entry.scientific_name})}")
    return found


def more_about(rank, entry, user):
    """{"name", "rank", "page", "images": (how many, where)}, for an entry of our list or for the group with this rank that it is in."""
    asked = as_images(entry) if rank == "species" else {rank: getattr(entry, rank)}
    number, = count_each(links.visible_images(user), "image_asset", [Q(**{f"taxon__{name}": value for name, value in asked.items()})]
                         ) if asked else [0]
    return {"name": entry.scientific_name if rank == "species" else getattr(entry, rank), "rank": rank, "page": taxon_page(rank, entry, user),
            "images": (number, f"{reverse('beetles_image_browser')}?{urlencode(asked)}")}


def of_filters(asked, user):
    """For the species or the smallest group that the filters of the list ask for. None when they ask for none that is in our list."""
    for rank, field in (("species", "scientific_name"), *((rank, rank) for rank in reversed(RANKS))):
        entry = rank in asked and Taxon.objects.filter(**{f"{field}__iexact": " ".join(asked[rank].split())}).first()
        if entry:
            return more_about(rank, entry, user)
    return None


def of_a_name(said, user, entry=None):
    """
    For the name in the box of a form, and with its samples too. `entry` is what it is in our list, when that is known already. Of a name
    that is not in the list, or not ready yet, it is about the group that it begins with. None when there is none.
    """
    entry = entry or names.entry_called(said)
    rank = "species" if links.is_species(entry) else ""
    if not rank:
        word = None if entry else (said.split() or [""])[0].casefold()   # None: the entry is that of a group
        entry = entry or Taxon.objects.filter(genus__iexact=word).order_by("pk").first()
        rank = next((rank for rank, name, _ in reversed(groups_of(entry, user) if entry else []) if word in (None, name.casefold())), "")
    if not rank:
        return None
    found, visible = more_about(rank, entry, user), visible_samples(user)
    asked = {rank: found["name"]}
    return found | {"samples": (browse.narrow(visible, asked, visible, False, user)[0].count(), f"{reverse('samples')}?{urlencode(asked)}")}


def tools(user, sample=None, vial=None):
    """
    [(what it is called, its address)]: what can help to say which species a beetle is. When only its group is known, the key and the
    Taxonomy Browser start there. A beetle that is not here yet has no sample, but it can have a `vial`.
    """
    entry = sample and sample.current and sample.current.taxon
    groups = groups_of(entry, user) if entry else []
    rank, group, its_page = groups[-1] if groups else ("", "", "")
    found = []
    number = vial and vial.number
    if (links.images_of([sample], user) if sample else links.images_of_vial(number, user)).exists():   # those of a vial can be of another beetle in it
        page = links.page((links.VIAL, number)) if number else links.page_of(sample)
        found.append(("Images of this vial" if number else "Its images", f"{page}#sample-images"))
    if may_open(user, IDENTIFY):   # nothing of the lab gets into the gallery by accident: "Don't keep my image" is ticked there
        found.append(("IBBI-AI looks at a photo", f"{reverse(IDENTIFY.url_name)}?keep_image=0"))
    if may_open(user, KEY):
        only_there = group and not links.is_species(entry)
        found.append(("Identification key", reverse(KEY.url_name) + (f"?{urlencode({'scope': f'{rank}:{group}'})}" if only_there else "")))
    if has_area(user, TAXONOMY_BROWSE):
        found.append(("Taxonomy browser", its_page or reverse("taxonomy_browser")))
    return found
