"""
Which images are of which samples, and whether the lab and the gallery call a beetle the same (docs/samples.md, "Samples
and images").

The specimen ID of an image can be a number of the lab: "Vial_12" is what is in vial 12, "UFFE 345" is record 345. Most
images are not of the lab's samples. The two are put together when somebody looks, so nothing here is stored.
"""
import re
from collections import defaultdict
from difflib import get_close_matches
from functools import cached_property
from html import unescape

from django.db.models import Q
from django.db.models.functions import Lower, Trim

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, DETAILS, has_area
from beetlesgallery.beetles_app.game_taxa import is_placeholder_species
from beetlesgallery.beetles_app.models import Beetles, Synonym, Taxon

from .shown import filled
from .visible import visible_samples

# --- Numbers ---

VIAL, RECORD = "vial", "uffe"         # how a specimen ID with a number of the lab starts
BETWEEN = ("", " ", "_", ":", ": ")   # what can stand between that and the number
DIGITS = 9                            # at most, with the zeros in front
LAB_ID = re.compile(rf"({VIAL}|{RECORD})(?:{'|'.join(BETWEEN)})([0-9]{{1,{DIGITS}}})")


def read(specimen_id):
    """(VIAL or RECORD, the number), or None for a specimen ID that is not a number of the lab. Only a whole match counts."""
    found = LAB_ID.fullmatch((specimen_id or "").strip(" ").lower())
    return (found[1], int(found[2])) if found and int(found[2]) else None


def spellings(kind, number):
    """Every way of writing a specimen ID that read() understands: with these the database can use its index."""
    return [f"{kind}{between}{number:0{digits}}" for between in BETWEEN for digits in range(len(str(number)), DIGITS + 1)]


def samples_with(numbers, user):
    """The samples with these numbers (from read) that this person may see and that are still at the lab."""
    vials, records = ([number for kind, number in numbers if kind == wanted] for wanted in (VIAL, RECORD))
    return (visible_samples(user).filter(Q(uffeVialID__in=vials) | Q(uffeID__in=records), gone_since=None)
            .select_related("taxon").order_by("uffeID"))


def visible_images(user):
    """The image records this person may open in the gallery."""
    if not (has_area(user, BROWSE_IMAGES) and has_area(user, DETAILS)):
        return Beetles.objects.none()
    return Beetles.objects.filter(is_deleted=False, image_asset__is_deleted=False)


def images_of(samples, user):
    """
    The images of these samples, one record for each image. Give it only samples this person may see: an image of another
    record in the same vial would say that there is one.
    """
    numbers = {(VIAL, sample.uffeVialID) for sample in samples if sample.uffeVialID} | {(RECORD, sample.uffeID) for sample in samples}
    ids = [spelling for kind, number in numbers for spelling in spellings(kind, number)]
    return (visible_images(user).annotate(specimen=Lower(Trim("depicts_specimen"))).filter(specimen__in=ids)
            .select_related("image_asset", "taxon").order_by("image_asset", "id").distinct("image_asset"))


# --- Names ---

SAME, DIFFERENT, ONLY_LAB, ONLY_HERE = "same", "different", "lab", "here"

EPITHET = re.compile(r"(?:\d+-)?[a-z]+(?:-[a-z]+)*")   # "sp_12", "X27" and "cf." are not
NO_EPITHET = {"sp", "spp", "cf", "aff", "nr", "indet", "undetermined", "unidentified", "unknown"}
# An epithet follows its genus (niger, nigra, nigrum), and people write -i and -ii for the same name
ENDING = re.compile(r"(?:i?(?:us|a|um|or|is|e|i|ae)|er|e?ra|e?rum)$")
YEAR = re.compile(r"\b(?:1[789]|20)\d\d\b")


def words(name):
    """The words of a name, without markup and without what is in brackets: an author, or a subgenus."""
    return re.sub(r"<[^>]*>|\([^)]*\)", " ", unescape(name or "")).split()


def as_species(name):
    """A name as far as the species, for comparing: "genus epithet". A subspecies counts as its species."""
    return " ".join(words(name)[:2]).lower()


def species_here(name):
    """The same for one of our names; empty for no name, or only a group ("Xyleborus sp. undetermined")."""
    epithet = words(name)[1:2]
    return as_species(name) if epithet and not is_placeholder_species(epithet[0]) else ""


def names_at_lab(sample):
    """What the lab calls the beetle of a sample: the name in its species list first, then its other names there."""
    taxon = sample.taxon
    listed = [taxon.scientificName, taxon.acceptedNameUsage, taxon.originalNameUsage] if taxon else []
    return [name for name in map(filled, (*listed, sample.scientificName)) if name]


def is_species(sample):
    """Whether the lab has a species for it. A genus, a tribe or a morphospecies is only a group."""
    rank = ((sample.taxon and sample.taxon.taxonRank) or "species").lower()
    epithet = words(next(iter(names_at_lab(sample)), ""))[1:2]
    return (rank.startswith(("species", "subsp")) and bool(epithet) and epithet[0] not in NO_EPITHET
            and EPITHET.fullmatch(epithet[0]) is not None)


def year_in(text):
    found = YEAR.search(text or "")
    return int(found[0]) if found else None


class Names:
    """
    Compares names. The numbers in the lab's species list have nothing to do with ours, so all there is to go by is what a
    species is called here and what it was called before. Make one for a page: it reads our names once, in two queries,
    and only when the two sides do not write the same name.
    """
    def compare(self, here, samples):
        """
        Our name of a beetle (from species_here) next to the samples it can be of: SAME, DIFFERENT, ONLY_LAB, ONLY_HERE,
        or None when neither side has a species.
        """
        if self.match(here, samples):
            return SAME
        groups = [sample for sample in samples if not is_species(sample)]
        if not here:
            return ONLY_LAB if len(groups) < len(samples) else None
        # Next to another species in the vial, a group can still be the beetle of the image
        if len(groups) == len(samples) or any(self._can_hold(group, here) for group in groups):
            return ONLY_HERE
        return DIFFERENT

    def match(self, here, samples):
        """The first of the samples that is our species, or None."""
        if not here:
            return None
        same = (sample for sample in samples if here in map(as_species, names_at_lab(sample)))
        other_name = (sample for sample in samples if is_species(sample) and here in self.meaning(sample))
        return next(same, None) or next(other_name, None)

    def meaning(self, sample):
        """The species of ours that the lab's name can stand for. An old name can stand for several."""
        names = names_at_lab(sample)
        found = set()
        for name in names:
            for length in (3, 2):   # the third word is a subspecies, or already the author
                found |= self._ours["names"].get(" ".join(words(name)[:length]).lower(), set())
        return found or self._written_otherwise(names[0])

    def _can_hold(self, group, here):
        """Whether our species can be in a group of the lab: always, but in a genus only when it is of that genus."""
        genus = as_species(next(iter(names_at_lab(group)), "")).partition(" ")[0]
        return genus == here.partition(" ")[0] or genus not in self._ours["genera"]

    def _written_otherwise(self, name):
        """
        For a name that is not in our list. It is mostly one that is, written in another way: with another ending, with a
        letter more or less, or in another genus. The year behind the names helps to choose, but it is not always right.
        """
        genus, epithet = as_species(name).split()
        stem, year = ENDING.sub("", epithet), year_in(name)
        epithets = self._ours["epithets"]

        def in_genus(stem):
            return {found for found in epithets.get(stem, ()) if found[0] == genus}

        def of_the_year(names):
            return {found for found in names if not (year and found[1] and abs(year - found[1]) > 2)}

        alike = set().union(*map(in_genus, get_close_matches(stem, self._ours["genera"].get(genus, ()), cutoff=.85)))
        elsewhere = epithets.get(stem, set())
        return {found[2] for found in in_genus(stem) or of_the_year(alike) or of_the_year(elsewhere) or elsewhere}

    @cached_property
    def _ours(self):
        """Our names, to look up by the name, by the epithet without its ending, and by genus."""
        now = list(Taxon.objects.values_list("pk", "scientific_name", "scientific_name_authority"))
        before = Synonym.objects.values_list("taxon", "described_scientific_name", "described_scientific_name_authority")
        current = {pk: species_here(name) for pk, name, _ in now}
        names, epithets, genera = defaultdict(set), defaultdict(set), defaultdict(set)
        for pk, name, authority in (*now, *before):
            species, parts = current.get(pk), (name or "").lower().split()
            if species and len(parts) > 1:
                names[species].add(species)
                names[" ".join(parts)].add(species)
                stem = ENDING.sub("", parts[1])
                epithets[stem].add((parts[0], year_in(authority), species))
                genera[parts[0]].add(stem)
        return {"names": names, "epithets": epithets, "genera": genera}
