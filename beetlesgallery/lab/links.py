"""
Which images are of which samples, and whether the lab and the gallery call a beetle the same (docs/samples.md, "Samples
and images").

The specimen ID of an image can be a number of the lab: "Vial_12" is what is in vial 12, "UFFE 345" is record 345. Most
images are not of the lab's samples. The two are put together when somebody looks, so nothing here is stored.
"""
import re
from functools import cached_property

from django.db.models import Q
from django.db.models.functions import Lower, Trim

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, DETAILS, has_area
from beetlesgallery.beetles_app.models import Beetles

from . import models as lab
from .names import OurNames, as_species, species_here
from .visible import visible_samples

# --- Numbers ---

VIAL, RECORD = "vial", "uffe"         # how a specimen ID with a number of the lab starts
BETWEEN = ("", " ", "_", ":", ": ")   # what can stand between that and the number
DIGITS = 9                            # at most, with the zeros in front
LAB_ID = re.compile(rf"({VIAL}|{RECORD})(?:{'|'.join(BETWEEN)})([0-9]{{1,{DIGITS}}})")
SPECIMEN = Lower(Trim("depicts_specimen"))   # exactly what beetles_lower_specimen_idx holds, so that it is used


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
    """The image records this person may open in the gallery. `specimen` is the specimen ID in the way it is indexed."""
    images = Beetles.objects.filter(is_deleted=False, image_asset__is_deleted=False).annotate(specimen=SPECIMEN)
    return images if has_area(user, BROWSE_IMAGES) and has_area(user, DETAILS) else images.none()


def images_of(samples, user):
    """
    The images of these samples, one record for each image. Give it only samples this person may see: an image of another
    record in the same vial would say that there is one.
    """
    numbers = {(VIAL, sample.uffeVialID) for sample in samples if sample.uffeVialID} | {(RECORD, sample.uffeID) for sample in samples}
    ids = [spelling for kind, number in numbers for spelling in spellings(kind, number)]
    return (visible_images(user).filter(specimen__in=ids).select_related("image_asset", "taxon")
            .order_by("image_asset", "id").distinct("image_asset"))


# --- Names ---

SAME, DIFFERENT, ONLY_LAB, ONLY_HERE = "same", "different", "lab", "here"


class Comparison:
    """
    Compares our name of a beetle (a row of our species list, or None) with the lab's names for it (name_at_lab, of each sample
    it can be of). Make one for a page: it reads our species list once, and only when the two sides do not write the same name.
    """
    def __init__(self):
        self._found = {}   # {a name of the lab: the answer}, because many samples have the same one

    @cached_property
    def _ours(self):
        return OurNames()

    def find(self, name):
        """What a name of the lab is in our list (names.Answer)."""
        key = name.pk or name.scientificName
        if key not in self._found:
            self._found[key] = self._ours.find(name)
        return self._found[key]

    def match(self, taxon, names):
        """The first of the lab's names that is our species, or None."""
        here = species_here(taxon.scientific_name) if taxon else ""
        if not here:
            return None
        same = (name for name in names if as_species(name.scientificName) == here)
        other_name = (name for name in names if here in [as_species(one.name) for one in self.find(name).species])
        return next(same, None) or next(other_name, None)

    def compare(self, taxon, names):
        """SAME, DIFFERENT, ONLY_LAB or ONLY_HERE (which side has a species), or None when neither has one."""
        if self.match(taxon, names):
            return SAME
        at_lab = [self.find(name) for name in names]
        groups = [answer.group for answer in at_lab if not answer.is_species]
        if not (taxon and species_here(taxon.scientific_name)):
            return ONLY_LAB if len(groups) < len(at_lab) else None
        # Next to another species in the vial, a group can still be the beetle of the image
        if len(groups) == len(at_lab) or any(can_hold(group, taxon) for group in groups):
            return ONLY_HERE
        return DIFFERENT


def name_at_lab(sample):
    """The lab's name of a sample: the one in its species list, or else what the sample itself says."""
    return sample.taxon or lab.Taxon(scientificName=sample.scientificName)


def can_hold(group, taxon):
    """Whether one of our species can be in a group of the lab. A group that we do not have, an order for example, can hold any."""
    return group is None or (getattr(taxon, group.rank) or "").lower() == group.name.lower()
