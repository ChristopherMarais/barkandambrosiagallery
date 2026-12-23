"""
Which of our species a name of the lab is (docs/samples.md, "The lab's names and ours").

The lab has a species list of its own, and its numbers have nothing to do with ours. All there is to go by is the name: what
a species is called here, what it was called before, and the ways in which people write the same name. This works on one row
of the lab's list (models.Taxon) and knows nothing of samples or images, so the answer can be kept with the name.
"""
import re
from collections import defaultdict
from difflib import get_close_matches
from html import unescape
from typing import NamedTuple

from beetlesgallery.beetles_app.game_taxa import is_placeholder_species
from beetlesgallery.beetles_app.models import Synonym, Taxon

from .shown import filled

# How a name was found
SAME, OLDER, OTHERWISE, NOT_FOUND = "same name", "older name", "written another way", "not found"

RANKS = ("genus", "subtribe", "tribe", "subfamily")   # the groups in our list, the smallest first
EPITHET = re.compile(r"(?:\d+-)?[a-z]+(?:-[a-z]+)*")   # "sp_12", "X27" and "cf." are not
NO_EPITHET = {"sp", "spp", "cf", "aff", "nr", "indet", "undetermined", "unidentified", "unknown"}
# An epithet follows its genus (niger, nigra, nigrum), and people write -i and -ii for the same name
ENDING = re.compile(r"(?:i?(?:us|a|um|or|is|e|i|ae)|er|e?ra|e?rum)$")
YEAR = re.compile(r"\b(?:1[789]|20)\d\d\b")


class Species(NamedTuple):
    """One of our species, or a subspecies."""
    id: int   # of its row in our list, beetles_app.Taxon
    name: str
    tribe: str


class Group(NamedTuple):
    """A genus, subtribe, tribe or subfamily in our list."""
    rank: str
    name: str
    id: int | None   # of the row for a beetle of which only the group is known: "Xyleborus sp. undetermined"


class Answer(NamedTuple):
    """What a name of the lab is in our list."""
    how: str
    is_species: bool             # False for a genus, a tribe or a morphospecies: the lab has only a group
    species: tuple = ()          # ours; several when it can be more than one
    group: Group | None = None   # without a species: the smallest group of ours it is in

    @property
    def confirm(self):
        """Only a suggestion: a person has to say whether it is right."""
        return self.how == OTHERWISE or len(self.species) > 1


def words(name):
    """The words of a name, without markup and without what is in brackets: an author, or a subgenus."""
    return re.sub(r"<[^>]*>|\([^)]*\)", " ", unescape(filled(name))).split()


def as_species(name):
    """A name as far as the species, for comparing: "genus epithet". A subspecies counts as its species."""
    return " ".join(words(name)[:2]).lower()


def species_here(name):
    """The same for one of our names; empty for no name, or only a group ("Xyleborus sp. undetermined")."""
    epithet = words(name)[1:2]
    return as_species(name) if epithet and not is_placeholder_species(epithet[0]) else ""


def is_species(name):
    """Whether a row of the lab's list says that it is a species."""
    rank, epithet = filled(name.taxonRank).lower() or "species", words(name.scientificName)[1:2]
    return (rank.startswith(("species", "subsp")) and bool(epithet) and epithet[0] not in NO_EPITHET
            and EPITHET.fullmatch(epithet[0]) is not None)


def year_in(text):
    found = YEAR.search(text or "")
    return int(found[0]) if found else None


class OurNames:
    """Our species list, read once, in two queries, to look up names of the lab: OurNames().find(name)."""

    def __init__(self):
        self.now = {}                      # {a name: the species}
        self.before = defaultdict(set)     # {an older name: the species it was used for}
        self.epithets = defaultdict(set)   # {an epithet without its ending: (genus, year, species) of the names with it}
        self.genera = defaultdict(set)     # {a genus: the epithets in it, now or before, without their ending}
        self.groups = {}                   # {a genus, tribe ...: the group}
        species = {}
        for pk, name, author, *groups in Taxon.objects.order_by("-pk").values_list(
                "pk", "scientific_name", "scientific_name_authority", *RANKS):
            for rank, group in zip(RANKS, groups):
                if group:
                    self._add_group(rank, group, pk if (name or "").lower() == f"{group} sp. undetermined".lower() else None)
            if species_here(name):
                self.now[name.lower()] = species[pk] = Species(pk, name, groups[RANKS.index("tribe")] or "")
                if is_species_itself(name):
                    self.now[species_here(name)] = species[pk]
                self._add_epithet(name, author, species[pk])
        for pk, name, author in Synonym.objects.values_list(
                "taxon", "described_scientific_name", "described_scientific_name_authority"):
            if pk in species and len((name or "").split()) > 1:
                self.before[name.lower()].add(species[pk])
                self._add_epithet(name, author, species[pk])

    def _add_group(self, rank, name, pk):
        """Our list also has a tribe in the place of a genus ("Ipini sp. undetermined"): the higher rank is the right one."""
        known = self.groups.get(name.lower(), Group(rank, name, None))
        self.groups[name.lower()] = Group(max(rank, known.rank, key=RANKS.index), known.name, pk or known.id)

    def _add_epithet(self, name, author, species):
        genus, epithet = name.lower().split()[:2]
        stem = ENDING.sub("", epithet)
        self.epithets[stem].add((genus, year_in(author), species))
        self.genera[genus].add(stem)

    def find(self, name):
        """The answer for one row of the lab's list."""
        how, species = self._look_up(name.scientificName)
        if not species and not is_species(name):
            return self._group(name)
        # The lab's own list has the name it uses now, and the first one, for the same species
        accepted = self._look_up(name.acceptedNameUsage)[1]
        if species and accepted:   # it says which of several is meant; or the two lists do not agree, and it can be either
            species = [one for one in species if one in accepted] or [*species, *accepted]
        elif not species:
            how, species = OLDER, accepted or self._look_up(name.originalNameUsage)[1]
        if not species:
            how, species = OTHERWISE, self._written_another_way(name)
        if not species:
            return Answer(NOT_FOUND, True, group=self._group(name).group)
        return Answer(how, True, tuple(species))

    def _look_up(self, said):
        """(SAME or OLDER, the species of ours with this name)"""
        said = words(said)
        for length in (3, 2):   # the third word is a subspecies, or already the author
            name = " ".join(said[:length]).lower()
            if name in self.now:
                return SAME, [self.now[name]]
            if name in self.before:
                return OLDER, in_order(self.before[name])
        return NOT_FOUND, []

    def _group(self, name):
        """For a name that is no species of ours: the smallest group of ours it is in."""
        for how, said in ((SAME, name.scientificName), (OLDER, name.acceptedNameUsage), (NOT_FOUND, name.taxonGenus),
                          (NOT_FOUND, name.taxonSubtribe), (NOT_FOUND, name.taxonTribe), (NOT_FOUND, name.taxonSubfamily)):
            group = self.groups.get("".join(words(said)[:1]).lower())
            if group:
                return Answer(how, False, group=group)
        return Answer(NOT_FOUND, False)

    def _written_another_way(self, name):
        """
        For a species that is not in our list by any of its names. Mostly it is there with another ending, with a letter more
        or less, or in another genus. Another genus only counts in the same tribe, and when the years do not say otherwise:
        tried on names that are in our list, by hiding them, in another tribe it was hardly ever the same beetle. The way it
        is now, 92 in 100 of the suggestions were right (docs/samples.md).
        """
        genus, epithet = as_species(name.scientificName).split()
        stem, year, tribe = ENDING.sub("", epithet), year_in(name.scientificName), filled(name.taxonTribe)

        def of_the_year(names):
            return {known for known in names if not (year and known[1] and abs(year - known[1]) > 2)}

        def in_genus(stem):
            return {known for known in self.epithets.get(stem, ()) if known[0] == genus}

        found = in_genus(stem)
        for alike in get_close_matches(stem, self.genera.get(genus, ()), cutoff=.85):   # the most alike first
            found = found or of_the_year(in_genus(alike))
        found = found or of_the_year({known for known in self.epithets.get(stem, ()) if tribe and known[2].tribe == tribe})
        return in_order({species for _genus, _year, species in found})


def is_species_itself(name):
    """No for a subspecies. A species that has some is in our list as "Ips calligraphus calligraphus", and only so."""
    return len(set(name.lower().split())) == 2


def in_order(species):
    """By name, and each species once: a subspecies only when it is not about the species itself."""
    found = {}
    for one in sorted(species, key=lambda one: (as_species(one.name), not is_species_itself(one.name), one.name)):
        found.setdefault(as_species(one.name), one)
    return list(found.values())
