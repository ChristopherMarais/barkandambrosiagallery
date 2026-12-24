"""
Which images are of which samples, and whether the lab and the gallery say the same about a beetle (docs/samples.md, "Samples
and images").

The specimen ID of an image can be a number of the lab: "Vial_12" is what is in vial 12, "UFFE 345" is record 345. Most
images are not of the lab's samples. The two are put together when somebody looks, so nothing here is stored.
"""
import re
from collections import defaultdict

from django.db.models import Func, IntegerField, Q, Value
from django.db.models.functions import Cast, Lower, Trim

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, DETAILS, has_area
from beetlesgallery.beetles_app.models import Beetles

from . import visible
from .names import RANKS, species_here

# --- Numbers ---

VIAL, RECORD = "vial", "uffe"         # how a specimen ID with a number of the lab starts
BETWEEN = ("", " ", "_", ":", ": ")   # what can stand between that and the number
DIGITS = 9                            # at most, with the zeros in front
LAB_ID = {kind: rf"{kind}(?:{'|'.join(BETWEEN)})([0-9]{{1,{DIGITS}}})" for kind in (VIAL, RECORD)}
SPECIMEN = Lower(Trim("depicts_specimen"))   # exactly what beetles_lower_specimen_idx holds, so that it is used


def read(specimen_id):
    """(VIAL or RECORD, the number), or None for a specimen ID that is not a number of the lab. Only a whole match counts."""
    for kind, written in LAB_ID.items():
        found = re.fullmatch(written, (specimen_id or "").strip(" ").lower())
        if found and int(found[1]):
            return kind, int(found[1])
    return None


def number_in(kind):
    """What read() says, worked out by the database: the way to ask about all images at once. 0 or None is no number."""
    return Cast(Func(SPECIMEN, Value(f"^{LAB_ID[kind]}$"), function="substring"), IntegerField())


def spellings(numbers):
    """Every specimen ID that read() takes for one of these numbers. The way to find the images of a few: this uses the index."""
    return [f"{kind}{between}{number:0{digits}}" for kind, number in numbers for between in BETWEEN
            for digits in range(len(str(number)), DIGITS + 1)]


# --- Samples and their images ---

def samples_with(numbers, user):
    """The samples with these numbers (from read) that this person may see and that are still at the lab, with everything."""
    vials, records = ([number for kind, number in numbers if kind == wanted] for wanted in (VIAL, RECORD))
    samples = visible.visible_samples(user).filter(Q(vial__number__in=vials) | Q(pk__in=records), gone_since=None)
    return list(visible.read(visible.with_everything(samples).order_by("pk")))


def sees_images(user):
    return has_area(user, BROWSE_IMAGES) and has_area(user, DETAILS)


def visible_images(user):
    """
    The image records this person may open in the gallery. `specimen` is the specimen ID in the way it is indexed, `vial` and
    `record` are the number in it.
    """
    images = Beetles.objects.filter(is_deleted=False, image_asset__is_deleted=False).annotate(
        specimen=SPECIMEN, vial=number_in(VIAL), record=number_in(RECORD))
    return images if sees_images(user) else images.none()


def numbers_of(sample):
    """What an image of this sample can have in its specimen ID. An image of a vial is one of each beetle in it."""
    return {(VIAL, sample.vial.number), (RECORD, sample.pk)} if sample.vial.number else {(RECORD, sample.pk)}


def images_of(samples, user):
    """The images of these samples. Give it only samples this person may see: an image of another one would give it away."""
    return visible_images(user).filter(specimen__in=spellings(set().union(*map(numbers_of, samples))))


def count_images(samples, user):
    """{record number: how many images there are of this sample}."""
    found = defaultdict(set)   # {number: its images}
    for specimen_id, image in images_of(samples, user).values_list("depicts_specimen", "image_asset"):
        found[read(specimen_id)].add(image)
    return {sample.pk: len(set().union(*(found[number] for number in numbers_of(sample)))) for sample in samples}


def has_images(user):
    """Which samples have an image that this person may see: to filter samples with, or exclude them."""
    images = visible_images(user)
    return (Q(vial__number__in=images.filter(vial__gt=0).values("vial"))
            | Q(pk__in=images.filter(record__gt=0).values("record")))


# --- What both sides say ---

DIFFERENT, ONLY_LAB, ONLY_HERE = "different", "lab", "here"


def is_species(entry):
    """Whether an entry of our list is a species. It is not when only the group is known: "Xyleborus sp. undetermined"."""
    return bool(entry and species_here(entry.scientific_name))


def same(one, other):
    """Whether two entries of our list say the same. A species and its subspecies do."""
    return bool(one and other) and (
        one == other or is_species(one) and species_here(one.scientific_name) == species_here(other.scientific_name))


def can_be(here, at_lab):
    """
    Whether the lab leaves room for our species. It does when it has no entry of our list (nobody has said what it is, or by a
    name that we do not have), and when it only has a group that the species is in.
    """
    if at_lab is None:
        return True
    group = at_lab.scientific_name.split()[0]
    return not is_species(at_lab) and group in [getattr(here, rank) for rank in RANKS]


def compare(here, at_lab):
    """
    DIFFERENT, or which side is the only one with a species. None when both say the same, or neither has a species. `here` is the
    entry of our list for an image, and `at_lab` those of the samples it can be of. An entry is None when there is none.
    """
    if any(same(here, entry) for entry in at_lab):
        return None
    if not is_species(here):
        return ONLY_LAB if any(map(is_species, at_lab)) else None
    return ONLY_HERE if any(can_be(here, entry) for entry in at_lab) else DIFFERENT
