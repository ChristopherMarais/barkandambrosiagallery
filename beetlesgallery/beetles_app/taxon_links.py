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
_GROUP_RANKS = ("subfamily", "tribe", "subtribe", "genus")


def species_browser_url(species_id, *, anchor="", edit=False):
    """Taxonomy Browser (or Taxonomy Edit) URL focused on one valid species ID."""
    if not species_id:
        return ""
    base = reverse("taxonomy_edit" if edit else "taxonomy_browser")
    url = f"{base}?{urlencode({'species': species_id})}"
    return f"{url}#{anchor}" if anchor else url


def subject_browser_url(subject, *, anchor="", edit=False):
    """Taxonomy Browser (or Taxonomy Edit) URL focused on a KG subject (species:<id> or <rank>:<name>)."""
    if not subject:
        return ""
    rank, _, ident = str(subject).partition(":")
    if not ident:
        return ""
    if rank == "species":
        return species_browser_url(ident, anchor=anchor, edit=edit)
    if rank in _GROUP_RANKS:
        first = Taxon.objects.filter(**{rank: ident}).first()
        above = [
            (r, getattr(first, r))
            for r in _GROUP_RANKS
            if first and _GROUP_RANKS.index(r) < _GROUP_RANKS.index(rank) and getattr(first, r)
        ]
        base = reverse("taxonomy_edit" if edit else "taxonomy_browser")
        url = f"{base}?{urlencode([*above, (rank, ident)])}"
        return f"{url}#{anchor}" if anchor else url
    return species_browser_url(ident, anchor=anchor, edit=edit)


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


def _is_unrecognised(det):
    """True when the model could not place the box at any rank or labelled it unrecognised."""
    depth = det.get("depth")
    if isinstance(depth, (int, float)) and not isinstance(depth, bool) and depth == 0:
        return True
    label = det.get("label")
    if isinstance(label, str):
        norm = _key(label)
        if norm in ("unrecognised", "unrecognized") or "not a known" in norm:
            return True
    return False


def _species_name(det, levels):
    """The species name for a box, from its levels or top-level species/label."""
    if "species" in levels and isinstance(levels["species"].get("taxon"), str):
        return levels["species"]["taxon"]
    for field in ("species", "label"):
        value = det.get(field)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _ours(boxes):
    """
    {rank: {name key: (the name as we spell it, what taxon_url needs for it, ...)}} for the names in ``boxes`` that
    are in our species list. Species entries include a third element with non-empty taxonomy ranks from Taxon.
    One read of that list, however many names and boxes there are: a subfamily alone matches most of it, so asking
    the database for the matching rows only would save nothing.
    """
    wanted = {rank: set() for rank in LEVELS}
    for det, levels in boxes:
        for rank, level in levels.items():
            wanted[rank].add(_key(level.get("taxon")))
        rank, name = _reported(det, levels)
        if rank:
            wanted[rank].add(_key(name))
        species_name = _species_name(det, levels)
        if species_name:
            wanted["species"].add(_key(species_name))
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
            clean_name = name.strip()
            taxonomy = {k: v for k, v in (*zip(RANKS, above), ("species", clean_name)) if v}
            ours["species"].setdefault(key, (clean_name, {"species_id": species_id}, taxonomy))
    return ours


def _reconcile_detection(det, levels):
    """Defensively reconcile hierarchical levels/depth/label/confidence in place (covers older Modal deploys too)."""
    if not isinstance(det.get("levels"), dict) or not levels:
        return
    raw_depth = det.get("depth")
    if isinstance(raw_depth, bool) or not isinstance(raw_depth, int) or not (0 <= raw_depth <= len(LEVELS)):
        return
    if not any("known" in level for level in levels.values()):
        return
    reported = det.get("label") if isinstance(det.get("label"), str) else ""
    reconciled, eff_depth, label, conf = ibbi_models.reconcile_hierarchy(levels, raw_depth, reported=reported)
    changed = eff_depth != raw_depth
    for rank, rec_level in reconciled.items():
        if rank in levels and isinstance(rec_level, dict) and levels[rank].get("known") != rec_level.get("known"):
            levels[rank]["known"] = rec_level["known"]
            changed = True
    if changed:
        det["depth"] = eff_depth
        det["label"] = label
        if eff_depth >= 1 and conf is not None:
            det["confidence"] = conf
    elif 1 <= eff_depth < len(LEVELS) and isinstance(det.get("label"), str) and label:
        det["label"] = label


def add_links(answer):
    """
    Add our links to IBBI-AI's answer, in place: "link" on each rank of each box (its "levels") whose name is in our
    species list, "best_taxon" ({"rank", "name", "link"}) on each box whose reported name is, and "taxonomy" (non-empty
    subfamily/tribe/genus/species from Taxon) when the box's species is in our species list. Also reconciles monotonic
    taxonomic hierarchy flags and normalises unrecognised boxes to the short lowercase label "unrecognised". Names are
    matched whatever their case, and the link uses our spelling. A name we do not have gets nothing.

    One query for the whole answer, however many boxes it has. The classification matters more than its links: any
    problem here is logged and the answer goes out without them.
    """
    try:
        boxes = _boxes(answer)
        # The page links only where we say so: nothing of the kind passes from the service.
        for det, levels in boxes:
            det.pop("best_taxon", None)
            det.pop("taxonomy", None)
            for level in levels.values():
                level.pop("link", None)
            _reconcile_detection(det, levels)
            if _is_unrecognised(det):
                det["label"] = "unrecognised"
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
            sp_found = ours["species"].get(_key(_species_name(det, levels)))
            if sp_found and sp_found[2]:
                det["taxonomy"] = dict(sp_found[2])
    except Exception:
        logger.exception("Could not add taxon links to IBBI-AI's answer")
