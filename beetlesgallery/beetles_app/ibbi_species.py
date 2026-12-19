"""
What each IBBI-AI model can name, for the IBBI-AI page's "See which" tree: subfamily, tribe, genus, species.

The lists are beetlesgallery/data/ibbi_species/<list>.csv (scripts/ibbi_species_lists.py rebuilds them from the models);
each model in ibbi_models.MODELS names its list. A species that is in the gallery's species list links to it in the
Taxonomy Browser.
"""
import csv
import threading
from functools import lru_cache

from django.conf import settings
from django.core.cache import cache

from beetlesgallery.tools import ibbi_models

DATA_DIR = settings.BASE_DIR / "beetlesgallery" / "data" / "ibbi_species"
PAGE_DATA_CACHE_TTL = 3600

_local_lock = threading.Lock()
_local_page_data = None   # (taxa_ver, payload)


@lru_cache(maxsize=None)
def rows(list_id):
    """(subfamily, tribe, genus, species) for every species in a list, sorted."""
    with open(DATA_DIR / f"{list_id}.csv", newline="", encoding="utf-8") as fh:
        return tuple(sorted(tuple(row[level] for level in ibbi_models.LEVELS) for row in csv.DictReader(fh)))


@lru_cache(maxsize=1)
def _all_model_species():
    """Unique species names across every configured IBBI model list."""
    list_ids = dict.fromkeys(spec["species_list"] for spec in ibbi_models.MODELS.values())
    names = set()
    for list_id in list_ids:
        for _subfamily, _tribe, _genus, species in rows(list_id):
            names.add(species)
    return frozenset(names)


def counts(list_id):
    """How many subfamilies, tribes, genera and species a list holds."""
    return {level: len({row[i] for row in rows(list_id)}) for i, level in enumerate(ibbi_models.LEVELS)}


def tree(list_id, species_ids=None):
    """
    The list as a tree: [{"name": subfamily, "children": [{"name": tribe, "children": [{"name": genus,
    "children": [{"name": species, "id": valid_species_id or None}]}]}]}], each level sorted by name.
    """
    species_ids = species_ids or {}
    out, nodes = [], {}
    for subfamily, tribe, genus, species in rows(list_id):
        parent = out
        for path in ((subfamily,), (subfamily, tribe), (subfamily, tribe, genus)):
            if path not in nodes:
                nodes[path] = {"name": path[-1], "children": []}
                parent.append(nodes[path])
            parent = nodes[path]["children"]
        parent.append({"name": species, "id": species_ids.get(species)})
    return out


def _gallery_species_ids():
    """Species name -> its id in the gallery's species list (narrowed to species the AI models can name)."""
    from .models import Taxon

    target_species = _all_model_species()
    if not target_species:
        return {}
    return {
        name: str(pk)
        for name, pk in Taxon.objects.filter(scientific_name__in=target_species).values_list(
            "scientific_name", "valid_species_id"
        )
    }


def _build_page_data():
    ids = _gallery_species_ids()
    list_ids = list(dict.fromkeys(spec["species_list"] for spec in ibbi_models.MODELS.values()))
    return {
        "models": {
            key: {"label": spec["label"], "kind": spec["kind"], "list": spec["species_list"]}
            for key, spec in ibbi_models.MODELS.items()
        },
        "lists": {list_id: {"counts": counts(list_id), "tree": tree(list_id, ids)} for list_id in list_ids},
    }


def page_data():
    """What the IBBI-AI page needs: each model's label, kind and list, and each list's counts and tree."""
    global _local_page_data
    from . import taxonomy_cache

    taxa_ver = taxonomy_cache.get_taxa_version()
    with _local_lock:
        if _local_page_data is not None and _local_page_data[0] == taxa_ver:
            return _local_page_data[1]

    cache_key = f"ibbi_species:page_data:v1:{taxa_ver}"
    data = None
    try:
        data = cache.get(cache_key)
    except Exception:
        data = None

    if data is None:
        data = _build_page_data()
        try:
            cache.set(cache_key, data, PAGE_DATA_CACHE_TTL)
        except Exception:
            pass

    with _local_lock:
        _local_page_data = (taxa_ver, data)
    return data


def summary(key):
    """The line under the model picker: "Names 400 species in 115 genera." """
    c = counts(ibbi_models.MODELS[key]["species_list"])
    return f"Names {c['species']} species in {c['genus']} genera."
