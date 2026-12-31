"""
Which of our species a name of the lab is (docs/samples.md, "The lab's names and ours").

The lab has a species list of its own, and its numbers have nothing to do with ours. All there is to go by is the name: what
a species is called here, what it was called before, and the ways in which people write the same name. OurNames looks that up.

What is found is kept with the name (models.Name), and all samples with that name follow. When it is not sure a person decides,
once for each name: decide(). When our own list is updated, everything is looked up again: look_again().
"""
import re
from collections import defaultdict
from difflib import get_close_matches
from html import unescape
from typing import NamedTuple
from unicodedata import category, normalize

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from beetlesgallery.beetles_app.game_taxa import is_placeholder_species
from beetlesgallery.beetles_app.models import Synonym, Taxon

from .at_the_lab import NAMES, NOTHING, letters, one_line
from .locking import for_a_load, updating
from .models import Identification, Load, Name
from .remembering import asked_once
from .rows import all_rows

Found = Name.Found

RANKS = ("genus", "subtribe", "tribe", "subfamily")   # the groups in our list, the smallest first
EPITHET = re.compile(r"(?:\d+-)?[a-z]+(?:-[a-z]+)*")   # "sp_12", "X27" and "cf." are not
NO_EPITHET = {"sp", "spp", "cf", "aff", "nr", "indet", "undetermined", "unidentified", "unknown"}
NEARLY_NONE = {"undet", "unid", "spec", "species", "subsp", "ssp", "nov", "ined"}   # with a full stop, or a number
A_WHOLE_WORD = re.compile(r"[^\W\d_]{4,}\.")   # with a full stop behind it. A shorter one is short for something
# An epithet follows its genus (niger, nigra, nigrum), and people write -i and -ii for the same name
ENDING = re.compile(r"(?:i?(?:us|a|um|or|is|e|i|ae)|er|e?ra|e?rum)$")
YEAR = re.compile(r"\b(?:1[789]|20)\d\d\b")
ALIKE = .85        # how much two epithets have to be alike: "minorr" and "minor" are, "minor" and "major" are not
ALMOST = .8        # the same for what somebody types. A person looks at it before anything happens
YEARS_APART = 2    # for the same name: people do not agree on the year in which many a book came out


# Looking it up

class Species(NamedTuple):
    """One of our species, or a subspecies."""
    id: str   # the species ID
    name: str
    tribe: str


class Group(NamedTuple):
    """A genus, subtribe, tribe or subfamily in our list."""
    rank: str
    name: str
    id: str | None   # the species ID of its row for a beetle of which only the group is known: "Xyleborus sp. undetermined"


def filled(row, column):
    """What the lab filled in, or "" when that says nothing."""
    value = one_line(row.get(column))
    return "" if value.casefold() in NOTHING else value


def words(name):
    """
    The words of a name, without markup, without what is in brackets (an author, or a subgenus), without the signs between them, and without
    letters that nobody sees: those come along from a web page or a PDF.
    """
    name = unescape(name or "")
    seen = name if name.isascii() else "".join(letter for letter in name if category(letter) != "Cf")
    said = [word for part in re.sub(r"<[^<>]*>|\([^()]*\)", " ", seen).split() if (word := part.strip(",;:"))]
    return [word[:-1] if A_WHOLE_WORD.fullmatch(word) and word[:-1].lower() not in NEARLY_NONE else word for word in said]


def as_species(name):
    """A name as far as the species, for comparing: "genus epithet". A subspecies counts as its species."""
    return " ".join(words(name)[:2]).lower()


def species_here(name):
    """The same for one of our names; empty for no name, or only a group ("Xyleborus sp. undetermined")."""
    epithet = words(name)[1:2]
    return as_species(name) if epithet and not is_placeholder_species(epithet[0]) else ""


def is_species_itself(name):
    """No for a subspecies. A species that has some is in our list as "Ips calligraphus calligraphus", and only so."""
    return len(set(name.lower().split())) == 2


def is_species(row):
    """Whether a row of the lab's list says that it is a species."""
    rank, epithet = filled(row, "taxonRank").lower() or "species", words(filled(row, "scientificName"))[1:2]
    return (rank.startswith(("species", "subsp")) and bool(epithet) and epithet[0] not in NO_EPITHET
            and EPITHET.fullmatch(epithet[0]) is not None)


def epithet_in(name):
    return "".join(words(name)[1:2]).lower()


def stem(epithet):
    return ENDING.sub("", epithet)


def alike(epithet, others):
    """
    The stems of those that are written almost like this epithet, the most alike first: compared as they are, and then without
    their endings. Tried with typing errors in 3 000 of our names: this way 95 in 100 are found, and with the stems alone 82.
    """
    stems = {other: stem(other) for other in others}
    found = [stems[other] for other in get_close_matches(epithet, stems, cutoff=ALIKE)]
    return list(dict.fromkeys(found + get_close_matches(stem(epithet), set(stems.values()), cutoff=ALIKE)))


def year_in(text):
    found = YEAR.search(text or "")
    return int(found[0]) if found else None


def in_order(species):
    """By name, and each species once: a subspecies only when it is not about the species itself."""
    found = {}
    for one in sorted(species, key=lambda one: (as_species(one.name), not is_species_itself(one.name), one.name)):
        found.setdefault(as_species(one.name), one)
    return list(found.values())


class OurNames:
    """Our species list, read once, in two queries, to look up names of the lab."""

    def __init__(self):
        self.ids = set()                   # every species ID in our list
        self.now = {}                      # {a name: the species}
        self.before = defaultdict(set)     # {an older name: the species it was used for}
        self.years = defaultdict(set)      # {(a name, the species ID): the years in which it was given}
        self.epithets = defaultdict(set)   # {an epithet without its ending: (genus, year, species) of the names with it}
        self.genera = defaultdict(set)     # {a genus: the epithets in it, now or before}
        self.groups = {}                   # {a genus, tribe ...: the group}
        species = {}
        for species_id, name, author, *groups in Taxon.objects.order_by("-pk").values_list(
                "valid_species_id", "scientific_name", "scientific_name_authority", *RANKS):
            self.ids.add(species_id)
            for rank, group in zip(RANKS, groups):
                if group:
                    self._add_group(rank, group, species_id if (name or "").lower() == f"{group} sp. undetermined".lower() else None)
            if species_here(name):
                species[species_id] = Species(species_id, name, groups[RANKS.index("tribe")] or "")
                for known in {name.lower(), species_here(name)} if is_species_itself(name) else {name.lower()}:
                    self.now[known] = species[species_id]
                    self._add_year(known, author, species_id)
                self._add_epithet(name, author, species[species_id])
        for species_id, name, author in Synonym.objects.values_list(
                "taxon__valid_species_id", "described_scientific_name", "described_scientific_name_authority"):
            if species_id in species and len((name or "").split()) > 1:
                self.before[name.lower()].add(species[species_id])
                self._add_year(name.lower(), author, species_id)
                self._add_epithet(name, author, species[species_id])

    def _add_group(self, rank, name, species_id):
        """Our list also has a tribe in the place of a genus ("Ipini sp. undetermined"): the higher rank is the right one."""
        known = self.groups.get(name.lower(), Group(rank, name, None))
        self.groups[name.lower()] = Group(max(rank, known.rank, key=RANKS.index), known.name, species_id or known.id)

    def _add_year(self, name, author, species_id):
        if year := year_in(author):
            self.years[name, species_id].add(year)

    def _add_epithet(self, name, author, species):
        genus, epithet = name.lower().split()[:2]
        self.epithets[stem(epithet)].add((genus, year_in(author), species))
        self.genera[genus].add(epithet)

    def find(self, row):
        """How one row of the lab's list was found in ours, and the species IDs that it can be, the best first."""
        found, species, fits = self._look_up(filled(row, "scientificName"))
        if not species and not is_species(row):
            return self._group(row)
        # The lab's own list has the name it uses now, and the first one, for the same species
        _, accepted, accepted_fits = self._look_up(filled(row, "acceptedNameUsage"))
        if species and accepted:   # it says which of several is meant; or the two lists do not agree, and it can be either
            species, fits = [one for one in species if one in accepted] or [*species, *accepted], fits or accepted_fits
        elif not species:
            found, species, fits = Found.OLDER, accepted, accepted_fits
        if not species:
            _, species, fits = self._look_up(filled(row, "originalNameUsage"))
        if species:
            return found if fits else Found.OTHER_YEAR, [one.id for one in species]
        if species := self._written_another_way(row):
            return Found.OTHERWISE, [one.id for one in species]
        return Found.NOT_FOUND, self._group(row)[1]   # a species that we do not have: all there is to offer is its group

    def _look_up(self, said):
        """
        (SAME or OLDER, the species of ours with this name, whether the year with it fits). The same name was sometimes given
        to two kinds of beetle, and then the year says which one is meant.
        """
        year, said = year_in(said), words(said)
        for length in (3, 2):   # the third word is a subspecies, or already the author
            name = " ".join(said[:length]).lower()
            now, before = [self.now[name]] if name in self.now else [], in_order(self.before.get(name, ()))
            for found, species in ((Found.SAME, now), (Found.OLDER, before)):
                if fitting := [one for one in species if self._fits(year, name, one.id)]:
                    return found, fitting, True
            if now or before:
                return Found.SAME if now else Found.OLDER, list(dict.fromkeys(now + before)), False
        return Found.NOT_FOUND, [], False

    def _fits(self, year, name, species_id):
        years = self.years.get((name, species_id))
        return not year or not years or min(abs(year - known) for known in years) <= YEARS_APART

    def _group(self, row):
        """
        For what is no species of ours: the smallest group of ours it is in that has a row "sp. undetermined". Sure when it was
        found by its name. Where the lab has put it in its own list is only good for a suggestion: weevils of other
        subfamilies are under Scolytinae there.
        """
        for how, column in ((Found.GROUP, "scientificName"), (Found.GROUP, "acceptedNameUsage"), (Found.NOT_FOUND, "taxonGenus"),
                            (Found.NOT_FOUND, "taxonSubtribe"), (Found.NOT_FOUND, "taxonTribe"), (Found.NOT_FOUND, "taxonSubfamily")):
            group = self.groups.get("".join(words(filled(row, column))[:1]).lower())
            if group and group.id:
                return how, [group.id]
        return Found.NOT_FOUND, []

    def _written_another_way(self, row):
        """
        For a species that is not in our list by any of its names. It can be there with another ending, in another genus of the
        same tribe, or with a typing error, as long as the years do not say otherwise. These are suggestions for a person:
        docs/samples.md says how often they are right.
        """
        name = filled(row, "scientificName")
        genus, epithet = as_species(name).split()
        year, tribe = year_in(name), filled(row, "taxonTribe")

        def in_genus(stem):
            return {known for known in self.epithets.get(stem, ()) if known[0] == genus}

        def of_the_year(names):
            return in_order({species for _, given, species in names if not (year and given and abs(year - given) > YEARS_APART)})

        if found := in_genus(stem(epithet)):
            return in_order({species for *_, species in found})
        moved = of_the_year({known for known in self.epithets.get(stem(epithet), ()) if tribe and known[2].tribe == tribe})
        mistyped = next(filter(None, (of_the_year(in_genus(one)) for one in alike(epithet, self.genera.get(genus, ())))), [])
        return list(dict.fromkeys(moved + mistyped))


def older_name(said, entry, older):
    """
    Why an entry of ours is offered for a name: the one of its older names that looks like it, and is from about the same year.
    "" when that is the name it has now, or when there is none.
    """
    looks_like = alike(epithet_in(said), [epithet_in(name) for name in (entry.scientific_name, *older) if epithet_in(name)])[:1]
    if not looks_like or looks_like == [stem(epithet_in(entry.scientific_name))]:
        return ""
    return min((name for name in older if [stem(epithet_in(name))] == looks_like),
               key=lambda name: abs((year_in(name) or 0) - (year_in(said) or 0)))


# Keeping what was found

def settle(name, found, ids):
    """
    Put what is found now, OurNames.find(), next to what was said before. What a person decided stays, and so does what was
    found for sure earlier. Unless that entry is gone from our list (`ids`), or somebody said that the name is not in our list,
    and now there is something in it that it can be.
    """
    how, candidates = found
    is_gone = name.taxon_id and name.taxon_id not in ids
    is_new = not name.taxon_id and set(candidates) - set(name.candidates)
    if is_gone or is_new:
        name.taxon_id = name.decided_by = name.decided_at = None
        name.decided_by_name = ""
    name.found, name.candidates = how, candidates
    if not name.decided_at:
        name.taxon_id = name.sure or name.taxon_id
    return name


def look_up_all(ours):
    """
    Look up every name in the lab's list, and those that somebody typed here. Returns all of them, {its number: the Name}, and
    those that are different now. When the lab has given a number to another name, that one starts anew.
    """
    names, different = Name.objects.in_bulk(), []
    rows = {number: {"scientificName": name.name} for number, name in names.items()}
    rows |= {number: row for number, row, _ in all_rows(NAMES)}
    for number, row in sorted(rows.items()):
        written, name = one_line(row.get("scientificName")), names.get(number)
        if name is None or letters(name.name) != letters(written):
            name = names[number] = Name(id=number)
        before = name.name, name.taxon_id, name.found, name.candidates, name.decided_at
        name.name = written
        settle(name, ours.find(row), ours.ids)
        if name._state.adding or before != (name.name, name.taxon_id, name.found, name.candidates, name.decided_at):
            different.append(name)
    Name.objects.bulk_create(different, batch_size=500, update_conflicts=True, unique_fields=["id"],
                             update_fields=["name", "taxon", "found", "candidates", "decided_by", "decided_by_name", "decided_at"])
    return names, different


def samples_follow(name):
    name.identifications.update(taxon=name.taxon_id)


# When a person decides

class TooLate(Exception):
    """Somebody else has decided since the page was opened."""


def decide(pk, species_id, by, stamp):
    """
    A person says which entry of our list a name is, by its species ID; None when it is not in our list. All samples with the
    name follow. `stamp` is the Name.stamp of what they saw.
    """
    _decide(pk, stamp, lambda name: (species_id, by, timezone.now()))


def undo(pk, stamp):
    """Take a decision back: what was found counts again."""
    _decide(pk, stamp, lambda name: (name.sure, None, None))


def _decide(pk, stamp, what):
    with updating():
        name = Name.objects.select_for_update().get(pk=pk)
        if name.stamp != stamp:
            raise TooLate
        name.taxon_id, name.decided_by, name.decided_at = what(name)
        name.decided_by_name = ""   # save() writes the one of who decides now
        name.save()
        samples_follow(name)


# When somebody types a name here

def full_name(entry):
    """An entry of our list the way people write it down: the name with its author. That finds the entry again."""
    name, author = entry.scientific_name, entry.scientific_name_authority
    return name if not author or author == name else f"{name} {author}"


@asked_once
def typed_here(written):
    """
    The Name for what somebody says that a beetle is. When nobody used it before, it is looked up like a name of the lab, and not
    saved yet: keep() does that.
    """
    if known := _known(written):
        return known
    ours = _our_names()
    return settle(Name(name=written), ours.find({"scientificName": written}), ours.ids)


@asked_once
def more_than_its_genus(written):
    """
    When only the genus of what somebody wrote was found, and they wrote a species: [what it can be], as somebody would write it. "Fictus minor*",
    or "FICTUS MINORR". None when it is about the genus: "Fictus sp. 1", or "Fictus Doe, 1900". The lab also has names of its own for kinds that
    nobody knows yet: "Fictus sp_round", "Fictus spRound", or "Fictus minor_group".
    """
    genus, word, *_ = [*words(written), "", ""]
    epithet = "".join(letter for letter in normalize("NFKD", word.lower()) if letter.isalpha())
    start = re.split(r"[\W\d_]|(?<=[a-z])(?=[A-Z])", word)[0].lower()
    is_an_author = word[:1].isupper() and not word.isupper() and year_in(written)
    if len(epithet) < 3 or start in NO_EPITHET | NEARLY_NONE or "_" in word.strip("_") or is_an_author:
        return None
    instead = [full_name(entry) for entry, _ in written_almost_like(f"{genus} {epithet}") if species_here(entry.scientific_name)]
    return instead if instead or word[0].islower() else None


@asked_once
def _our_names():
    return OurNames()


@asked_once
def is_used(pk):
    """Whether a sample has the Name with this number now. After a correction, or an undone table, nobody has to decide about it any more."""
    return Identification.objects.filter(name=pk, is_current=True, sample__gone_since=None).exists()


@asked_once
def are_several(written):
    """Whether these look like the names of two kinds of beetle: "Fictus minor, Novus major", or "Fictus minor / major"."""
    parts = [part.split() for part in re.split(r"[,;/&+]|\band\b|\bor\b", re.sub(r"\([^()]*\)", " ", written)) if part.strip()]
    if len(parts) > 1 and len(parts[0]) == 1 and not parts[1][0].istitle():   # "Fictus, minor" is one
        parts[:2] = [parts[0] + parts[1]]
    for word, *epithet in parts[1:]:
        in_genus = Taxon.objects.filter(genus__iexact=parts[0][0])
        if re.fullmatch(r"[A-Z]\.", word) and epithet:   # "Fictus minor, F. major"
            word = epithet[0]
        if word.istitle() and Taxon.objects.filter(genus=word).exists() or in_genus.filter(species=word).exists():
            return True
    return False


def keep(name):
    """This Name in the database, for the transaction we are in: until then nobody can decide something else about it."""
    if not _known(name.name):
        name.save()
    return _known(name.name, Name.objects.select_for_update())


def hold(identifications):
    """The Names of these stay as they are for the transaction we are in: who decides about one of them waits until we are ready."""
    list(Name.objects.select_for_update().filter(pk__in=identifications.values("name")).order_by("pk"))


def _known(written, among=Name.objects):
    return among.filter(name__iexact=written).order_by("id").first()


# When our own list is updated

def our_list_updated(merged, **_):
    """Our list was updated (beetles_app/species_list.py). Samples of a species that is part of another one now follow at once."""
    if not Identification.objects.exists() and not Load.objects.filter(state=Load.State.LOADING).exists():
        return   # no samples here, and none on their way whose names were looked up in the list as it was
    if merged:
        with updating(wait=True):
            for model in (Name, Identification):   # first all names, like everywhere: or two could wait for each other
                for old, new in merged.items():
                    model.objects.filter(taxon=old).update(taxon=new)
    transaction.on_commit(look_again, robust=True)   # when this goes wrong, the list is still updated


def look_again():
    """Look up all names again, and let the samples follow. Nobody decides about a name in the meantime: that would be lost."""
    with transaction.atomic():
        for_a_load()
        for name in look_up_all(OurNames())[1]:
            samples_follow(name)
        # What somebody chose for one sample, and is not in our list any more
        (Identification.objects.exclude(taxon=None).exclude(taxon__in=Taxon.objects.values("valid_species_id"))
         .update(taxon=None))


# Finding a name by hand

def typed(field, said):
    """
    The names that somebody types a part of: each of their words is the start of a word in it, as in "xyl fer". The "X." of "X. ferr" is
    the start of the genus.
    """
    parts = re.findall(r"\w+", said)[:5]
    starts = ["^" if said.strip().startswith(f"{part}.") else r"\m" for part in parts[:1]] + [r"\m"] * len(parts[1:])
    return Q(*(Q(**{f"{field}__iregex": start + part}) for start, part in zip(starts, parts))) if parts else Q(pk__in=[])


def search(said, most=10):
    """
    Entries of our list for what somebody types: [(the entry, the older name it was found by, or "")]. For "Xyleborus" the row for one of
    which the species is not known comes first. Then what begins with these letters, and of that what most samples are.
    """
    said = " ".join(said.split())
    if len(said) < 2:
        return []
    times = dict(Identification.objects.filter(is_current=True).exclude(taxon=None).values_list("taxon").annotate(Count("pk")))

    def best(rows, name, species_id):
        """The best of these rows, in this order."""
        def order(row):
            its = row[1].casefold()
            return its != f"{said} sp. undetermined".casefold(), not its.startswith(said.casefold()), -times.get(row[2], 0), its, row[0]
        first = [pk for pk, *_ in sorted(rows.filter(typed(name, said)).values_list("pk", name, species_id), key=order)[:most]]
        return [*map(rows.in_bulk(first).get, first)]

    found = [(one, "") for one in best(Taxon.objects, "scientific_name", "valid_species_id")]
    others = Synonym.objects.select_related("taxon").exclude(taxon__in=[one.pk for one, _ in found])
    found += [(one.taxon, one.described_scientific_name) for one in best(others, "described_scientific_name", "taxon__valid_species_id")]
    without_author = re.split(r" (?=[A-Z(\d])", said, maxsplit=1)[0]
    return found[:most] or (search(without_author, most) if without_author != said else [])


def entry_called(said):
    """The entry of our list that is written exactly like this, with its author or without. None for anything else."""
    said = " ".join(said.split()).casefold()
    start = " ".join(said.split()[:2])
    if " " not in start:
        return None
    return next((one for one in Taxon.objects.filter(scientific_name__istartswith=start).order_by("pk")
                 if said in (one.scientific_name.casefold(), full_name(one).casefold())), None)


def written_almost_like(said, most=3):
    """
    The same for who makes a typing error: "Xylborus", "Xylborus aff" or "Xyleborus afinis". Tried with one in 800 of our names, in
    the genus or in the epithet: 99 in 100 are found.
    """
    genus, *epithet = words(said)[:2] or [""]
    genera = get_close_matches(genus.capitalize(), set(Taxon.objects.filter(genus__gt="").values_list("genus", flat=True)), cutoff=ALMOST)
    for known in genera:
        if found := search(" ".join([known, *epithet]), most):
            return found
    there = defaultdict(list)
    for one in Taxon.objects.filter(genus__in=genera).order_by("scientific_name"):
        there[epithet_in(one.scientific_name)].append(one)
    alike = get_close_matches("".join(epithet).lower(), there, cutoff=ALMOST)
    found = sorted((alike.index(one) + genera.index(entry.genus), one, entry.pk, entry) for one in alike for entry in there[one])
    return [(entry, "") for *_, entry in found[:most]]


@asked_once
def meant_by(written, most=3):
    """
    What a name can be that is not in our list, as somebody would write it: a short one ("X. affinis"), or one with a typing error. For a
    genus alone that is not one of its species.
    """
    is_a_species = len(words(written)) > 1
    found = is_a_species and search(written) or written_almost_like(written)
    return [full_name(one) for one, _ in found if bool(species_here(one.scientific_name)) == is_a_species][:most]
