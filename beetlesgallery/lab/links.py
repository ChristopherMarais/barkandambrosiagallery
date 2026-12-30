"""
Which images are of which samples, and whether the lab and the gallery say the same about a beetle (docs/samples.md, "Samples
and images").

The specimen ID of an image can be a number of the lab: "Vial_12" is what is in vial 12, "UFFE 345" is record 345. Most
images are not of the lab's samples. The two are put together when somebody looks, so nothing here is stored.
"""
import re
from collections import defaultdict

from django.db.models import Q
from django.db.models.functions import Lower, Trim
from django.urls import reverse

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, DETAILS, has_area
from beetlesgallery.beetles_app.models import Beetles

from . import visible
from .names import RANKS, species_here

MOST_KINDS = 3   # of the beetles in a vial, in one line on a page about something else

# --- Numbers ---

VIAL, RECORD = "vial", "uffe"         # how a specimen ID with a number of the lab starts
BETWEEN = ("", " ", "_", ":", ": ")   # what can stand between that and the number
DIGITS = 9                            # at most, with the zeros in front
LAB_ID = re.compile(rf"({VIAL}|{RECORD})(?:{'|'.join(BETWEEN)})([0-9]{{1,{DIGITS}}})")


def read(specimen_id):
    """(VIAL or RECORD, the number), or None for a specimen ID that is not a number of the lab. Only a whole match counts."""
    found = LAB_ID.fullmatch((specimen_id or "").strip(" ").lower())
    return (found[1], int(found[2])) if found and int(found[2]) else None


def spellings(numbers):
    """Every specimen ID that read() takes for one of these numbers, to look up in the index."""
    return [f"{kind}{between}{number:0{digits}}" for kind, number in numbers for between in BETWEEN
            for digits in range(len(str(number)), DIGITS + 1)]


def for_a_photo(number):
    """What to give a photo as its specimen ID, so that it belongs to what has this number: "Vial_12"."""
    kind, number = number
    return f"Vial_{number}" if kind == VIAL else f"UFFE {number}"


def page(number):
    """The address of the page about what has this number."""
    kind, number = number
    return reverse("samples_vial" if kind == VIAL else "samples_record", args=[number])


def page_of(sample):
    """The address of the page that a sample is on: that of its vial, or its own."""
    return page((RECORD, sample.pk) if sample.vial.number is None else (VIAL, sample.vial.number))


# --- Samples and their images ---

SPECIMEN = Lower(Trim("depicts_specimen"))   # exactly what beetles_lower_specimen_idx holds, so that it is used


def sees_images(user):
    return has_area(user, BROWSE_IMAGES) and has_area(user, DETAILS)


def visible_images(user):
    """The image records this person may open in the gallery. `specimen` is the specimen ID in the way it is indexed."""
    images = Beetles.objects.filter(is_deleted=False, image_asset__is_deleted=False).annotate(specimen=SPECIMEN)
    return images if sees_images(user) else images.none()


def lab_images(user):
    """
    Those with a specimen ID that starts like a number of the lab. What starts with "vial" is between "vial" and "viam" in the
    alphabet: asked like this, the index is used too. A photo of many beetles has a record for each of them, so ask for the
    distinct() ones: the database leaves out the rest many times faster than Python.
    """
    return visible_images(user).filter(Q(specimen__gte=VIAL, specimen__lt="viam") | Q(specimen__gte=RECORD, specimen__lt="ufff"))


def with_numbers(numbers):
    """Which samples have one of these numbers, to filter samples with."""
    vials, records = ([number for kind, number in numbers if kind == wanted] for wanted in (VIAL, RECORD))
    return Q(vial__number__in=vials) | Q(pk__in=records)


def has_images(user):
    """Which samples have an image that this person may see, to filter samples with."""
    return with_numbers(set(map(read, lab_images(user).values_list("depicts_specimen", flat=True).distinct())) - {None})


def samples_with(numbers, user):
    """The samples with these numbers that this person may see, with everything."""
    samples = visible.visible_samples(user).filter(with_numbers(numbers))
    return list(visible.read(visible.with_everything(samples).order_by("pk")))


def by_specimen(specimen_ids, user):
    """
    {specimen ID: its samples}, for a page with many images: only of those with a sample that this person may see. One query for
    all of them, and none when no specimen ID is a number of the lab.
    """
    numbers, found = {text: read(text) for text in specimen_ids}, defaultdict(list)
    for sample in samples_with(set(numbers.values()) - {None}, user):
        for number in numbers_of(sample):
            found[number].append(sample)
    return {text: found[number] for text, number in numbers.items() if number in found}


def in_short(number, samples):
    """What has this number, for one line on a page about something else: these samples, each kind of beetle once."""
    kinds, vial = {}, samples[0].vial.number
    for one in samples:
        said = one.current
        kinds.setdefault(said and (said.taxon_id or said.scientificName or said.verbatimIdentification or None), said)
    called = f"Vial {number[1]}" if number[0] == VIAL else f"Record {number[1]}{f', in vial {vial}' if vial else ''}"
    return {"page": page(number), "called": called,
            "kinds": list(kinds.values())[:MOST_KINDS], "more": len(kinds) - MOST_KINDS}


def numbers_of(sample):
    """What an image of this sample can have in its specimen ID. An image of a vial is one of each beetle in it."""
    return {(VIAL, sample.vial.number), (RECORD, sample.pk)} if sample.vial.number else {(RECORD, sample.pk)}


def images_of(samples, user):
    """The images of these samples. Give it only samples this person may see: an image of another one would give it away."""
    return visible_images(user).filter(specimen__in=spellings(set().union(*map(numbers_of, samples))))


def images_of_vial(number, user):
    """The images with the number of this vial, and not the one of a beetle in it."""
    return visible_images(user).filter(specimen__in=spellings({(VIAL, number)} if number else ()))


def species_of_vial(number, user):
    """What these images show: one image of each species."""
    return species_of_vials([number], user).get(number, [])


def species_of_vials(numbers, user):
    """The same for many: {the number of a vial: one image of each species}."""
    found, by = defaultdict(dict), ("taxon__scientific_name", "specimen")
    images = visible_images(user).filter(specimen__in=spellings({(VIAL, number) for number in numbers})).select_related("taxon")
    for image in images.order_by(*by, "id").distinct(*by):
        if is_species(image.taxon):
            found[read(image.depicts_specimen)[1]].setdefault(image.taxon, image)
    return {number: [*its.values()] for number, its in found.items()}


def on_images(numbers):
    """Which of these vial numbers somebody gave an image, whoever asks, and also when that was deleted: they are on labels somewhere."""
    images = Beetles.objects.annotate(specimen=SPECIMEN).filter(specimen__in=spellings({(VIAL, number) for number in numbers}))
    return {read(specimen_id)[1] for specimen_id in images.values_list("depicts_specimen", flat=True).distinct()}


def count_images(samples, user):
    """{record number: how many images there are of this sample}."""
    found = defaultdict(set)   # {number: its images}
    for specimen_id, image in images_of(samples, user).values_list("depicts_specimen", "image_asset").distinct():
        found[read(specimen_id)].add(image)
    return {sample.pk: len(set().union(*(found[number] for number in numbers_of(sample)))) for sample in samples}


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
