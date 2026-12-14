"""
Where the name of a taxon leads: for now the Taxonomy Browser, opened at that taxon.

taxon_url() is the one place that builds these addresses, so pointing them at another page (one page per species or
genus) is a change to that function only. add_links() puts them on IBBI-AI's answer for the AI page: each name the
model gives that is in our species list gets one, so a visitor can see what that taxon is and what we know about it.
A name we do not have gets none and stays plain text on the page.
"""
import logging
from urllib.parse import urlencode

from django.urls import reverse

from beetlesgallery.tools import ibbi_models

from .models import Taxon

logger = logging.getLogger(__name__)

LEVELS = ibbi_models.LEVELS   # subfamily, tribe, genus, species
RANKS = LEVELS[:-1]           # the ranks above the species, top first


def taxon_url(rank, species_id="", subfamily="", tribe="", genus=""):
    """
    The address for one taxon of ours, or "" when what it needs is missing. A species goes by its id. A subfamily,
    tribe or genus goes by its name and the ranks above it, spelled as in our species list: the Taxonomy Browser
    opens its tree down to there and no deeper.
    """
    if rank == "species":
        query = [("species", species_id)]
    elif rank in RANKS:
        query = [("subfamily", subfamily), ("tribe", tribe), ("genus", genus)][:RANKS.index(rank) + 1]
    else:
        return ""
    if not query[-1][1]:
        return ""
    return reverse("taxonomy_browser") + "?" + urlencode([(key, value) for key, value in query if value])


def _key(name):
    """A name as it is compared: the service's underscores and spacing tidied, case ignored."""
    return ibbi_models.clean(name).lower()


def _boxes(answer):
    """[(box, {rank: what the model says at that rank})] for an answer's boxes; only the shapes the page reads."""
    detections = answer.get("detections") if isinstance(answer, dict) else None
    boxes = []
    for det in detections if isinstance(detections, list) else []:
        if isinstance(det, dict):
            levels = det.get("levels")
            levels = levels if isinstance(levels, dict) else {}   # a one-step detector gives no ranks
            boxes.append((det, {rank: levels[rank] for rank in LEVELS if isinstance(levels.get(rank), dict)}))
    return boxes


def _reported(det, levels):
    """(rank, name) a box is reported as: the deepest rank the model is sure of. (None, None) when it is sure of none."""
    if not isinstance(det.get("levels"), dict):
        return "species", det.get("species") or det.get("label")   # a one-step detector only names a species
    try:
        depth = int(det.get("depth", len(LEVELS)))
    except (TypeError, ValueError, OverflowError):
        return None, None
    rank = LEVELS[depth - 1] if 1 <= depth <= len(LEVELS) else None
    return (rank, levels[rank].get("taxon")) if rank in levels else (None, None)


def _ours(boxes):
    """
    {rank: {name key: (the name as we spell it, what taxon_url needs for it)}} for the names in ``boxes`` that are
    in our species list. One read of that list, however many names and boxes there are: a subfamily alone matches
    most of it, so asking the database for the matching rows only would save nothing.
    """
    wanted = {rank: set() for rank in LEVELS}
    for det, levels in boxes:
        for rank, level in levels.items():
            wanted[rank].add(_key(level.get("taxon")))
        rank, name = _reported(det, levels)
        if rank:
            wanted[rank].add(_key(name))
    for names in wanted.values():
        names.discard("")
    ours = {rank: {} for rank in LEVELS}
    if not any(wanted.values()):
        return ours
    # In the order of their keys, so the same row answers every time when two rows share a name
    for *above, species_id, name in Taxon.objects.order_by("pk").values_list(*RANKS, "valid_species_id", "scientific_name"):
        above = [(value or "").strip() for value in above]
        for depth, rank in enumerate(RANKS, 1):
            key = above[depth - 1].lower()
            if key in wanted[rank]:
                ours[rank].setdefault(key, (above[depth - 1], dict(zip(RANKS[:depth], above))))
        key = _key(name)
        if key in wanted["species"]:
            ours["species"].setdefault(key, (name.strip(), {"species_id": species_id}))
    return ours


def add_links(answer):
    """
    Add our links to IBBI-AI's answer, in place: "link" on each rank of each box (its "levels") whose name is in our
    species list, and "best_taxon" ({"rank", "name", "link"}) on each box whose reported name is. Names are matched
    whatever their case, and the link uses our spelling. A name we do not have gets nothing.

    One query for the whole answer, however many boxes it has. The classification matters more than its links: any
    problem here is logged and the answer goes out without them.
    """
    try:
        boxes = _boxes(answer)
        # The page links only where we say so: nothing of the kind passes from the service.
        for det, levels in boxes:
            det.pop("best_taxon", None)
            for level in levels.values():
                level.pop("link", None)
        ours = _ours(boxes)
        for det, levels in boxes:
            for rank, level in levels.items():
                found = ours[rank].get(_key(level.get("taxon")))
                if found:
                    level["link"] = taxon_url(rank, **found[1])
            rank, name = _reported(det, levels)
            found = ours[rank].get(_key(name)) if rank else None
            if found:
                det["best_taxon"] = {"rank": rank, "name": found[0], "link": taxon_url(rank, **found[1])}
    except Exception:
        logger.exception("Could not add taxon links to IBBI-AI's answer")
