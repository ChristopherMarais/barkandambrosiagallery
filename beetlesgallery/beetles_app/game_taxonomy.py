"""
Shared full-taxonomy and ID-provenance serializer for game review screens across all 8 modes.

Reuses ``game_answer_review._beetle_entry`` and ``game_answer_review.Opinions`` so every mode
(Naming, Similarity, Odd One Out, Find Them All, Aspect, Morphology Map, Morphology Picker,
and Fact Check) renders full taxonomic lineage (Subfamily -> Tribe -> Genus -> Species) with
consistent source colors per ``docs/design_theme.md``:
- Green (``truth``): Validated / curator-verified ID
- Blue (``ai``): IBBI-AI prediction
- Purple (``players`` / ``expert``): Community player consensus (glowing when expert-backed)
"""
from . import game, game_answer_review, game_feedback, game_scoring, taxon_links
from .models import Taxon

RANK_META = (
    ("subfamily", "SF", "Subfamily", False),
    ("tribe", "T", "Tribe", False),
    ("genus", "G", "Genus", True),
    ("species", "S", "Species", True),
)
RANK_META_MAP = {rank: (abbr, label, italic) for rank, abbr, label, italic in RANK_META}

SOURCE_DOT_LABELS = {
    "truth": "Validated ID",
    "ai": "AI ID",
    "players": "Player ID",
    "expert": "Player ID, backed by an expert",
}


def _clean(value):
    return str(value or "").strip()


def _species_page_url(taxon, anchor=""):
    sp_id = _clean(getattr(taxon, "valid_species_id", ""))
    if not sp_id:
        return ""
    return taxon_links.species_browser_url(sp_id, anchor=anchor.lstrip("#"))


def _build_payload(
    *,
    validated,
    source,
    source_label,
    dots,
    ranks,
    sure=None,
    votes=None,
    experts=0,
    species_url="",
):
    by_rank = {r["rank"]: r["name"] for r in ranks}
    subfamily = by_rank.get("subfamily", "")
    tribe = by_rank.get("tribe", "")
    genus = by_rank.get("genus", "")
    species = by_rank.get("species", "")
    has_any = any(bool(r["name"]) for r in ranks)
    if not has_any:
        return None
    ancestors = [p for p in (subfamily, tribe) if p]
    if genus and not species:
        ancestors.append(genus)
    full_parts = [
        {
            "rank": r["rank"],
            "abbr": r["abbr"],
            "label": r["label"],
            "name": r["name"],
            "italic": r["italic"],
            "url": r.get("url") or "",
        }
        for r in ranks
        if r["name"]
    ]
    return {
        "validated": bool(validated),
        "source": source,
        "source_label": source_label,
        "dots": list(dots),
        "sure": sure,
        "votes": votes,
        "experts": int(experts or 0),
        "subfamily": subfamily,
        "tribe": tribe,
        "genus": genus,
        "species": species,
        "ancestors": ancestors,
        "ancestors_text": " \u00b7 ".join(ancestors),
        "ranks": ranks,
        "non_empty_ranks": full_parts,
        "has_any": True,
        "species_url": species_url,
    }


def taxon_taxonomy(taxon, *, validated=True, source="truth", source_label="", dots=None, species_url="", anchor=""):
    """Build a standardized full 4-rank taxonomy dict from a ``Taxon`` instance."""
    if taxon is None:
        return None
    label_map = game_feedback._label(taxon) or {}
    subfamily = _clean(label_map.get("subfamily"))
    tribe = _clean(label_map.get("tribe"))
    genus = _clean(label_map.get("genus"))
    species = _clean(label_map.get("species"))
    if not species and not genus:
        sci = _clean(getattr(taxon, "scientific_name", ""))
        if sci:
            species = sci
    rank_values = {
        "subfamily": subfamily,
        "tribe": tribe,
        "genus": genus,
        "species": species,
    }
    rank_urls = taxon_links.taxon_urls_for_taxon(taxon, anchor=anchor)
    resolved_url = species_url or rank_urls.get("species") or _species_page_url(taxon, anchor=anchor)
    if resolved_url:
        rank_urls["species"] = resolved_url
    dot_list = list(dots) if dots is not None else (["truth"] if validated else [])
    ranks = []
    for rank, abbr, label, italic in RANK_META:
        name = rank_values[rank]
        ranks.append({
            "rank": rank,
            "abbr": abbr,
            "label": label,
            "name": name,
            "italic": italic,
            "url": rank_urls.get(rank, "") if name else "",
            "source": source if name else "",
            "dots": list(dot_list) if name else [],
            "sure": None,
        })
    resolved_label = source_label or ("Validated ID" if validated else "Unverified ID")
    return _build_payload(
        validated=validated,
        source=source,
        source_label=resolved_label,
        dots=dot_list,
        ranks=ranks,
        species_url=resolved_url,
    )


def batch_opinions(rois, player_id=None):
    """Preload AI + community Naming opinions for all unvalidated ROIs in one batched lookup."""
    unvalidated_ids = [
        roi.id
        for roi in (rois or ())
        if roi is not None and not game_scoring.is_truth(roi)
    ]
    if not unvalidated_ids:
        return None
    return game_answer_review.Opinions(player_id, unvalidated_ids)


def roi_taxonomy(roi, *, player_id=None, opinions=None, fallback_taxon=None, species_url="", anchor="", url_map=None):
    """
    Build full 4-rank taxonomy + ID provenance for a ``Beetles`` ROI.

    - Validated ROI (``game_scoring.is_truth(roi)``): Green ``truth`` ("Validated ID").
    - Unvalidated ROI with IBBI-AI and/or community player Naming opinions: Blue ``ai`` ("AI ID"),
      Purple ``players`` / glowing ``expert`` ("Player ID"), or both ("AI ID · Player ID").
    - Unvalidated ROI with no AI/player opinions yet but a draft ``roi.taxon`` (or ``fallback_taxon``):
      Full lineage marked ``unverified`` ("Unverified ID").
    - Completely unnamed ROI with no opinions or taxon: ``None``.
    """
    if roi is None:
        if fallback_taxon is not None:
            return taxon_taxonomy(
                fallback_taxon,
                validated=False,
                source="unverified",
                source_label="Unverified ID",
                dots=[],
                species_url=species_url,
                anchor=anchor,
            )
        return None

    if game_scoring.is_truth(roi):
        return taxon_taxonomy(
            roi.taxon,
            validated=True,
            source="truth",
            source_label="Validated ID",
            dots=["truth"],
            species_url=species_url,
            anchor=anchor,
        )

    if opinions is None:
        opinions = game_answer_review.Opinions(player_id, [roi.id])
    entry = game_answer_review._beetle_entry(roi, opinions)
    if entry and any(_clean(r.get("name")) for r in (entry.get("ranks") or ())):
        resolved_map = url_map
        if resolved_map is None:
            pairs = [
                (r["rank"], _clean(r.get("name")))
                for r in entry["ranks"]
                if _clean(r.get("name"))
            ]
            resolved_map = taxon_links.resolve_rank_urls(pairs, anchor=anchor) if pairs else {}
        ranks = []
        deepest = None
        sp_rank_url = ""
        for r in entry["ranks"]:
            rk = r["rank"]
            abbr, label, italic = RANK_META_MAP[rk]
            name = _clean(r.get("name"))
            rk_url = (r.get("url") or taxon_links.lookup_rank_url(resolved_map, rk, name)) if name else ""
            if rk == "species" and rk_url:
                sp_rank_url = rk_url
            item = {
                "rank": rk,
                "abbr": abbr,
                "label": label,
                "name": name,
                "italic": italic,
                "url": rk_url,
                "source": r.get("source") or "",
                "dots": list(r.get("dots") or ()),
                "sure": r.get("sure"),
            }
            ranks.append(item)
            if name:
                deepest = r
        dots = list((deepest or {}).get("dots") or ())
        src = (deepest or {}).get("source") or entry.get("source") or ""
        if src == "players" and (deepest or {}).get("expert"):
            src = "expert"
        src_label = (deepest or {}).get("label") or game_answer_review.ID_LABEL.get(
            "players" if src == "expert" else src, ""
        )
        pl_col = ((deepest or {}).get("columns") or {}).get("players") or {}
        resolved_url = species_url or sp_rank_url or (
            _species_page_url(roi.taxon, anchor=anchor) if getattr(roi, "taxon", None) else ""
        )
        if resolved_url:
            for item in ranks:
                if item["rank"] == "species" and item["name"] and not item["url"]:
                    item["url"] = resolved_url
        return _build_payload(
            validated=False,
            source=src,
            source_label=src_label,
            dots=dots,
            ranks=ranks,
            sure=(deepest or {}).get("sure"),
            votes=pl_col.get("votes") if pl_col else (deepest or {}).get("votes"),
            experts=pl_col.get("experts", 0) if pl_col else 0,
            species_url=resolved_url,
        )

    draft_taxon = getattr(roi, "taxon", None) or fallback_taxon
    if draft_taxon is not None:
        return taxon_taxonomy(
            draft_taxon,
            validated=False,
            source="unverified",
            source_label="Unverified ID",
            dots=[],
            species_url=species_url,
            anchor=anchor,
        )
    return None


def subject_taxonomy(subject, *, taxa_by_sp=None, species_url="", anchor=""):
    """
    Build full 4-rank taxonomy for a Knowledge Graph subject string
    (``species:<valid_species_id>``, ``genus:<name>``, ``tribe:<name>``, ``subfamily:<name>``).
    """
    raw = _clean(subject)
    if not raw or ":" not in raw:
        return None
    rank, _, ident = raw.partition(":")
    rank = rank.strip().lower()
    ident = ident.strip()
    if not ident:
        return None

    if rank == "species":
        taxon = taxa_by_sp.get(ident) if isinstance(taxa_by_sp, dict) else None
        if taxon is None:
            taxon = Taxon.objects.filter(valid_species_id=ident).first()
        if taxon is None:
            return None
        return taxon_taxonomy(
            taxon,
            validated=True,
            source="truth",
            source_label="",
            dots=[],
            species_url=species_url,
            anchor=anchor,
        )

    if rank in game.RANKS:
        taxon = Taxon.objects.filter(**{f"{rank}__iexact": ident}).first()
        if taxon is None:
            return None
        keep = set(game.RANKS[: game.RANKS.index(rank) + 1])
        rank_urls = taxon_links.taxon_urls_for_taxon(taxon, anchor=anchor)
        ranks = []
        for rk, abbr, label, italic in RANK_META:
            name = _clean(getattr(taxon, rk, "")) if rk in keep else ""
            ranks.append({
                "rank": rk,
                "abbr": abbr,
                "label": label,
                "name": name,
                "italic": italic,
                "url": rank_urls.get(rk, "") if name else "",
                "source": "truth" if name else "",
                "dots": [],
                "sure": None,
            })
        return _build_payload(
            validated=True,
            source="truth",
            source_label="",
            dots=[],
            ranks=ranks,
            species_url=species_url,
        )
    return None


def subjects_taxonomy_map(subjects):
    """Batch-load ``{subject: taxonomy_dict}`` for a collection of KG subject strings (1 DB query for species)."""
    clean_subjs = sorted({_clean(s) for s in (subjects or ()) if _clean(s)})
    sp_ids = [s.partition(":")[2] for s in clean_subjs if s.startswith("species:") and s.partition(":")[2]]
    taxa_by_sp = (
        {t.valid_species_id: t for t in Taxon.objects.filter(valid_species_id__in=sp_ids)}
        if sp_ids
        else {}
    )
    out = {}
    for subj in clean_subjs:
        tax = subject_taxonomy(subj, taxa_by_sp=taxa_by_sp)
        if tax is not None:
            out[subj] = tax
    return out

